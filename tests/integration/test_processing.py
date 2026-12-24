import logging
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import timedelta
from itertools import count
from threading import Event

import psycopg
import pytest
from django.db import DatabaseError, OperationalError, connection
from django.utils import timezone

from bot import processing
from bot.inbox import save_messages
from bot.models import (
    SLOT_MINUTES,
    Booking,
    Conversation,
    InboundMessage,
    OutboundMessage,
    Resource,
    Service,
    Slot,
)
from bot.payload import parse_webhook
from bot.processing import process_contact, sweep_inbound
from tests.meta_payload import OTHER_PHONE, PHONE, PHONE_NUMBER_ID, encode, reply, text

STEP = timedelta(minutes=SLOT_MINUTES)


@pytest.fixture(autouse=True)
def bot_logs(caplog):
    # The application logger does not propagate to the root, where caplog listens.
    logger = logging.getLogger("bot")
    logger.addHandler(caplog.handler)
    yield
    logger.removeHandler(caplog.handler)


@pytest.fixture
def slots():
    Service.objects.create(name="Consultoria")
    resource = Resource.objects.create(name="Agenda")
    hour = timezone.now().replace(minute=0, second=0, microsecond=0) + timedelta(hours=2)
    return [Slot.objects.create(resource=resource, starts_at=hour + STEP * i) for i in range(3)]


def save(*messages, received_at=None):
    parsed = parse_webhook(encode(*messages), PHONE_NUMBER_ID)
    return save_messages(parsed.messages, received_at=received_at or timezone.now())


def option_ids(payload):
    """Ids of every option offered in a reply, in order."""
    if isinstance(payload, dict):
        found = [payload["id"]] if "id" in payload else []
        return found + [item for value in payload.values() for item in option_ids(value)]
    if isinstance(payload, list):
        return [item for value in payload for item in option_ids(value)]
    return []


def last_reply(contact_id):
    return OutboundMessage.objects.filter(contact_id=contact_id).order_by("id").last().payload


