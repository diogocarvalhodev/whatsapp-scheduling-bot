import pytest

from bot import queue


@pytest.fixture(autouse=True)
def publications(monkeypatch):
    """Record what would go to Redis; tests of the real queue ask for `real_queue`."""
    recorded = []

    def record(task_name, ids):
        recorded.extend((task_name, item) for item in ids)

    monkeypatch.setattr("bot.inbox.publish_within_deadline", record)
    monkeypatch.setattr("bot.processing.publish", record)
    return recorded


@pytest.fixture
def real_queue(monkeypatch, publications):
    monkeypatch.setattr("bot.inbox.publish_within_deadline", queue.publish_within_deadline)
    monkeypatch.setattr("bot.processing.publish", queue.publish)
