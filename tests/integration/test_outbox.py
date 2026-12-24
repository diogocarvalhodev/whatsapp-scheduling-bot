import logging
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from email.utils import format_datetime
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import connection, transaction
from django.utils import timezone

from bot import meta, outbox, processing, tasks
from bot.conversation_messages import text_message
from bot.models import Contact, InboundKind, InboundMessage, OutboundMessage
from bot.queue import SEND_CONTACT
from tests.meta_payload import PHONE, PHONE_NUMBER_ID

TOKEN = "marked-access-token"
CONTENT = "marked-outbound-content"
MARKERS = (TOKEN, PHONE, CONTENT)
SUCCESS = b'{"messages":[{"id":"wamid.synthetic"}]}'

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def server(meta_server, settings, caplog):
    meta_server.requests.clear()
    original = meta_server.reply
    settings.META_API_BASE_URL = meta_server.url
    settings.WHATSAPP_ACCESS_TOKEN = TOKEN
    settings.WHATSAPP_PHONE_NUMBER_ID = PHONE_NUMBER_ID
    log = logging.getLogger("bot")
    log.addHandler(caplog.handler)
    try:
        yield meta_server
    finally:
        meta_server.reply = original
        log.removeHandler(caplog.handler)


def create_reply(content=CONTENT, *, contact=None):
    return OutboundMessage.objects.create(
        contact=contact or Contact.objects.create(wa_id=PHONE),
        payload=text_message(content),
        logical_key=uuid4().hex,
        next_attempt_at=outbox._database_now() - timedelta(seconds=1),
    )


@pytest.mark.parametrize(
    ("status", "body", "state", "code"),
    [
        (201, SUCCESS, "sent", ""),
        (204, b"", "uncertain", "invalid_provider_response"),
        (200, b'{"messages":[{}]}', "uncertain", "invalid_provider_response"),
        (200, b"bad json", "uncertain", "invalid_provider_response"),
        (200, SUCCESS + b" " * meta.MAX_RESPONSE_BYTES, "uncertain", "invalid_provider_response"),
        (302, b"", "uncertain", "invalid_provider_response"),
        (429, b"rate limit", "pending", "rate_limited"),
        (400, " ".join(MARKERS).encode(), "failed", "provider_rejected"),
        (503, " ".join(MARKERS).encode(), "uncertain", "provider_unavailable"),
    ],
)
def test_http_results(server, status, body, state, code, caplog, capsys, monkeypatch):
    # With environment proxies enabled, even the request to this local server would fail.
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    caplog.set_level(logging.DEBUG)
    server.reply = lambda handler: handler.respond(
        status, body, Location=f"{server.url}/redirected", X_Marked=TOKEN
    )
    message = create_reply()
    tasks.send_contact(message.contact_id)
    message.refresh_from_db()

    assert (message.status, message.error, message.attempts) == (state, code, 1)
    assert message.claim_token is message.lease_until is None
    assert message.provider_message_id == ("wamid.synthetic" if state == "sent" else "")
    ((path, headers, payload),) = server.requests
    assert path == f"/v-test/{PHONE_NUMBER_ID}/messages"
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert headers["Content-Type"] == "application/json"
    assert payload == {**message.payload, "to": PHONE}
    assert "to" not in message.payload
    captured = capsys.readouterr()
    for value in MARKERS:
        assert (
            value not in caplog.text + captured.err + captured.out + repr(message) + message.error
        )


@pytest.mark.parametrize("failure", ["refused", "dropped"])
def test_connection_failure_after_or_before_request(server, settings, failure):
    message = create_reply()
    # Reserve a port with no listener, so refusal cannot depend on an arbitrary free port.
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        if failure == "refused":
            settings.META_API_BASE_URL = f"http://127.0.0.1:{reserved.getsockname()[1]}"
        else:
            server.reply = lambda handler: handler.connection.shutdown(socket.SHUT_RDWR)
        tasks.send_contact(message.contact_id)
    message.refresh_from_db()
    assert (message.status, message.error, len(server.requests)) == (
        ("pending", "connection_not_opened", 0)
        if failure == "refused"
        else ("uncertain", "connection_lost", 1)
    )


