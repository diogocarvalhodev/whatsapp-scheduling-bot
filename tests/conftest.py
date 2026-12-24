import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from bot import queue


@pytest.fixture(scope="module")
def meta_server():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.server.requests.append((self.path, self.headers, body))
            self.server.reply(self)

        def respond(self, status=200, body=b'{"messages":[{"id":"wamid.synthetic"}]}', **headers):
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.url = f"http://127.0.0.1:{server.server_port}/v-test"
        server.requests = []
        server.reply = Handler.respond
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=5)


@pytest.fixture(autouse=True)
def publications(monkeypatch):
    """Record what would go to Redis; tests of the real queue ask for `real_queue`."""
    recorded = []

    def record(task_name, ids):
        recorded.extend((task_name, item) for item in ids)

    monkeypatch.setattr("bot.inbox.publish_within_deadline", record)
    monkeypatch.setattr("bot.processing.publish", record)
    monkeypatch.setattr("bot.outbox.publish", record)
    return recorded


@pytest.fixture
def real_queue(monkeypatch, publications):
    monkeypatch.setattr("bot.inbox.publish_within_deadline", queue.publish_within_deadline)
    monkeypatch.setattr("bot.processing.publish", queue.publish)
    monkeypatch.setattr("bot.outbox.publish", queue.publish)
