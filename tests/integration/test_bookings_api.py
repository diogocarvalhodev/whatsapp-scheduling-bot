from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from bot.models import Booking, Contact, Resource, Service, Slot

KEY = "synthetic-bookings-key"


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong-bookings-key"}])
def test_bookings_rejects_missing_and_invalid_keys_without_accessing_database(
    client, settings, headers
):
    settings.BOOKINGS_API_KEY = KEY
    response = client.get("/bookings", headers=headers)
    assert response.status_code == 403
    assert response.json() == {"error": "forbidden"}


@pytest.mark.parametrize(
    "query", ["page=0", "page=10001", "page=unknown", "page_size=0", "page_size=51"]
)
def test_bookings_rejects_invalid_pagination_without_accessing_database(client, settings, query):
    settings.BOOKINGS_API_KEY = KEY
    response = client.get(f"/bookings?{query}", headers={"X-API-Key": KEY})
    assert response.status_code == 400
    assert response.json() == {"error": "invalid_pagination"}


@pytest.mark.django_db
def test_bookings_orders_masks_and_paginates_in_one_query_per_page(
    client, settings, django_assert_num_queries
):
    settings.BOOKINGS_API_KEY = KEY
    settings.DISPLAY_TIME_ZONE = ZoneInfo("America/Sao_Paulo")
    resource = Resource.objects.create(name="Agenda")
    service = Service.objects.create(name="Consultoria")
    start = datetime(2030, 1, 2, 12, tzinfo=UTC)
    saved = {}
    for index in (11, *range(10, -1, -1)):
        contact = Contact.objects.create(wa_id=f"550000000{index:04d}")
        slot = Slot.objects.create(
            resource=resource, starts_at=start + timedelta(minutes=30 * index)
        )
        saved[index] = Booking.objects.create(slot=slot, service=service, contact=contact)

    headers = {"X-API-Key": KEY}
    with django_assert_num_queries(1):
        response = client.get("/bookings", headers=headers)
    assert response.status_code == 200
    assert "no-store" in response.headers["Cache-Control"]
    data = response.json()
    assert data.keys() == {"items", "page", "page_size", "has_next"}
    assert (data["page"], data["page_size"], data["has_next"]) == (1, 10, True)
    assert [item["id"] for item in data["items"]] == [saved[index].pk for index in range(10)]
    assert data["items"][0] == {
        "id": saved[0].pk,
        "starts_at": "2030-01-02T09:00:00-03:00",
        "resource": resource.name,
        "service": service.name,
        "phone": "***0000",
    }
    assert saved[0].contact.wa_id not in response.content.decode()

    for page, size, expected in ((2, 10, [10, 11]), (1, 1, [0]), (3, 10, [])):
        with django_assert_num_queries(1):
            response = client.get(f"/bookings?page={page}&page_size={size}", headers=headers)
        data = response.json()
        assert [item["id"] for item in data["items"]] == [saved[index].pk for index in expected]
        assert data["has_next"] is (size == 1)
