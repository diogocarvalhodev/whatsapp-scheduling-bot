from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from django.db import IntegrityError, connection, transaction

from bot.models import (
    Contact,
    Conversation,
    InboundKind,
    InboundMessage,
    OutboundMessage,
    OutboundStatus,
    Resource,
    Slot,
)

START = datetime(2030, 1, 2, 12, tzinfo=UTC)


@pytest.mark.django_db
def test_slot_constraint_enforces_half_hour():
    resource = Resource.objects.create(name="Agenda")
    Slot.objects.create(resource=resource, starts_at=START)
    for shift in (timedelta(minutes=15), timedelta(seconds=1), timedelta(microseconds=1)):
        with pytest.raises(IntegrityError), transaction.atomic():
            Slot.objects.create(resource=resource, starts_at=START + shift)


@pytest.mark.django_db
def test_slot_uniqueness_starts_with_the_time_column():
    resource = Resource.objects.create(name="Agenda")
    other = Resource.objects.create(name="Outra agenda")
    Slot.objects.create(resource=resource, starts_at=START)
    Slot.objects.create(resource=other, starts_at=START)
    with pytest.raises(IntegrityError) as caught, transaction.atomic():
        Slot.objects.create(resource=resource, starts_at=START)

    name = caught.value.__cause__.diag.constraint_name
    with connection.cursor() as cursor:
        constraint = connection.introspection.get_constraints(cursor, Slot._meta.db_table)[name]
    assert constraint["unique"]
    assert constraint["columns"] == ["starts_at", "resource_id"]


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


@pytest.mark.django_db
def test_inbound_selection_id_is_reserved_for_selections():
    contact = Contact.objects.create(wa_id="5500000000001")
    inbound = InboundMessage.objects.create(
        contact=contact,
        message_id="incoming-1",
        received_at=START,
        kind=InboundKind.SELECTION,
        selection_id="synthetic-option",
    )
    for kind in (InboundKind.TEXT, InboundKind.UNSUPPORTED):
        with pytest.raises(IntegrityError) as caught, transaction.atomic():
            InboundMessage.objects.filter(pk=inbound.pk).update(kind=kind)
        assert caught.value.__cause__.diag.constraint_name == "inbound_selection_id_matches_kind"


@pytest.mark.django_db
def test_outbound_sending_requires_both_claim_token_and_lease():
    contact = Contact.objects.create(wa_id="5500000000001")
    outbound = OutboundMessage.objects.create(
        contact=contact, logical_key="reply:1", payload={}, next_attempt_at=START
    )
    message = OutboundMessage.objects.filter(pk=outbound.pk)
    token = uuid4()
    for claim_token, lease_until in ((None, START), (token, None)):
        with pytest.raises(IntegrityError) as caught, transaction.atomic():
            message.update(
                status=OutboundStatus.SENDING, claim_token=claim_token, lease_until=lease_until
            )
        assert caught.value.__cause__.diag.constraint_name == "outbound_sending_requires_claim"

    message.update(status=OutboundStatus.SENDING, claim_token=token, lease_until=START)
    message.update(status=OutboundStatus.SENT)


@pytest.mark.django_db
def test_outbound_allows_at_most_one_sending_per_contact():
    contact = Contact.objects.create(wa_id="5500000000001")
    first = OutboundMessage.objects.create(
        contact=contact,
        logical_key="reply:1",
        payload={},
        next_attempt_at=START,
        status=OutboundStatus.SENDING,
        claim_token=uuid4(),
        lease_until=START,
    )
    second = OutboundMessage.objects.create(
        contact=contact, logical_key="reply:2", payload={}, next_attempt_at=START
    )
    with pytest.raises(IntegrityError) as caught, transaction.atomic():
        OutboundMessage.objects.filter(pk=second.pk).update(
            status=OutboundStatus.SENDING, claim_token=uuid4(), lease_until=START
        )
    assert caught.value.__cause__.diag.constraint_name == "outbound_one_sending_per_contact"

    OutboundMessage.objects.filter(pk=first.pk).update(status=OutboundStatus.SENT)
    OutboundMessage.objects.filter(pk=second.pk).update(
        status=OutboundStatus.SENDING, claim_token=uuid4(), lease_until=START
    )
