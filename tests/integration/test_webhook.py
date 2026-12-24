import io
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from wsgiref.util import setup_testing_defaults

import pytest
from django.db import InterfaceError, OperationalError, connection, transaction
from django.test import Client

from bot.inbox import save_messages
from bot.models import Contact, InboundMessage
from bot.payload import parse_webhook
from config.wsgi import application
from tests.meta_payload import (
    APP_SECRET,
    OTHER_PHONE,
    PHONE,
    PHONE_NUMBER_ID,
    VERIFY_TOKEN,
    change,
    encode,
    envelope,
    reply,
    sign,
    text,
)

MAX_BODY = 3 * 1024 * 1024
NOW = datetime(2030, 1, 2, 12, tzinfo=UTC)


@pytest.fixture(autouse=True)
def account(settings):
    settings.WHATSAPP_APP_SECRET = APP_SECRET
    settings.WHATSAPP_VERIFY_TOKEN = VERIFY_TOKEN
    settings.WHATSAPP_PHONE_NUMBER_ID = PHONE_NUMBER_ID


@pytest.fixture(autouse=True)
def bot_logs(caplog):
    # The application logger does not propagate to the root, where caplog listens.
    logger = logging.getLogger("bot")
    logger.addHandler(caplog.handler)
    yield
    logger.removeHandler(caplog.handler)


def wsgi_post(stream, signature="", **environ):
    """Call the WSGI application as a server would, without the test client's own handling."""
    environ |= {
        "REQUEST_METHOD": "POST",
        "PATH_INFO": "/webhook",
        "HTTP_X_HUB_SIGNATURE_256": signature,
        "wsgi.input": stream,
    }
    setup_testing_defaults(environ)
    statuses = []
    response = application(environ, lambda status, headers: statuses.append(status))
    response.close()
    return int(statuses[0].split()[0])


def post(body, signature=None, client=None):
    return (client or Client()).post(
        "/webhook",
        data=body,
        content_type="application/json",
        headers={"X-Hub-Signature-256": sign(body) if signature is None else signature},
    )


def save(*messages):
    parsed = parse_webhook(encode(*messages), PHONE_NUMBER_ID)
    return save_messages(parsed.messages, received_at=NOW)


def test_verification_returns_the_challenge_as_plain_text(client):
    query = {
        "hub.mode": "subscribe",
        "hub.verify_token": VERIFY_TOKEN,
        "hub.challenge": "<b>1158201444</b>",
    }
    response = client.get("/webhook", query)

    assert response.status_code == 200
    assert response.content == b"<b>1158201444</b>"
    assert response.headers["Content-Type"].startswith("text/plain")


@pytest.mark.parametrize(
    "changes",
    [
        {"hub.verify_token": "wrong"},
        {"hub.verify_token": "é"},
        {"hub.verify_token": None},
        {"hub.mode": "unsubscribe"},
        {"hub.mode": None},
        {"hub.challenge": None},
    ],
)
def test_verification_rejects_anything_else(client, changes):
    query = {"hub.mode": "subscribe", "hub.verify_token": VERIFY_TOKEN, "hub.challenge": "1"}
    query = {key: value for key, value in (query | changes).items() if value is not None}

    assert client.get("/webhook", query).status_code == 403


# Without the django_db mark, any database access in the tests below is an error.
@pytest.mark.parametrize("method", ["put", "patch", "delete", "head", "options"])
def test_other_methods_are_not_allowed(client, method):
    assert getattr(client, method)("/webhook").status_code == 405


@pytest.mark.parametrize(
    "signature", ["", "sha256=", "sha1=" + "0" * 64, "sha256=" + "0" * 64, "sha256=" + "é" * 64]
)
def test_bad_signature_is_rejected_before_reading_json(monkeypatch, signature):
    monkeypatch.setattr("bot.views.parse_webhook", lambda *_: pytest.fail("body was parsed"))

    assert post(encode(text("wamid.1")), signature).status_code == 403