def waiting_confirmation(phone, slot, token):
    """A contact whose tap on the confirm button is still pending."""
    (contact_id,) = save(reply(f"wamid.{token}", f"confirm:{token}:{slot.pk}", phone=phone))
    Conversation.objects.create(
        contact_id=contact_id,
        step="confirming",
        token=token,
        service=Service.objects.get(),
        slot=slot,
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    return contact_id


def pause_first_call(monkeypatch, name):
    """Stop the first caller right after the function ran, with its transaction still open."""
    original = getattr(processing, name)
    entered, release = Event(), Event()

    def paused(*args, **kwargs):
        result = original(*args, **kwargs)
        if not entered.is_set():
            entered.set()
            assert release.wait(20)
        return result

    monkeypatch.setattr(processing, name, paused)
    return entered, release


def in_thread(executor, contact_id):
    """Run the task in its own session; return its future and the id of that session."""
    session = Future()

    def run():
        try:
            connection.ensure_connection()
            session.set_result(connection.connection.info.backend_pid)
            process_contact(contact_id)
        finally:
            connection.close()

    return executor.submit(run), session.result(timeout=10)


def admin_session():
    params = connection.get_connection_params()
    login = {key: params[key] for key in ("dbname", "user", "password", "host", "port")}
    return psycopg.connect(**login, autocommit=True)


def wait_until(sql, params):
    with admin_session() as admin:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if admin.execute(sql, params).fetchone()[0]:
                return
            time.sleep(0.01)
    pytest.fail(f"never became true: {sql}")


def wait_until_blocked(waiting, holding):
    wait_until("SELECT %s = ANY(pg_blocking_pids(%s))", [holding, waiting])


@pytest.mark.django_db
def test_conversation_from_first_message_to_booking(slots):
    (contact_id,) = save(text("wamid.0"))
    process_contact(contact_id)
    # Always the first option: the service, the first slot and then the confirm button.
    for index in range(1, 4):
        save(reply(f"wamid.{index}", option_ids(last_reply(contact_id))[0]))
        process_contact(contact_id)

    booking = Booking.objects.get()
    assert (booking.contact_id, booking.slot) == (contact_id, slots[0])
    assert not Conversation.objects.exists()
    assert "Consultoria" in str(last_reply(contact_id))
    messages = InboundMessage.objects.order_by("received_at")
    assert all(message.status == "processed" and message.processed_at for message in messages)
    assert list(OutboundMessage.objects.order_by("id").values_list("logical_key", "status")) == [
        (f"reply:{message.pk}", "pending") for message in messages
    ]
    # The next conversation starts by mentioning the booking.
    save(text("wamid.4"))
    process_contact(contact_id)
    assert "Consultoria" in last_reply(contact_id)["interactive"]["body"]["text"]


@pytest.mark.django_db
def test_repeated_task_and_repeated_sweep_do_not_reply_twice(publications):
    old = timezone.now() - timedelta(seconds=31)
    (contact_id,) = save(text("wamid.1"), received_at=old)
    publications.clear()

    sweep_inbound()
    sweep_inbound()
    assert publications == [("bot.process_contact", contact_id)] * 2
    for _, published_id in publications:
        process_contact(published_id)

    assert OutboundMessage.objects.count() == 1
    publications.clear()
    sweep_inbound()
    assert publications == []


@pytest.mark.django_db
def test_sweep_publishes_each_waiting_contact_once_and_skips_recent_messages(publications):
    old = timezone.now() - timedelta(seconds=31)
    (waiting,) = save(text("wamid.1"), text("wamid.2"), received_at=old)
    save(text("wamid.3", OTHER_PHONE), received_at=timezone.now() - timedelta(seconds=20))
    publications.clear()

    sweep_inbound()

    assert publications == [("bot.process_contact", waiting)]


@pytest.mark.django_db
def test_unknown_contact_is_ignored(caplog):
    process_contact(0)

    assert caplog.text == ""


@pytest.mark.django_db
def test_expiry_uses_arrival_and_new_deadline_uses_processing(slots):
    now = timezone.now()
    contact_id = waiting_confirmation(PHONE, slots[0], "token")
    InboundMessage.objects.update(received_at=now - timedelta(minutes=40), selection_id="other")
    # Expired by now, but not when the message arrived.
    Conversation.objects.update(expires_at=now - timedelta(minutes=20))

    process_contact(contact_id)

    conversation = Conversation.objects.get()
    assert conversation.token == "token"
    assert conversation.expires_at >= now + timedelta(minutes=30)


@pytest.mark.django_db(transaction=True)
def test_tasks_of_one_contact_take_turns_without_blocking_the_webhook(monkeypatch, slots):
    (contact_id,) = save(text("wamid.1"))
    entered, release = pause_first_call(monkeypatch, "decide_conversation")

    with ThreadPoolExecutor(max_workers=2) as executor:
        try:
            first, first_session = in_thread(executor, contact_id)
            assert entered.wait(10)
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '3s'")
            # Neither a new message of the same contact nor another contact has to wait.
            save(text("wamid.2"))
            (other_id,) = save(text("wamid.3", OTHER_PHONE))
            process_contact(other_id)
            assert OutboundMessage.objects.get().contact_id == other_id

            second, second_session = in_thread(executor, contact_id)
            wait_until_blocked(second_session, first_session)
        finally:
            release.set()
            connection.close()
        first.result(timeout=20)
        second.result(timeout=20)

    messages = InboundMessage.objects.filter(contact_id=contact_id).order_by("received_at")
    assert [(m.status, m.attempts) for m in messages] == [("processed", 0)] * 2
    replies = OutboundMessage.objects.filter(contact_id=contact_id).order_by("id")
    assert [r.logical_key for r in replies] == [f"reply:{m.pk}" for m in messages]


@pytest.mark.django_db(transaction=True)
def test_two_contacts_confirming_the_same_slot(monkeypatch, slots):
    winner = waiting_confirmation(PHONE, slots[0], "first")
    loser = waiting_confirmation(OTHER_PHONE, slots[0], "second")
    entered, release = pause_first_call(monkeypatch, "reserve_slot")

    with ThreadPoolExecutor(max_workers=2) as executor:
        try:
            first, first_session = in_thread(executor, winner)
            assert entered.wait(10)
            second, second_session = in_thread(executor, loser)
            wait_until_blocked(second_session, first_session)
        finally:
            release.set()
        first.result(timeout=20)
        second.result(timeout=20)

    assert Booking.objects.get().contact_id == winner
    assert set(InboundMessage.objects.values_list("status", "attempts")) == {("processed", 0)}
    # The loser chooses again, from a list that no longer has the taken slot.
    conversation = Conversation.objects.get()
    assert (conversation.contact_id, conversation.step) == (loser, "choosing_slot")
    assert option_ids(last_reply(loser)) == [f"slot:second:{slot.pk}" for slot in slots[1:]]


def interrupt_at_each_statement(contact_id, interrupt):
    """Process again and again, calling `interrupt(run)` in place of one more statement each time.

    Yields the position after every attempt that was interrupted before the commit.
    """
    for position in range(1, 60):
        executed = count(1)

        def wrapper(execute, sql, params, many, context, executed=executed, position=position):
            def run():
                return execute(sql, params, many, context)

            return interrupt(run) if next(executed) == position else run()

        with connection.execute_wrapper(wrapper):
            process_contact(contact_id)
        if OutboundMessage.objects.exists():
            # From here on, the interrupted statement comes after the commit.
            return
        yield position
    pytest.fail("the message was never processed")


def assert_nothing_saved(before):
    assert not Booking.objects.exists()
    assert not OutboundMessage.objects.exists()
    assert Conversation.objects.values().get() == before
    assert InboundMessage.objects.values_list("status", "processed_at").get() == ("pending", None)


@pytest.mark.django_db(transaction=True)
def test_error_at_any_statement_saves_nothing_and_counts_one_attempt(slots):
    contact_id = waiting_confirmation(PHONE, slots[0], "token")
    before = Conversation.objects.values().get()

    def fail(run):
        raise DatabaseError("marked detail")

    for position in interrupt_at_each_statement(contact_id, fail):
        assert_nothing_saved(before)
        # The first two statements lock the contact and find the message.
        assert InboundMessage.objects.get().attempts == (position > 2)
        InboundMessage.objects.update(attempts=0)

    assert position >= 12
    assert Booking.objects.count() == OutboundMessage.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_connection_lost_after_any_statement_saves_nothing_and_counts_nothing(slots, caplog):
    contact_id = waiting_confirmation(PHONE, slots[0], "token")
    before = Conversation.objects.values().get()

    with admin_session() as admin:

        def disconnect(run):
            result = run()
            pid = connection.connection.info.backend_pid
            admin.execute("SELECT pg_terminate_backend(%s, 5000)", [pid])
            return result

        # The last position releases the savepoint, so there the commit itself fails.
        for position in interrupt_at_each_statement(contact_id, disconnect):
            assert_nothing_saved(before)
            assert InboundMessage.objects.get().attempts == 0, position

    assert position >= 12
    assert "inbound_interrupted code=database_error" in caplog.text
    assert "inbound_failed" not in caplog.text
    assert Booking.objects.count() == OutboundMessage.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_unreachable_database_leaves_the_message_pending(monkeypatch, caplog):
    (contact_id,) = save(text("wamid.1"))

    def fail():
        raise OperationalError("marked connection detail")

    connection.close()
    with monkeypatch.context() as patch:
        patch.setattr(connection, "connect", fail)
        process_contact(contact_id)
        sweep_inbound()

    assert InboundMessage.objects.values_list("status", "attempts").get() == ("pending", 0)
    assert "inbound_interrupted code=database_error" in caplog.text
    assert "sweep_failed code=database_error" in caplog.text
    assert "marked" not in caplog.text


@pytest.mark.django_db(transaction=True)
def test_fifth_failure_gives_up_and_continues_with_the_next_message(monkeypatch, caplog):
    (contact_id,) = save(reply("wamid.1", "marked-choice"), text("wamid.2"))
    original = processing.decide_conversation

    def fail_on_selection(state, event, *args, **kwargs):
        if event.selection_id:
            raise ValueError("marked text")
        return original(state, event, *args, **kwargs)

    monkeypatch.setattr(processing, "decide_conversation", fail_on_selection)

    def rows():
        return list(
            InboundMessage.objects.order_by("received_at").values_list(
                "status", "attempts", "error"
            )
        )

    for attempt in range(1, 5):
        process_contact(contact_id)
        # The later message does not overtake the one that will be tried again.
        assert rows() == [("pending", attempt, ""), ("pending", 0, "")]
        assert not OutboundMessage.objects.exists()

    process_contact(contact_id)

    assert rows() == [("failed", 5, "processing_failed"), ("processed", 0, "")]
    second = InboundMessage.objects.get(message_id="wamid.2")
    assert OutboundMessage.objects.get().logical_key == f"reply:{second.pk}"
    assert "code=processing_failed" in caplog.text and "type=ValueError" in caplog.text
    for secret in ("marked", "wamid", PHONE):
        assert secret not in caplog.text


@pytest.mark.django_db(transaction=True)
def test_fifth_failure_is_saved_before_another_task_of_the_contact_runs(monkeypatch):
    (contact_id,) = save(reply("wamid.1", "choice"), text("wamid.2"))
    InboundMessage.objects.filter(message_id="wamid.1").update(attempts=4)
    decide, record = processing.decide_conversation, processing._record_failure
    failures = iter([ValueError()])
    undone, release = Event(), Event()

    def fail_once(*args, **kwargs):
        for error in failures:
            raise error
        return decide(*args, **kwargs)

    def pause_before_recording(*args):
        undone.set()
        assert release.wait(20)
        return record(*args)

    monkeypatch.setattr(processing, "decide_conversation", fail_once)
    monkeypatch.setattr(processing, "_record_failure", pause_before_recording)

    with ThreadPoolExecutor(max_workers=2) as executor:
        try:
            first, first_session = in_thread(executor, contact_id)
            assert undone.wait(10)
            second, second_session = in_thread(executor, contact_id)
            wait_until_blocked(second_session, first_session)
        finally:
            release.set()
        first.result(timeout=20)
        second.result(timeout=20)

    rows = InboundMessage.objects.order_by("received_at").values_list("status", "attempts")
    assert list(rows) == [("failed", 5), ("processed", 0)]
    assert OutboundMessage.objects.count() == 1


def end_idle_session(cursor):
    cursor.execute("SET LOCAL idle_in_transaction_session_timeout = '10ms'")
    wait_until(
        "SELECT NOT EXISTS (SELECT 1 FROM pg_stat_activity WHERE pid = %s)",
        [connection.connection.info.backend_pid],
    )
    cursor.execute("SELECT 1")


def run_out_of_memory(cursor):
    cursor.execute("DO $$ BEGIN RAISE EXCEPTION USING ERRCODE = '53200'; END $$")


def exceed_statement_timeout(cursor):
    cursor.execute("SET LOCAL statement_timeout = '10ms'")
    cursor.execute("SELECT pg_sleep(5)")


def lose_a_deadlock(cursor):
    cursor.execute("SET LOCAL deadlock_timeout = '10ms'")
    cursor.execute("SELECT pg_advisory_xact_lock(2)")
    with admin_session() as other, ThreadPoolExecutor(max_workers=1) as executor:
        # Only the session that checks for deadlocks is cancelled, so the other must not check.
        other.execute("SET deadlock_timeout = '1min'")
        other.execute("SET statement_timeout = '20s'")
        other.execute("SELECT pg_advisory_lock(1)")
        executor.submit(other.execute, "SELECT pg_advisory_lock(2)")
        try:
            wait_until_blocked(other.info.backend_pid, connection.connection.info.backend_pid)
            cursor.execute("SELECT pg_advisory_xact_lock(1)")
        finally:
            other.cancel_safe()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("fail", "sqlstate", "attempts"),
    [
        (end_idle_session, "25P03", 0),
        (run_out_of_memory, "53200", 0),
        (exceed_statement_timeout, "57014", 1),
        (lose_a_deadlock, "40P01", 1),
    ],
)
def test_only_failures_of_the_database_itself_are_not_counted(
    monkeypatch, fail, sqlstate, attempts
):
    (contact_id,) = save(text("wamid.1"))
    seen = []

    def fail_in_the_database(*_, **__):
        try:
            with connection.cursor() as cursor:
                fail(cursor)
        except DatabaseError as error:
            seen.append(error.__cause__.sqlstate)
            raise

    monkeypatch.setattr(processing, "decide_conversation", fail_in_the_database)

    process_contact(contact_id)

    assert seen == [sqlstate]
    assert InboundMessage.objects.values_list("status", "attempts").get() == ("pending", attempts)
    assert not OutboundMessage.objects.exists()


@pytest.mark.django_db(transaction=True)
def test_deferred_foreign_key_refusal_counts_as_an_attempt(monkeypatch):
    (contact_id,) = save(text("wamid.1"))
    decide = processing.decide_conversation

    def decide_and_break_a_reference(*args, **kwargs):
        # PostgreSQL would only refuse this row at the commit.
        Conversation.objects.create(
            contact_id=0, step="confirming", token="token", expires_at=timezone.now()
        )
        return decide(*args, **kwargs)

    monkeypatch.setattr(processing, "decide_conversation", decide_and_break_a_reference)

    process_contact(contact_id)

    assert InboundMessage.objects.values_list("status", "attempts").get() == ("pending", 1)
    assert not OutboundMessage.objects.exists()
