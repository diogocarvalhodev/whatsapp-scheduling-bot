import time

import pytest
from kombu.exceptions import OperationalError

from bot.tasks import ping
from config import celery_app


def test_json_only_and_no_results() -> None:
    assert celery_app.conf.task_serializer == "json"
    assert celery_app.conf.accept_content == ["json"]
    assert celery_app.conf.task_ignore_result is True
    assert celery_app.conf.result_backend is None


def test_publishing_without_broker_fails_fast() -> None:
    started = time.monotonic()

    with celery_app.connection_for_write("redis://127.0.0.1:1/0") as connection:
        with pytest.raises(OperationalError):
            ping.apply_async(connection=connection)

    assert time.monotonic() - started < 10
