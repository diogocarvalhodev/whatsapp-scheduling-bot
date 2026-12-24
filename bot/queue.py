"""Publish ids to Redis. A lost publication only waits for the sweep, so nothing here raises."""

import logging
from collections.abc import Sequence
from threading import Thread

from config.celery import app

logger = logging.getLogger(__name__)

PROCESS_CONTACT = "bot.process_contact"
SEND_CONTACT = "bot.send_contact"
# The webhook must answer within two seconds, whatever happens to Redis.
PUBLISH_DEADLINE_SECONDS = 1.0


def publish(task_name: str, ids: Sequence[int]) -> None:
    """Send one task per id, stopping at the first failure."""
    if not ids:
        return
    try:
        # Kombu would try to connect again on its own, even with task_publish_retry disabled.
        with (
            app.connection_for_write(transport_options={"max_retries": 0}) as connection,
            app.amqp.Producer(connection) as producer,
        ):
            for item in ids:
                app.send_task(task_name, args=[item], producer=producer)
    except Exception as error:
        logger.warning(
            "publish_failed code=broker_unavailable task=%s type=%s",
            task_name,
            type(error).__name__,
        )


def publish_within_deadline(task_name: str, ids: Sequence[int]) -> None:
    """Stop waiting after the deadline; socket timeouts do not cover name resolution."""
    if not ids:
        return
    thread = Thread(target=publish, args=(task_name, ids), daemon=True)
    thread.start()
    thread.join(PUBLISH_DEADLINE_SECONDS)
    if thread.is_alive():
        logger.warning("publish_failed code=broker_timeout task=%s", task_name)
