import logging
from dataclasses import replace
from datetime import datetime, timedelta
from uuid import uuid4

from django.conf import settings
from django.db import Error as DatabaseFailure
from django.db import InterfaceError, OperationalError, transaction
from django.utils import timezone

from bot.booking import available_slots, reserve_slot
from bot.conversation import (
    ConversationDecision,
    ConversationEvent,
    ConversationOptions,
    ConversationState,
    ServiceOption,
    SlotOption,
    UpcomingBooking,
    apply_booking_result,
    decide_conversation,
)
from bot.models import (
    Booking,
    Contact,
    Conversation,
    ConversationStep,
    InboundError,
    InboundKind,
    InboundMessage,
    InboundStatus,
    OutboundMessage,
    Service,
    Slot,
)
from bot.queue import PROCESS_CONTACT, publish

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 5
STALE_AFTER = timedelta(seconds=30)


def process_contact(contact_id: int) -> None:
    """Process the pending messages of one contact, oldest first."""
    try:
        while _process_next(contact_id):
            pass
    except Exception as error:
        # The message stays pending and the sweep tries again. The error text may quote a row,
        # so it must not reach Celery, which would log it.
        logger.error(
            "inbound_interrupted code=%s contact=%d type=%s",
            "database_error" if isinstance(error, DatabaseFailure) else "unexpected_error",
            contact_id,
            type(error).__name__,
        )


def sweep_inbound() -> None:
    """Publish again the contacts whose messages have been waiting for too long."""
    try:
        contact_ids = list(
            InboundMessage.objects.filter(
                status=InboundStatus.PENDING, received_at__lt=timezone.now() - STALE_AFTER
            )
            .order_by("contact_id")
            .values_list("contact_id", flat=True)
            .distinct()
        )
    except DatabaseFailure as error:
        logger.error("sweep_failed code=database_error type=%s", type(error).__name__)
        return
    publish(PROCESS_CONTACT, contact_ids)


def _process_next(contact_id: int) -> bool:
    """Process one message and tell whether to look for the next one."""
    message: InboundMessage | None = None
    try:
        with transaction.atomic():
            contact = _lock_contact(contact_id)
            if contact is None:
                return False
            message = (
                InboundMessage.objects.filter(contact=contact, status=InboundStatus.PENDING)
                .order_by("received_at", "id")
                .first()
            )
            if message is None:
                return False
            _apply(contact, message, now=timezone.now())
    except Exception as error:
        if message is None or _database_is_unavailable(error):
            raise
        return _record_failure(contact_id, message.pk, error)
    return True


def _lock_contact(contact_id: int) -> Contact | None:
    # A plain FOR UPDATE would block the webhook, whose new messages reference this row.
    return Contact.objects.select_for_update(no_key=True).filter(pk=contact_id).first()


def _apply(contact: Contact, message: InboundMessage, *, now: datetime) -> None:
    """Write every effect of one message. Must run in the transaction that locked the contact."""
    row = Conversation.objects.select_related("slot").filter(contact=contact).first()
    options = _load_options(contact, row, now)
    decision = decide_conversation(
        _state(row),
        ConversationEvent(InboundKind(message.kind), message.received_at, message.selection_id),
        options,
        now=now,
        generate_token=lambda: uuid4().hex,
    )
    if decision.action is not None and decision.state is not None:
        action = decision.action
        result = reserve_slot(
            Slot.objects.get(pk=action.slot.id),
            Service.objects.get(pk=action.service.id),
            contact,
            now=now,
        )
        # Another contact may have taken slots since the options were loaded.
        options = replace(options, available_slots=_slot_options(now))
        decision = apply_booking_result(decision.state, action, result, options, now=now)

    _save_conversation(contact, decision)
    OutboundMessage.objects.create(
        logical_key=f"reply:{message.pk}",
        contact=contact,
        payload=decision.response,
        next_attempt_at=now,
    )
    message.status = InboundStatus.PROCESSED
    message.processed_at = now
    message.save(update_fields=["status", "processed_at"])


def _state(row: Conversation | None) -> ConversationState | None:
    if row is None:
        return None
    return ConversationState(
        step=ConversationStep(row.step),
        token=row.token,
        expires_at=row.expires_at,
        service_id=row.service_id,
        slot_id=row.slot_id,
    )


def _slot_options(now: datetime) -> tuple[SlotOption, ...]:
    return tuple(SlotOption(slot.pk, slot.starts_at) for slot in available_slots(now=now))


def _load_options(
    contact: Contact, conversation: Conversation | None, now: datetime
) -> ConversationOptions:
    selected = conversation.slot if conversation else None
    booking = (
        Booking.objects.select_related("service", "slot")
        .filter(contact=contact, slot__starts_at__gt=now)
        .order_by("slot__starts_at", "id")
        .first()
    )
    return ConversationOptions(
        display_time_zone=settings.DISPLAY_TIME_ZONE,
        active_services=tuple(
            ServiceOption(service.pk, service.name)
            for service in Service.objects.filter(active=True).order_by("id")
        ),
        available_slots=_slot_options(now),
        selected_slot=SlotOption(selected.pk, selected.starts_at) if selected else None,
        next_booking=(
            UpcomingBooking(booking.service.name, booking.slot.starts_at) if booking else None
        ),
    )


def _save_conversation(contact: Contact, decision: ConversationDecision) -> None:
    state = decision.state
    if state is None:
        Conversation.objects.filter(contact=contact).delete()
        return
    Conversation.objects.update_or_create(
        contact=contact,
        defaults={
            "step": state.step,
            "token": state.token,
            "expires_at": state.expires_at,
            "service_id": state.service_id,
            "slot_id": state.slot_id,
        },
    )


def _record_failure(contact_id: int, message_id: int, error: Exception) -> bool:
    """Count the attempt after the rollback; on the last one, let the next message through."""
    with transaction.atomic():
        _lock_contact(contact_id)
        message = InboundMessage.objects.filter(pk=message_id, status=InboundStatus.PENDING).first()
        if message is None:
            # Another task processed it between the rollback and this lock.
            return True
        message.attempts += 1
        gave_up = message.attempts >= MAX_ATTEMPTS
        if gave_up:
            message.status = InboundStatus.FAILED
            message.error = InboundError.PROCESSING_FAILED
        message.save(update_fields=["attempts", "status", "error"])
    logger.error(
        "inbound_failed code=%s message=%d attempt=%d type=%s",
        InboundError.PROCESSING_FAILED.value,
        message_id,
        message.attempts,
        type(error).__name__,
    )
    # Before the last attempt the task stops, so later messages cannot overtake this one.
    return gave_up


def _database_is_unavailable(error: Exception) -> bool:
    """Tell an outage from an error caused by the message, such as a refused row."""
    if isinstance(error, InterfaceError):
        return True
    if not isinstance(error, OperationalError):
        return False
    # Without a code, the server did not answer. Classes: 08 is connection, 53 is lack of
    # resources and 57P is shutdown or startup.
    sqlstate = getattr(error.__cause__, "sqlstate", None)
    return sqlstate is None or sqlstate.startswith(("08", "53", "57P"))