def test_missing_signature_and_changed_byte_are_rejected(client):
    body = encode(text("wamid.1"))

    assert client.post("/webhook", body, content_type="application/json").status_code == 403
    assert post(body.replace(b"wamid.1", b"wamid.2"), sign(body)).status_code == 403


def test_oversized_body_is_rejected_without_reading_it(client):
    class Unread:
        def read(self, *_):
            pytest.fail("body was read")

        readline = read

    response = client.generic(
        "POST", "/webhook", **{"wsgi.input": Unread(), "CONTENT_LENGTH": str(MAX_BODY + 1)}
    )

    assert response.status_code == 413


def test_interrupted_body_is_a_bad_request(client):
    class Broken:
        def read(self, *_):
            raise OSError("connection reset")

        readline = read

    response = client.generic("POST", "/webhook", **{"wsgi.input": Broken(), "CONTENT_LENGTH": "9"})

    assert response.status_code == 400


@pytest.mark.django_db
def test_body_at_the_limit_is_accepted():
    assert post(encode(text("wamid.1")).ljust(MAX_BODY)).status_code == 200
    assert InboundMessage.objects.count() == 1


class Trickle(io.BytesIO):
    """Return less than requested, as a stream may do."""

    def read(self, size=-1):
        assert size >= 0, "unbounded read"
        return super().read(min(size, 1_000_000))


# The real application closes connections between requests, so a test transaction would break.
@pytest.mark.django_db(transaction=True)
def test_chunked_body_is_read_up_to_the_limit():
    body = encode(text("wamid.1")).ljust(MAX_BODY)
    chunked = {"wsgi.input_terminated": True}

    assert wsgi_post(Trickle(body), sign(body), **chunked) == 200
    assert InboundMessage.objects.count() == 1

    endless = Trickle(body + b" " * 1_000_000)
    assert wsgi_post(endless, sign(body), **chunked) == 413
    assert endless.tell() == MAX_BODY + 1


def test_malformed_chunk_is_a_bad_request():
    class Malformed:
        def read(self, *_):
            raise Exception("server-specific error")

        readline = read

    assert wsgi_post(Malformed(), **{"wsgi.input_terminated": True}) == 400


@pytest.mark.parametrize("length", ["abc", "-1", "1.5", "٣", "9" * 5_000])
def test_invalid_content_length_is_a_bad_request(length):
    body = encode(text("wamid.1"))

    assert wsgi_post(io.BytesIO(body), sign(body), CONTENT_LENGTH=length) == 400


def test_unusable_content_is_acknowledged_with_a_code(caplog):
    receipt = json.dumps(envelope(change(statuses=[{"id": "wamid.1"}]))).encode()

    assert post(b"{").status_code == 200
    assert post(receipt).status_code == 200
    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [
        ("WARNING", "webhook_discarded code=invalid_json count=1"),
        ("INFO", "webhook_discarded code=delivery_status count=1"),
    ]


@pytest.mark.django_db
def test_saves_batch_once_without_csrf_token():
    body = encode(
        text("wamid.z"),
        reply("wamid.a", "service:1"),
        text("wamid.z"),
        text("nul\0"),
        text("wamid.m", OTHER_PHONE),
    )
    client = Client(enforce_csrf_checks=True)

    assert post(body, client=client).status_code == 200
    assert post(body, client=client).status_code == 200

    # Arrival order survives, although rows are inserted in id order.
    rows = InboundMessage.objects.order_by("received_at", "id").values_list(
        "message_id", "contact__wa_id", "kind", "selection_id", "status", "attempts", "error"
    )
    assert list(rows) == [
        ("wamid.z", PHONE, "text", "", "pending", 0, ""),
        ("wamid.a", PHONE, "selection", "service:1", "pending", 0, ""),
        ("wamid.m", OTHER_PHONE, "text", "", "pending", 0, ""),
    ]
    assert Contact.objects.count() == 2


