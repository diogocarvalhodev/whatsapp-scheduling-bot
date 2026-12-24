import contextlib
import logging
import socket
import threading
import time

import pytest
from django.db import transaction
from django.test import Client
from django.utils import timezone

from bot.inbox import save_messages
from bot.models import Contact, InboundMessage
from bot.payload import parse_webhook
from bot.queue import publish
from config import celery_app
from tests.meta_payload import APP_SECRET, OTHER_PHONE, PHONE_NUMBER_ID, encode, sign, text


@pytest.fixture
def broker_socket():
    """Point the broker at a reserved local port, which refuses connections until it listens."""
    original = celery_app.conf.broker_url
    threads = set(threading.enumerate())
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        celery_app.conf.broker_url = f"redis://127.0.0.1:{server.getsockname()[1]}/0"
        yield server
    # A late publication must not reach the restored broker.
    for thread in set(threading.enumerate()) - threads:
        thread.join(10)
        assert not thread.is_alive()
    celery_app.conf.broker_url = original


def test_publishing_connects_only_once(broker_socket):
    broker_socket.listen()
    broker_socket.settimeout(10)
    connections = []

    def drop_connections():
        with contextlib.suppress(OSError):
            while True:
                broker_socket.accept()[0].close()
                connections.append(1)

    server = threading.Thread(target=drop_connections)
    server.start()
    publish("bot.ping", [1, 2])
    broker_socket.close()
    server.join(10)

    assert len(connections) == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("silent", [False, True])
def test_webhook_answers_quickly_and_keeps_the_message_without_redis(
    broker_socket, silent, real_queue, settings, caplog
):
    if silent:
        # The system accepts the connection, but nobody ever answers.
        broker_socket.listen()
    settings.WHATSAPP_APP_SECRET = APP_SECRET
    settings.WHATSAPP_PHONE_NUMBER_ID = PHONE_NUMBER_ID
    body = encode(text("wamid.1"), text("wamid.2", OTHER_PHONE))
    logger = logging.getLogger("bot")
    logger.addHandler(caplog.handler)
    try:
        started = time.monotonic()
        response = Client().post(
            "/webhook",
            data=body,
            content_type="application/json",
            headers={"X-Hub-Signature-256": sign(body)},
        )
        elapsed = time.monotonic() - started
    finally:
        logger.removeHandler(caplog.handler)

    assert response.status_code == 200
    assert elapsed < 2
    assert list(InboundMessage.objects.values_list("status", flat=True)) == ["pending"] * 2
    assert "publish_failed code=broker_" in caplog.text


@pytest.mark.django_db(transaction=True)
def test_contacts_are_published_once_after_the_commit(publications):
    messages = parse_webhook(encode(text("wamid.1"), text("wamid.2")), PHONE_NUMBER_ID).messages

    with transaction.atomic():
        save_messages(messages, received_at=timezone.now())
        assert publications == []
    contact_id = Contact.objects.get().pk
    assert publications == [("bot.process_contact", contact_id)]

    # A repeated delivery brings nothing new to process.
    save_messages(messages, received_at=timezone.now())
    assert len(publications) == 1