def test_total_timeout_with_body_bytes_arriving_continuously(server, monkeypatch):
    monkeypatch.setattr(meta, "CONNECT_TIMEOUT_SECONDS", 2.0, raising=False)
    monkeypatch.setattr(meta, "SEND_TIMEOUT_SECONDS", 2.5)

    def drip(handler):
        handler.send_response(200)
        handler.send_header("Content-Length", "100")
        handler.end_headers()
        try:
            for _ in range(100):
                handler.wfile.write(b" ")
                time.sleep(0.05)
        except OSError:
            pass  # The client cancelled; even with frequent bytes the absolute deadline wins.

    server.reply = drip
    message = create_reply()
    start = time.monotonic()
    tasks.send_contact(message.contact_id)
    assert 2.5 <= time.monotonic() - start < 4
    message.refresh_from_db()
    assert (message.status, message.error, len(server.requests)) == ("uncertain", "send_timeout", 1)


def test_connection_timeout_during_dns(server, settings, monkeypatch):
    monkeypatch.setattr(meta, "CONNECT_TIMEOUT_SECONDS", 2.0, raising=False)
    monkeypatch.setattr(meta, "SEND_TIMEOUT_SECONDS", 4.0)
    settings.META_API_BASE_URL = f"http://simulator.test:{server.server_port}"
    resolve = socket.getaddrinfo
    entered, release, finished = Event(), Event(), Event()

    def blocked(host, *args, **kwargs):
        if host not in ("simulator.test", b"simulator.test"):
            return resolve(host, *args, **kwargs)
        entered.set()
        try:
            assert release.wait(7)
            return resolve("127.0.0.1", *args, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    message = create_reply()
    try:
        start = time.monotonic()
        tasks.send_contact(message.contact_id)
        assert entered.is_set() and not finished.is_set()
        elapsed = time.monotonic() - start
    finally:
        release.set()
        assert finished.wait(5)
    message.refresh_from_db()
    assert (message.status, message.error, len(server.requests)) == (
        "pending",
        "connection_not_opened",
        0,
    )
    assert elapsed < 3.5


def test_connection_timeout_during_tls(settings, monkeypatch):
    monkeypatch.setattr(meta, "CONNECT_TIMEOUT_SECONDS", 2.5, raising=False)
    monkeypatch.setattr(meta, "SEND_TIMEOUT_SECONDS", 5.0)
    release = Event()
    message = create_reply()
    resolve = socket.getaddrinfo

    def slow_dns(host, *args, **kwargs):
        if host in ("simulator.test", b"simulator.test"):
            # A fresh TLS budget would wait this extra second past the connection deadline.
            time.sleep(1)
            host = "127.0.0.1"
        return resolve(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", slow_dns)

    with socket.socket() as listener, ThreadPoolExecutor(max_workers=1) as executor:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(5)
        settings.META_API_BASE_URL = f"https://simulator.test:{listener.getsockname()[1]}"

        def read_client_hello():
            peer, _ = listener.accept()
            with peer:
                peer.settimeout(5)
                first_byte = peer.recv(1)
                assert release.wait(7)
                return first_byte

        hello = executor.submit(read_client_hello)
        try:
            start = time.monotonic()
            tasks.send_contact(message.contact_id)
            elapsed = time.monotonic() - start
        finally:
            release.set()
        assert hello.result(timeout=6) == b"\x16"  # TLS handshake record.

    message.refresh_from_db()
    assert (message.status, message.error, message.attempts) == (
        "pending",
        "connection_not_opened",
        1,
    )
    assert elapsed < 3.4


def run_sender(contact_id):
    try:
        tasks.send_contact(contact_id)
    finally:
        connection.close()


def test_two_workers_preserve_order_across_a_retry(server, publications):
    first = create_reply("first")
    second = create_reply("second", contact=first.contact)
    entered, release = Event(), Event()

    def reply(handler):
        if len(server.requests) == 1:
            entered.set()
            assert release.wait(10)
            handler.respond(429)
        else:
            handler.respond()

    server.reply = reply
    with ThreadPoolExecutor(max_workers=2) as executor:
        active = executor.submit(run_sender, first.contact_id)
        try:
            assert entered.wait(10)
            # A separate connection sees the committed claim and can take the contact lock
            # while the HTTP response is blocked.
            first.refresh_from_db()
            assert first.status == "sending"
            assert (
                timedelta(seconds=20) < first.lease_until - outbox._database_now() <= outbox.LEASE
            )
            executor.submit(run_sender, first.contact_id).result(timeout=5)
            assert len(server.requests) == 1
        finally:
            release.set()
        active.result(timeout=10)

    tasks.sweep()
    tasks.send_contact(first.contact_id)
    assert publications == []
    assert len(server.requests) == 1
    first.refresh_from_db()
    assert first.status == "pending"
    OutboundMessage.objects.filter(pk=first.pk).update(next_attempt_at=outbox._database_now())
    tasks.sweep()
    tasks.sweep()
    assert publications == [(SEND_CONTACT, first.contact_id)] * 2
    for _, contact_id in publications:
        tasks.send_contact(contact_id)
    assert [request[2]["text"]["body"] for request in server.requests] == [
        "first",
        "first",
        "second",
    ]
    first.refresh_from_db()
    second.refresh_from_db()
    assert (first.status, first.attempts, second.status, second.attempts) == ("sent", 2, "sent", 1)


def test_retry_disposition_and_delays(server):
    first = create_reply("first")
    second = create_reply("second", contact=first.contact)
    for attempt, (header, delay) in enumerate(
        [("1", 10), ("malformed", 20), ("", 40), ("", 80), ("", None)], start=1
    ):
        server.reply = lambda handler, header=header: handler.respond(429, Retry_After=header)
        before = outbox._database_now()
        tasks.send_contact(first.contact_id)
        first.refresh_from_db()
        assert first.attempts == attempt
        if delay is not None:
            assert first.status == "pending"
            interval = timedelta(seconds=delay)
            assert before + interval <= first.next_attempt_at <= outbox._database_now() + interval
            OutboundMessage.objects.filter(pk=first.pk).update(
                next_attempt_at=outbox._database_now()
            )
    assert first.status == "failed"
    second.refresh_from_db()
    assert second.attempts == 1  # The fifth failure releases the next reply.
    assert len(server.requests) == 6


@pytest.mark.parametrize("header", ["90", "date", "90000000"])
def test_retry_after_overrides_backoff_up_to_five_minutes(server, header):
    message = create_reply()
    before = outbox._database_now()
    date = (before + timedelta(seconds=90)).replace(microsecond=0)
    server.reply = lambda handler: handler.respond(
        429, Retry_After=format_datetime(date, usegmt=True) if header == "date" else header
    )
    tasks.send_contact(message.contact_id)
    message.refresh_from_db()
    delay = timedelta(seconds=300 if header == "90000000" else 90)
    if header == "date":
        assert message.next_attempt_at == date
    else:
        assert before + delay <= message.next_attempt_at <= outbox._database_now() + delay


@pytest.mark.parametrize("changed", [True, False])
def test_stale_result_is_discarded(caplog, changed):
    message = create_reply()
    claim = outbox._claim(message.contact_id)
    updates = {"claim_token": uuid4()} if changed else {"lease_until": outbox._database_now()}
    OutboundMessage.objects.filter(pk=message.pk).update(**updates)
    result = meta.SendResult(meta.OutboundStatus.SENT, provider_id=CONTENT)
    assert not outbox._finish(message.contact_id, claim, result)
    message.refresh_from_db()
    assert message.status == "sending" and not message.provider_message_id
    assert f"code={'claim_changed' if changed else 'lease_expired'}" in caplog.text
    for value in MARKERS:
        assert value not in repr(claim) + repr(result) + caplog.text


def test_lease_is_checked_after_waiting_on_the_contact_lock(monkeypatch, caplog):
    message = create_reply()
    claim = outbox._claim(message.contact_id)
    result = meta.SendResult(meta.OutboundStatus.SENT, provider_id="wamid.synthetic")
    entered = Event()
    lock_contact = outbox._lock_contact

    def lock_after_transaction_starts(contact_id):
        # Establish the result transaction's timestamp while its lease is still valid.
        with connection.cursor() as cursor:
            cursor.execute("SELECT CURRENT_TIMESTAMP")
        entered.set()
        return lock_contact(contact_id)

    def finish():
        try:
            return outbox._finish(message.contact_id, claim, result)
        finally:
            connection.close()

    monkeypatch.setattr(outbox, "_lock_contact", lock_after_transaction_starts)
    with ThreadPoolExecutor(max_workers=1) as executor:
        with transaction.atomic():
            lock_contact(message.contact_id)
            pending = executor.submit(finish)
            assert entered.wait(5)
            OutboundMessage.objects.filter(pk=message.pk).update(lease_until=outbox._database_now())
        assert not pending.result(timeout=5)
    message.refresh_from_db()
    assert message.status == "sending" and not message.provider_message_id
    assert "code=lease_expired" in caplog.text


def test_claim_that_expires_before_the_http_step_never_sends(server, monkeypatch):
    monkeypatch.setattr(outbox, "LEASE", timedelta())
    message = create_reply()
    tasks.send_contact(message.contact_id)
    tasks.sweep()
    message.refresh_from_db()
    assert (message.status, message.error, len(server.requests)) == (
        "uncertain",
        "lease_expired",
        0,
    )


def test_publish_only_after_processing_commits(publications, monkeypatch):
    contact = Contact.objects.create(wa_id=PHONE)
    inbound = InboundMessage.objects.create(
        contact=contact,
        message_id="wamid.synthetic",
        kind=InboundKind.TEXT,
        received_at=timezone.now(),
    )
    with transaction.atomic():
        processing.process_contact(contact.pk)
        assert publications == []
        transaction.set_rollback(True)
    assert not OutboundMessage.objects.exists()
    inbound.refresh_from_db()
    assert inbound.status == "pending" and publications == []
    before = outbox._database_now()
    host_now = before + timedelta(minutes=5)
    monkeypatch.setattr(processing, "timezone", SimpleNamespace(now=lambda: host_now))
    with transaction.atomic():
        processing.process_contact(contact.pk)
        assert publications == []
    assert publications == [(SEND_CONTACT, contact.pk)]
    assert before <= OutboundMessage.objects.get().next_attempt_at <= outbox._database_now()


@pytest.mark.parametrize("failing", ["inbound", "outbound"])
def test_sweeps_are_isolated(monkeypatch, caplog, failing):
    called = []

    def sweep(direction):
        called.append(direction)
        if direction == failing:
            raise RuntimeError(" ".join(MARKERS))

    monkeypatch.setattr(processing, "sweep_inbound", lambda: sweep("inbound"))
    monkeypatch.setattr(outbox, "sweep_outbound", lambda: sweep("outbound"))
    tasks.sweep()
    assert called == ["inbound", "outbound"]
    assert f"code=sweep_interrupted direction={failing} type=RuntimeError" in caplog.text
    assert all(value not in caplog.text for value in MARKERS)


def test_unexpected_send_error_never_reaches_celery(monkeypatch, caplog):
    message = create_reply()

    def fail(*args, **kwargs):
        raise RuntimeError(" ".join(MARKERS))

    monkeypatch.setattr(meta, "send", fail)
    tasks.send_contact(message.contact_id)
    message.refresh_from_db()
    assert message.status == "sending"
    assert "code=send_interrupted" in caplog.text
    assert "type=RuntimeError" in caplog.text
    assert all(value not in caplog.text for value in MARKERS)