@pytest.mark.django_db
def test_save_returns_only_contacts_with_new_messages():
    first = save(text("wamid.1"), text("wamid.2"))
    second = save(text("wamid.1"), text("wamid.3", OTHER_PHONE))

    assert first == [Contact.objects.get(wa_id=PHONE).pk]
    assert second == [Contact.objects.get(wa_id=OTHER_PHONE).pk]
    assert save(text("wamid.1")) == []
    assert save() == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("contacts_exist", [False, True])
def test_simultaneous_batches_in_opposite_order_save_once_without_deadlock(contacts_exist):
    """The POST waits on the first row it shares with an open transaction, holding no other."""
    first, second = text("wamid.1", PHONE), text("wamid.2", OTHER_PHONE)
    if contacts_exist:
        # Then the two batches meet at the messages instead of at the contacts.
        Contact.objects.bulk_create([Contact(wa_id=PHONE), Contact(wa_id=OTHER_PHONE)])

    def concurrent_post():
        try:
            return post(encode(second, first)).status_code
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '5s'")
            save(first)
            response = executor.submit(concurrent_post)
            wait_until_blocking_another_session()
            save(second)
        assert response.result(timeout=10) == 200

    assert sorted(InboundMessage.objects.values_list("message_id", "contact__wa_id")) == [
        ("wamid.1", PHONE),
        ("wamid.2", OTHER_PHONE),
    ]
    assert Contact.objects.count() == 2


def wait_until_blocking_another_session():
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted"
                " AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
            )
            if cursor.fetchone()[0]:
                return
        time.sleep(0.01)
    pytest.fail("the concurrent request never waited for this transaction")


@pytest.mark.django_db
def test_database_failure_returns_503_and_saves_nothing(caplog):
    caplog.set_level(logging.DEBUG)
    with connection.cursor() as cursor:
        # A real refusal, after the contacts were inserted. Its message quotes the whole row.
        cursor.execute(
            "ALTER TABLE bot_inboundmessage"
            " ADD CONSTRAINT test_refusal CHECK (message_id <> 'wamid.marked')"
        )

    response = post(encode(text("wamid.1", OTHER_PHONE), reply("wamid.marked", "marked-choice")))

    assert response.status_code == 503
    assert Contact.objects.count() == 0
    assert InboundMessage.objects.count() == 0
    assert "webhook_failed code=database_error type=IntegrityError" in caplog.text
    assert "marked" not in caplog.text + response.text
    assert PHONE not in caplog.text


@pytest.mark.parametrize("error", [OperationalError, InterfaceError])
def test_unreachable_database_returns_503(monkeypatch, caplog, error):
    def fail(*_, **__):
        raise error("marked connection detail")

    monkeypatch.setattr("bot.views.save_messages", fail)

    assert post(encode(text("wamid.1"))).status_code == 503
    assert "marked" not in caplog.text


@pytest.mark.django_db
def test_personal_data_never_reaches_logs_or_responses(caplog, capfd):
    caplog.set_level(logging.DEBUG)
    phone, body_text, title = "5500000007777", "marked text", "marked title"
    valid = text("wamid.marked", phone, body_text)
    selection = reply("wamid.marked2", "marked-choice", phone=phone)
    selection["interactive"]["list_reply"]["title"] = title
    body = encode(valid, selection, text("marked\0", phone), text("wamid.marked3", f"+{phone}"))
    broken = json.dumps({"object": "marked", "text": body_text, "from": phone}).encode()

    responses = [
        post(body),
        post(broken),
        post(broken[:-1]),
        post(body, "sha256=marked"),
        post(body, sign(body, "marked-secret")),
    ]

    assert [response.status_code for response in responses] == [200, 200, 200, 403, 403]
    captured = capfd.readouterr()
    output = caplog.text + captured.out + captured.err + "".join(r.text for r in responses)
    assert "code=invalid_phone" in output
    for secret in ("marked", phone, APP_SECRET, sign(body), sign(body)[7:]):
        assert secret not in output
    assert InboundMessage.objects.count() == 2
