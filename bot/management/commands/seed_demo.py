from datetime import UTC, timedelta
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from bot.models import SLOT_MINUTES, Resource, Service, Slot

SERVICES = ("Consultoria inicial", "Revisão de projeto", "Suporte técnico")


class Command(BaseCommand):
    help = "Seed fictitious services, one resource and future slots."

    def handle(self, *args: Any, **options: Any) -> None:
        now = timezone.now().astimezone(UTC)
        step = timedelta(minutes=SLOT_MINUTES)
        first = (
            now.replace(minute=now.minute // SLOT_MINUTES * SLOT_MINUTES, second=0, microsecond=0)
            + step
        )
        starts = [first + step * index for index in range(12)]
        for start in starts:
            offset = start.astimezone(settings.DISPLAY_TIME_ZONE).utcoffset()
            if offset is None or offset % step:
                raise CommandError(
                    "DISPLAY_TIME_ZONE offset is incompatible with the 30-minute UTC grid."
                )

        with transaction.atomic():
            with connection.cursor() as cursor:
                # Serialize seeds even before the demo resource exists.
                cursor.execute(
                    "SELECT pg_advisory_xact_lock(hashtext(%s))",
                    ["whatsapp-scheduling-bot:seed_demo"],
                )
            for name in SERVICES:
                Service.objects.get_or_create(name=name)
            resource, _ = Resource.objects.get_or_create(name="Agenda principal")
            for start in starts:
                Slot.objects.get_or_create(resource=resource, starts_at=start)
