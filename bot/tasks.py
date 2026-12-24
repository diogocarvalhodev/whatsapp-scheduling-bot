from celery import shared_task

from bot import processing
from bot.queue import PROCESS_CONTACT


@shared_task(name="bot.ping")
def ping() -> str:
    """Smallest possible task, used to prove that a real worker consumes the queue."""
    return "pong"


@shared_task(name=PROCESS_CONTACT)
def process_contact(contact_id: int) -> None:
    processing.process_contact(contact_id)


@shared_task(name="bot.sweep")
def sweep() -> None:
    processing.sweep_inbound()
