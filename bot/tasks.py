import logging

from celery import shared_task

from bot import outbox, processing
from bot.queue import PROCESS_CONTACT, SEND_CONTACT

logger = logging.getLogger(__name__)


@shared_task(name="bot.ping")
def ping() -> str:
    """Smallest possible task, used to prove that a real worker consumes the queue."""
    return "pong"


@shared_task(name=PROCESS_CONTACT)
def process_contact(contact_id: int) -> None:
    processing.process_contact(contact_id)


@shared_task(name="bot.sweep")
def sweep() -> None:
    for direction, run in (
        ("inbound", processing.sweep_inbound),
        ("outbound", outbox.sweep_outbound),
    ):
        try:
            run()
        except Exception as error:
            logger.error(
                "sweep_failed code=sweep_interrupted direction=%s type=%s",
                direction,
                type(error).__name__,
            )


@shared_task(name=SEND_CONTACT)
def send_contact(contact_id: int) -> None:
    outbox.send_contact(contact_id)
