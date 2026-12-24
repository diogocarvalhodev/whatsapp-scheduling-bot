import json
import os
import subprocess
import sys
import time
from collections import deque
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from threading import Event, Thread
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from django.db import connection
from django.test import Client
from django.utils import timezone
from redis import Redis

from bot import outbox
from bot.conversation_messages import text_message
from bot.models import Contact, InboundMessage, OutboundMessage, Service
from bot.tasks import ping, send_contact, sweep
from config import celery_app
from tests.meta_payload import APP_SECRET, PHONE, PHONE_NUMBER_ID, encode, sign, text

ROOT = Path(__file__).parents[2]
# The default queue is used as in production; only the key prefix isolates it from other runs.
START_WORKER = """
import json, sys
from config import celery_app
celery_app.conf.broker_transport_options = json.loads(sys.argv[1])
celery_app.worker_main(sys.argv[2:])
"""


class Worker:
    def __init__(self, process, lines):
        self.process, self.lines = process, lines

    def output(self):
        return "".join(self.lines.copy())

    def wait_for(self, condition):
        deadline = time.monotonic() + 60
        while not (done := condition()) and self.process.poll() is None:
            if time.monotonic() > deadline:
                break
            time.sleep(0.1)
        assert done, f"worker exit code: {self.process.poll()}\n{self.output()[-5000:]}"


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
def worker(isolated_broker, django_db_setup, meta_server):
    with run_worker(isolated_broker, meta_server.url) as running:
        yield running


@contextmanager
def run_worker(broker_options, meta_url, *, pool=None, queue=None):
    # The default prefork pool does not work on Windows.
    pool = pool or ("solo" if sys.platform == "win32" else "prefork")
    executable = sys.executable
    env = os.environ | {"META_API_BASE_URL": meta_url}
    if sys.platform == "win32":
        # Run the interpreter directly so kill() terminates the worker, including in a venv.
        executable = sys._base_executable
        env["__PYVENV_LAUNCHER__"] = sys.executable
    command = [executable, "-c", START_WORKER, json.dumps(broker_options), "worker"]
    command += ["--pool", pool, "--concurrency", "1"]
    if queue is not None:
        command += ["--queues", queue]
    command += ["--loglevel", "INFO", "--without-gossip", "--without-mingle", "--without-heartbeat"]
    database = urlsplit(os.environ["DATABASE_URL"])
    env["DATABASE_URL"] = database._replace(path=f"/{connection.settings_dict['NAME']}").geturl()
    with subprocess.Popen(
        command,
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    ) as process:
        assert process.stdout is not None
        lines = deque(maxlen=300)
        reader = Thread(target=lines.extend, args=(process.stdout,), daemon=True)
        reader.start()
        try:
            yield Worker(process, lines)
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)
            reader.join(timeout=5)


def send(task, *args, **options):
    with celery_app.connection_for_write() as broker:
        return task.apply_async(args=args, connection=broker, **options).id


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
def test_signed_post_becomes_sent_replies(worker, real_queue, settings, meta_server):
    Service.objects.create(name="Consultoria")

    assert post(encode(text("wamid.1"), text("wamid.2")), settings).status_code == 200

    worker.wait_for(lambda: OutboundMessage.objects.filter(status="sent").count() == 2)
    messages = InboundMessage.objects.order_by("received_at")
    assert [message.status for message in messages] == ["processed", "processed"]
    assert list(
        OutboundMessage.objects.order_by("id").values_list("logical_key", "status", "attempts")
    ) == [(f"reply:{message.pk}", "sent", 1) for message in messages]
    assert [request[2]["type"] for request in meta_server.requests] == ["interactive"] * 2


@pytest.mark.django_db(transaction=True)
def test_sweep_recovers_a_message_that_never_reached_redis(worker, publications, settings):
    assert post(encode(text("wamid.1")), settings).status_code == 200
    message = InboundMessage.objects.get()
    # The recorder kept the publication, so Redis never saw it.
    assert publications == [("bot.process_contact", message.contact_id)]
    InboundMessage.objects.update(received_at=timezone.now() - timedelta(seconds=31))

    send(sweep)

    worker.wait_for(lambda: OutboundMessage.objects.filter(status="sent").exists())
    assert OutboundMessage.objects.get().logical_key == f"reply:{message.pk}"
    message.refresh_from_db()
    assert message.status == "processed"


@pytest.mark.django_db(transaction=True)
def test_worker_killed_after_post_never_repeats_it(
    worker, isolated_broker, meta_server, monkeypatch, publications
):
    # The dedicated solo worker can be killed while the regular worker tries a duplicate task.
    queue = f"crash-test-{uuid4().hex}"
    contact = Contact.objects.create(wa_id=PHONE)
    first, second = [
        OutboundMessage.objects.create(
            contact=contact,
            logical_key=key,
            payload=text_message(key),
            next_attempt_at=outbox._database_now() - timedelta(seconds=1),
        )
        for key in ("first", "second")
    ]
    entered, release, finished = Event(), Event(), Event()
    original = meta_server.reply
    request_count = len(meta_server.requests)

    def hold_response(handler):
        entered.set()
        try:
            assert release.wait(20)
        finally:
            finished.set()

    monkeypatch.setattr(meta_server, "reply", hold_response)
    try:
        with run_worker(isolated_broker, meta_server.url, pool="solo", queue=queue) as dying:
            send(send_contact, contact.pk, queue=queue)
            assert entered.wait(15), dying.output()
            duplicate = send(send_contact, contact.pk)
            worker.wait_for(
                lambda: f"Task bot.send_contact[{duplicate}] succeeded" in worker.output()
            )
            first.refresh_from_db()
            assert (first.status, first.attempts, len(meta_server.requests)) == (
                "sending",
                1,
                request_count + 1,
            )
            dying.process.kill()
            dying.process.wait(timeout=10)
    finally:
        release.set()
        if entered.is_set():
            assert finished.wait(5)
    monkeypatch.setattr(meta_server, "reply", original)

    sweep()
    assert publications == []
    OutboundMessage.objects.filter(pk=first.pk).update(lease_until=outbox._database_now())
    send(sweep)
    send(sweep)
    worker.wait_for(lambda: OutboundMessage.objects.filter(pk=second.pk, status="sent").exists())
    first.refresh_from_db()
    second.refresh_from_db()
    assert (first.status, first.error, first.attempts) == ("uncertain", "lease_expired", 1)
    assert first.claim_token is first.lease_until is None
    assert second.status == "sent"
    assert [entry[2]["text"]["body"] for entry in meta_server.requests[request_count:]] == [
        "first",
        "second",
    ]
