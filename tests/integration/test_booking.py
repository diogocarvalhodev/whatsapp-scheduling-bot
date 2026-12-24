from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest
from django.db import IntegrityError, connection, connections, transaction
from psycopg.errors import ForeignKeyViolation

from bot.booking import BookingResult, available_slots, reserve_slot
from bot.models import Booking, Contact, Resource, Service, Slot

NOW = datetime(2030, 1, 2, 12, tzinfo=UTC)
STEP = timedelta(minutes=30)


@pytest.fixture
def agenda():
    return Resource.objects.create(name="Agenda"), Service.objects.create(name="Consultoria")


@pytest.mark.django_db
def test_booking_and_next_ten_available_slots(agenda):
    resource, service = agenda
    contact = Contact.objects.create(wa_id="5500000000001")
    slots = [
        Slot.objects.create(resource=resource, starts_at=NOW + STEP * index)
        for index in reversed(range(-1, 14))
    ][::-1]
    past, current, first = slots[:3]
    assert reserve_slot(past, service, contact, now=NOW) is BookingResult.PAST
    assert reserve_slot(current, service, contact, now=NOW) is BookingResult.PAST
    assert reserve_slot(first, service, contact, now=NOW) is BookingResult.RESERVED
    assert reserve_slot(first, service, contact, now=NOW) is BookingResult.OCCUPIED
    assert list(available_slots(now=NOW)) == slots[3:13]
    assert Booking.objects.count() == 1


@pytest.mark.django_db
def test_unrelated_integrity_error_propagates(agenda):
    resource, service = agenda
    missing = Service(pk=service.pk + 100)
    contact = Contact.objects.create(wa_id="5500000000002")
    slot = Slot.objects.create(resource=resource, starts_at=NOW + STEP)
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    with pytest.raises(IntegrityError) as caught:
        reserve_slot(slot, missing, contact, now=NOW)
    assert isinstance(caught.value.__cause__, ForeignKeyViolation)
    assert reserve_slot(slot, service, contact, now=NOW) is BookingResult.RESERVED


@pytest.mark.django_db(transaction=True)
def test_concurrent_reservations_use_distinct_connections_and_keep_transactions_usable(agenda):
    resource, service = agenda
    slot = Slot.objects.create(resource=resource, starts_at=NOW + STEP)
    contacts = [Contact.objects.create(wa_id=f"550000000000{index}") for index in range(2)]
    start = Barrier(2, timeout=5)

    def book(contact):
        db = connections["default"]
        try:
            with transaction.atomic():
                with db.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '5s'")
                    cursor.execute("SELECT pg_backend_pid()")
                    (pid,) = cursor.fetchone()
                start.wait()
                result = reserve_slot(slot, service, contact, now=NOW)
                Service.objects.create(name=f"Follow-up {result.value}")
                return pid, result
        finally:
            db.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(book, contact) for contact in contacts]
        outcomes = [future.result(timeout=10) for future in futures]

    assert len({pid for pid, _ in outcomes}) == 2
    assert {result for _, result in outcomes} == {BookingResult.RESERVED, BookingResult.OCCUPIED}
    assert (
        Booking.objects.get(slot=slot).contact
        == contacts[
            next(
                index
                for index, (_, result) in enumerate(outcomes)
                if result is BookingResult.RESERVED
            )
        ]
    )
    assert Service.objects.filter(name__startswith="Follow-up ").count() == 2
