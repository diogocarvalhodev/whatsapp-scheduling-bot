from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from bot.models import Resource, Service, Slot

pytestmark = pytest.mark.django_db


def test_seed_demo_is_idempotent_and_creates_future_slots_on_display_grid(settings, monkeypatch):
    zone = ZoneInfo("America/Sao_Paulo")
    settings.DISPLAY_TIME_ZONE = zone
    now = datetime(2030, 1, 2, 12, 5, tzinfo=UTC)
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)

    call_command("seed_demo")
    slots = list(Slot.objects.order_by("starts_at"))
    assert len(slots) == 12
    assert slots[0].starts_at.astimezone(zone).isoformat() == "2030-01-02T09:30:00-03:00"
    assert all(
        slot.starts_at > now and slot.starts_at.astimezone(zone).minute in (0, 30) for slot in slots
    )
    assert set(Service.objects.values_list("name", flat=True)) == {
        "Consultoria inicial",
        "Revisão de projeto",
        "Suporte técnico",
    }
    assert Resource.objects.get().name == "Agenda principal"

    call_command("seed_demo")
    assert list(Slot.objects.order_by("starts_at")) == slots
    assert Service.objects.count() == 3
    assert Resource.objects.count() == 1


@pytest.mark.parametrize(
    "now",
    [datetime(2030, 1, 2, 12, tzinfo=UTC), datetime(1985, 12, 31, 17, tzinfo=UTC)],
)
def test_seed_demo_rejects_incompatible_grid_before_writing(settings, monkeypatch, now):
    # In the historical case, only the later candidates have the incompatible offset.
    settings.DISPLAY_TIME_ZONE = ZoneInfo("Asia/Kathmandu")
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    with pytest.raises(CommandError, match="30-minute UTC grid"):
        call_command("seed_demo")
    assert not Resource.objects.exists()
    assert not Service.objects.exists()
    assert not Slot.objects.exists()
