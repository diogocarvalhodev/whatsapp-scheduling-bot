import logging
import socket
import time

import pytest
from django.db import transaction
from django.test import Client
from django.utils import timezone

from bot.inbox import save_messages
from bot.models import Contact, InboundMessage
from bot.payload import parse_webhook
from config import celery_app
from tests.meta_payload import APP_SECRET, OTHER_PHONE, PHONE_NUMBER_ID, encode, sign, text


@pytest.fixture(params=["refused", "silent"])
def broken_redis(request):
    original = celery_app.conf.broker_url
    with socket.create_server(("127.0.0.1", 0)) as server:
        # A silent server accepts the connection and never answers.
        port = server.getsockname()[1] if request.param == "silent" else 1
        celery_app.conf.broker_url = f"redis://127.0.0.1:{port}/0"
        yield
        celery_app.conf.broker_url = original


@pytest.mark.django_db(transaction=True)
def test_webhook_answers_quickly_and_keeps_the_message_without_redis(
    broken_redis, real_queue, settings, caplog
):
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
