import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.meta_payload import APP_SECRET, sign

ROOT = Path(__file__).parents[2]
MAX_BODY = 3 * 1024 * 1024

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="gunicorn does not run on Windows (it needs fcntl)"
)


@pytest.fixture
def server(tmp_path):
    log = tmp_path / "gunicorn.log"
    env = os.environ | {"WHATSAPP_APP_SECRET": APP_SECRET, "WHATSAPP_VERIFY_TOKEN": "marked-token"}
    command = [sys.executable, "-m", "gunicorn", "config.wsgi:application"]
    with log.open("wb") as stream:
        process = subprocess.Popen(
            [*command, "--bind", "127.0.0.1:0"],
            cwd=ROOT,
            env=env,
            stdout=stream,
            stderr=subprocess.STDOUT,
        )
    try:
        deadline = time.monotonic() + 20
        listening = None
        while not listening and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
            listening = re.search(r"Listening at: http://127\.0\.0\.1:(\d+)", log.read_text())
        assert listening, log.read_text()
        yield int(listening[1]), log
    finally:
        process.terminate()
        process.wait(timeout=20)


def send(port, request):
    with socket.create_connection(("127.0.0.1", port), timeout=20) as connection:
        connection.sendall(request)
        return int(connection.makefile("rb").readline().split()[1])


def chunked(body, *chunks):
    head = (
        "POST /webhook HTTP/1.1\r\nHost: localhost\r\nTransfer-Encoding: chunked\r\n"
        f"X-Hub-Signature-256: {sign(body)}\r\n\r\n"
    )
    return head.encode() + b"".join(b"%x\r\n%s" % (len(chunk), chunk) for chunk in chunks)


def test_served_application_handles_chunked_bodies_and_hides_the_token(server):
    port, log = server
    end = b"\r\n0\r\n\r\n"
    # Signed but unusable content, so that no database is needed.
    body = b"{}".ljust(MAX_BODY)

    assert send(port, chunked(body, body) + end) == 200
    assert send(port, chunked(b"{}", b"{", b"") + end) == 400
    assert send(port, chunked(b"other", b"{}") + end) == 403
    # Answered without waiting for the end of the body. Gunicorn reads at least 1 KiB at a time.
    assert send(port, chunked(body, body + b" " * 4096)) == 413

    query = "hub.mode=subscribe&hub.challenge=1&hub.verify_token="
    for token, status in (("marked-token", 200), ("marked-wrong", 403)):
        request = f"GET /webhook?{query}{token} HTTP/1.1\r\nHost: localhost\r\n\r\n"
        assert send(port, request.encode()) == status
    output = log.read_text()
    assert "webhook_discarded code=unknown_format" in output
    assert "marked" not in output
