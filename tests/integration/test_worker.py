import json
import os
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from django.db import connection
from django.test import Client
from django.utils import timezone
from redis import Redis

from bot.models import InboundMessage, OutboundMessage, Service
from bot.tasks import ping, sweep
from config import celery_app
from tests.meta_payload import APP_SECRET, PHONE_NUMBER_ID, encode, sign, text

ROOT = Path(__file__).parents[2]
# The default queue is used as in production; only the key prefix isolates it from other runs.
START_WORKER = """
import json, sys
from config import celery_app
celery_app.conf.broker_transport_options = json.loads(sys.argv[1])
celery_app.worker_main(sys.argv[2:])
"""


class Worker:
    def __init__(self, process, log, console):
        self.process, self.log, self.console = process, log, console

    def output(self):
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""

    def wait_for(self, condition):
        deadline = time.monotonic() + 60
        while not (done := condition()) and self.process.poll() is None:
            if time.monotonic() > deadline:
                break
            time.sleep(0.1)
        assert done, (
            f"worker exit code: {self.process.poll()}\n"
            f"console:\n{self.console.read_text(errors='replace')[-3000:]}\n"
            f"log:\n{self.output()[-3000:]}"
        )


@pytest.fixture(scope="module")
def isolated_broker():
    original = celery_app.conf.broker_transport_options
    prefix = f"worker-test-{uuid4().hex}:"
    options = {**original, "global_keyprefix": prefix}
    celery_app.conf.broker_transport_options = options
    yield options
    # Kombu also keeps bookkeeping keys under the prefix.
    with Redis.from_url(celery_app.conf.broker_url) as client:
        for key in client.scan_iter(match=f"{prefix}*"):
            client.delete(key)
    celery_app.conf.broker_transport_options = original


@pytest.fixture(scope="module")
def worker(isolated_broker, django_db_setup):
    # Windows may still hold the log for a moment after the worker exits.
    with TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        yield from run_worker(Path(directory) / "worker.log", isolated_broker)


def run_worker(log, broker_options):
    # The default prefork pool does not work on Windows.
    pool = "solo" if sys.platform == "win32" else "prefork"
    command = [sys.executable, "-c", START_WORKER, json.dumps(broker_options), "worker"]
    command += ["--pool", pool, "--concurrency", "1"]
    command += ["--loglevel", "INFO", "--logfile", str(log)]
    command += ["--without-gossip", "--without-mingle", "--without-heartbeat"]
    database = urlsplit(os.environ["DATABASE_URL"])
    test_database = database._replace(path=f"/{connection.settings_dict['NAME']}").geturl()
    # A file, not a pipe: startup errors are kept and the worker never blocks on a full buffer.
    console = log.with_name("console.log")
    with console.open("wb") as stream:
        process = subprocess.Popen(
            command,
            cwd=ROOT,
            env=os.environ | {"DATABASE_URL": test_database},
            stdout=stream,
            stderr=subprocess.STDOUT,
        )
    try:
        yield Worker(process, log, console)
    finally:
        process.terminate()
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


def send(task):
    with celery_app.connection_for_write() as broker:
        return task.apply_async(connection=broker).id


def post(body, settings):
    settings.WHATSAPP_APP_SECRET = APP_SECRET
    settings.WHATSAPP_PHONE_NUMBER_ID = PHONE_NUMBER_ID
    return Client().post(
        "/webhook",
        data=body,
        content_type="application/json",
        headers={"X-Hub-Signature-256": sign(body)},
    )


def test_real_worker_executes_task(worker):
    task_id = send(ping)

    worker.wait_for(lambda: f"Task bot.ping[{task_id}] succeeded" in worker.output())
    assert "'pong'" in worker.output()


@pytest.mark.django_db(transaction=True)
def test_signed_post_becomes_a_pending_reply(worker, real_queue, settings):
    Service.objects.create(name="Consultoria")

    assert post(encode(text("wamid.1"), text("wamid.2")), settings).status_code == 200

    worker.wait_for(lambda: OutboundMessage.objects.count() == 2)
    messages = InboundMessage.objects.order_by("received_at")
    assert [message.status for message in messages] == ["processed", "processed"]
    assert list(
        OutboundMessage.objects.order_by("id").values_list("logical_key", "status", "attempts")
    ) == [(f"reply:{message.pk}", "pending", 0) for message in messages]


@pytest.mark.django_db(transaction=True)
def test_sweep_recovers_a_message_that_never_reached_redis(worker, publications, settings):
    assert post(encode(text("wamid.1")), settings).status_code == 200
    message = InboundMessage.objects.get()
    # The recorder kept the publication, so Redis never saw it.
    assert publications == [("bot.process_contact", message.contact_id)]
    InboundMessage.objects.update(received_at=timezone.now() - timedelta(seconds=31))

    send(sweep)

    worker.wait_for(OutboundMessage.objects.exists)
    assert OutboundMessage.objects.get().logical_key == f"reply:{message.pk}"
    message.refresh_from_db()
    assert message.status == "processed"
