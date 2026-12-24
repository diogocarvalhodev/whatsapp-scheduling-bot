"""Serialize each contact's outgoing replies and recover abandoned sends from PostgreSQL."""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from time import monotonic
from typing import cast
from uuid import UUID, uuid4

from django.db import connection, transaction
from django.db.models import Exists, OuterRef, Subquery
from django.db.models.functions import Now

from bot import meta
from bot.models import Contact, OutboundError, OutboundMessage, OutboundStatus
from bot.queue import SEND_CONTACT, publish

logger = logging.getLogger(__name__)
LEASE = timedelta(seconds=30)
RETRY_DELAYS = tuple(timedelta(seconds=seconds) for seconds in (10, 20, 40, 80))


@dataclass(frozen=True)
class Claim:
    message_id: int
    token: UUID = field(repr=False)
    recipient: str = field(repr=False)
    payload: dict[str, object] = field(repr=False)
    lease_deadline: float = field(repr=False)


def send_contact(contact_id: int) -> None:
    try:
        while (claim := _claim(contact_id)) is not None:
            result = meta.send(claim.recipient, claim.payload, lease_deadline=claim.lease_deadline)
            if not _finish(contact_id, claim, result):
                break
    except Exception as error:
        # Celery must never receive an exception that quotes a request, response or row.
        logger.error(
            "outbound_interrupted code=send_interrupted contact=%d type=%s",
            contact_id,
            type(error).__name__,
        )


def sweep_outbound() -> None:
    sending = OutboundMessage.objects.filter(status=OutboundStatus.SENDING)
    expired_contacts = list(
        sending.filter(lease_until__lte=Now()).values_list("contact_id", flat=True)
    )
    for contact_id in expired_contacts:
        with transaction.atomic():
            if _lock_contact(contact_id, skip_locked=True) is not None:
                sending.filter(contact_id=contact_id, lease_until__lte=_database_now()).update(
                    status=OutboundStatus.UNCERTAIN,
                    error=OutboundError.LEASE_EXPIRED,
                    claim_token=None,
                    lease_until=None,
                )

    heads = (
        OutboundMessage.objects.filter(contact_id=OuterRef("pk"), status=OutboundStatus.PENDING)
        .order_by("pk")
        .values("next_attempt_at")[:1]
    )
    ready = (
        Contact.objects.alias(due_at=Subquery(heads))
        .filter(~Exists(sending.filter(contact_id=OuterRef("pk"))), due_at__lte=Now())
        .values_list("pk", flat=True)
    )
    publish(SEND_CONTACT, list(ready))


def _lock_contact(contact_id: int, *, skip_locked: bool = False) -> Contact | None:
    return (
        Contact.objects.select_for_update(no_key=True, skip_locked=skip_locked)
        .filter(pk=contact_id)
        .first()
    )


def _database_now() -> datetime:
    # Unlike CURRENT_TIMESTAMP, this clock advances while the transaction waits for a lock.
    with connection.cursor() as cursor:
        cursor.execute("SELECT clock_timestamp()")
        return cast(datetime, cursor.fetchone()[0])


def _claim(contact_id: int) -> Claim | None:
    with transaction.atomic(durable=True):
        contact = _lock_contact(contact_id)
        if contact is None:
            return None
        messages = OutboundMessage.objects.filter(contact_id=contact_id)
        if messages.filter(status=OutboundStatus.SENDING).exists():
            return None
        head = messages.filter(status=OutboundStatus.PENDING).order_by("pk").first()
        lease_deadline = monotonic() + LEASE.total_seconds()
        now = _database_now()
        if head is None or head.next_attempt_at > now:
            return None
        token = uuid4()
        messages.filter(pk=head.pk).update(
            status=OutboundStatus.SENDING,
            attempts=head.attempts + 1,
            claim_token=token,
            lease_until=now + LEASE,
        )
        return Claim(head.pk, token, contact.wa_id, head.payload, lease_deadline)


def _finish(contact_id: int, claim: Claim, result: meta.SendResult) -> bool:
    with transaction.atomic():
        _lock_contact(contact_id)
        row = (
            OutboundMessage.objects.select_for_update()
            .filter(pk=claim.message_id, contact_id=contact_id, status=OutboundStatus.SENDING)
            .first()
        )
        now = _database_now()
        if row is None or row.claim_token != claim.token:
            logger.warning(
                "outbound_result_discarded code=claim_changed message=%d", claim.message_id
            )
            return False
        if row.lease_until is None or row.lease_until <= now:
            logger.warning(
                "outbound_result_discarded code=lease_expired message=%d", claim.message_id
            )
            return False

        status = result.status
        next_attempt = row.next_attempt_at
        if status == OutboundStatus.PENDING:
            if row.attempts > len(RETRY_DELAYS):
                status = OutboundStatus.FAILED
            else:
                delay = RETRY_DELAYS[row.attempts - 1]
                retry_after = result.retry_after
                if isinstance(retry_after, datetime):
                    retry_after = retry_after - now
                if retry_after is not None:
                    delay = max(delay, min(retry_after, meta.MAX_RETRY_AFTER))
                next_attempt = now + delay

        OutboundMessage.objects.filter(pk=row.pk).update(
            status=status,
            error=result.error,
            provider_message_id=result.provider_id,
            next_attempt_at=next_attempt,
            claim_token=None,
            lease_until=None,
        )
        return status != OutboundStatus.PENDING
