from datetime import UTC, datetime, timedelta

import pytest
from django.db import IntegrityError, transaction

from bot.models import Contact, Conversation, InboundMessage, OutboundMessage, Resource, Slot

START = datetime(2030, 1, 2, 12, tzinfo=UTC)


@pytest.mark.django_db
def test_slot_constraint_enforces_half_hour_and_resource_uniqueness():
    resource = Resource.objects.create(name="Agenda")
    other = Resource.objects.create(name="Outra agenda")
    Slot.objects.create(resource=resource, starts_at=START)
    Slot.objects.create(resource=other, starts_at=START)
    for shift in (
        timedelta(),
        timedelta(minutes=15),
        timedelta(seconds=1),
        timedelta(microseconds=1),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            Slot.objects.create(resource=resource, starts_at=START + shift)
    assert Slot.objects.count() == 2


@pytest.mark.django_db
def test_message_and_conversation_constraints():
    contact = Contact.objects.create(wa_id="5500000000001")
    inbound = InboundMessage.objects.create(
        contact=contact, message_id="incoming-1", kind="text", received_at=START
    )
    outbound = OutboundMessage.objects.create(
        contact=contact, logical_key="reply:1", payload={}, next_attempt_at=START
    )
    conversation = Conversation.objects.create(
        contact=contact, step="choosing_service", token="synthetic-token", expires_at=START
    )
    for entry, field in (
        (inbound, "kind"),
        (inbound, "status"),
        (inbound, "error"),
        (outbound, "status"),
        (outbound, "error"),
        (conversation, "step"),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            type(entry).objects.filter(pk=entry.pk).update(**{field: "invalid"})

    for model, kwargs in (
        (Contact, {"wa_id": contact.wa_id}),
        (
            InboundMessage,
            {
                "contact": contact,
                "message_id": inbound.message_id,
                "kind": "text",
                "received_at": START,
            },
        ),
        (
            OutboundMessage,
            {
                "contact": contact,
                "logical_key": outbound.logical_key,
                "payload": {},
                "next_attempt_at": START,
            },
        ),
        (
            Conversation,
            {
                "contact": contact,
                "step": "choosing_service",
                "token": "other-token",
                "expires_at": START,
            },
        ),
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            model.objects.create(**kwargs)
