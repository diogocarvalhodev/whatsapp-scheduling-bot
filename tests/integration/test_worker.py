import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from bot.tasks import ping
from config import celery_app

ROOT = Path(__file__).parents[2]


def test_real_worker_executes_task() -> None:
    # Windows may still hold the log for a moment after the worker exits.
    with TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        run_worker(Path(directory) / "worker.log")


def run_worker(log: Path) -> None:
    queue = f"worker-test-{uuid4().hex}"
    # The default prefork pool does not work on Windows.
    pool = "solo" if sys.platform == "win32" else "prefork"
    command = [sys.executable, "-m", "celery", "--app", "config", "worker"]
    command += ["--pool", pool, "--concurrency", "1", "--queues", queue]
    command += ["--loglevel", "INFO", "--logfile", str(log)]
    command += ["--without-gossip", "--without-mingle", "--without-heartbeat"]
    # A file, not a pipe: startup errors are kept and the worker never blocks on a full buffer.
    console = log.with_name("console.log")
    with console.open("wb") as stream:
        worker = subprocess.Popen(command, cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT)
    try:
        task_id = ping.apply_async(queue=queue).id
        expected = f"Task bot.ping[{task_id}] succeeded"
        deadline = time.monotonic() + 60
        output = ""
        while expected not in output and worker.poll() is None and time.monotonic() < deadline:
            time.sleep(0.2)
            output = log.read_text(encoding="utf-8") if log.exists() else ""

        assert expected in output, (
            f"worker exit code: {worker.poll()}\n"
            f"console:\n{console.read_text(errors='replace')[-3000:]}\n"
            f"log:\n{output[-3000:]}"
        )
        assert "'pong'" in output
    finally:
        worker.terminate()
        try:
            worker.wait(timeout=20)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.wait(timeout=10)
        with celery_app.connection_for_write() as connection:
            client = connection.default_channel.client
            client.delete(queue, f"_kombu.binding.{queue}")
