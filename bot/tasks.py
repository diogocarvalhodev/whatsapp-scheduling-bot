from celery import shared_task


@shared_task(name="bot.ping")
def ping() -> str:
    """Smallest possible task, used to prove that a real worker consumes the queue."""
    return "pong"
