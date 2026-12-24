from datetime import datetime
from enum import StrEnum

from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, QuerySet
from psycopg.errors import UniqueViolation

from bot.models import BOOKING_SLOT_UNIQUE, Booking, Contact, Service, Slot


class BookingResult(StrEnum):
    RESERVED = "reserved"
    OCCUPIED = "occupied"
    PAST = "past"


def reserve_slot(slot: Slot, service: Service, contact: Contact, *, now: datetime) -> BookingResult:
    if slot.starts_at <= now:
        return BookingResult.PAST

    try:
        with transaction.atomic():
            Booking.objects.create(slot=slot, service=service, contact=contact)
    except IntegrityError as error:
        cause = error.__cause__
        if isinstance(cause, UniqueViolation) and cause.diag.constraint_name == BOOKING_SLOT_UNIQUE:
            return BookingResult.OCCUPIED
        raise
    return BookingResult.RESERVED


def available_slots(*, now: datetime) -> QuerySet[Slot]:
    bookings = Booking.objects.filter(slot_id=OuterRef("pk"))
    return (
        Slot.objects.filter(starts_at__gt=now)
        .filter(~Exists(bookings))
        .order_by("starts_at", "pk")[:10]
    )
