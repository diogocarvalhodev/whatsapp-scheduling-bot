"""Fake of the provider's send route, with programmable failures. Messages live in memory.

Besides the send route, `/_sim/...` lets the terminal client and the scenario read what arrived
and program failures. It has no authentication: keep it on a local network.
"""

import hmac
import json
import os
import sys
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Lock
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from simulator.contract import MAX_REQUEST_BYTES, ContractError, check_message

FAULTS = ("429", "500", "delay", "drop")


@dataclass(frozen=True)
class Fault:
    kind: str
    seconds: float = 0.0
    retry_after: int | None = None


class Simulator(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], *, token: str, phone_number_id: str) -> None:
        super().__init__(address, Handler)
        self.token = token
        self.path = f"/{phone_number_id}/messages"
        self.lock = Lock()
        self.stopping = Event()
        self.faults: dict[str, list[Fault]] = {}
        # Every well-formed send, whatever happened to it.
        self.attempts: list[dict[str, Any]] = []
        self.rejected: list[str] = []

    def server_close(self) -> None:
        self.stopping.set()
        super().server_close()

    def take(self, payload: dict[str, Any]) -> tuple[Fault | None, str]:
        """Record one attempt, applying the next programmed failure of its contact."""
        recipient = payload["to"]
        with self.lock:
            queue = self.faults.get(recipient)
            fault = queue.pop(0) if queue else None
            outcome = fault.kind if fault else "accepted"
            accepted = outcome not in ("429", "500")
            provider_id = f"wamid.synthetic.{uuid4().hex}" if accepted else ""
            self.attempts.append(
                {
                    "seq": len(self.attempts) + 1,
                    "to": recipient,
                    "outcome": outcome,
                    "accepted": accepted,
                    "id": provider_id,
                    "payload": payload,
                }
            )
        return fault, provider_id


class Handler(BaseHTTPRequestHandler):
    # Bounds a client that announces more bytes than it sends.
    timeout = 10

    @property
    def simulator(self) -> Simulator:
        return cast(Simulator, self.server)

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        recipient = query.get("to", [""])[0]
        try:
            after = int(query.get("after", ["0"])[0])
        except ValueError:
            self._json(400, {"error": "after must be a number"})
            return
        with self.simulator.lock:
            attempts = [
                item
                for item in self.simulator.attempts
                if item["to"] == recipient and item["seq"] > after
            ]
            rejected = list(self.simulator.rejected)
        if url.path == "/health":
            self._json(200, {"status": "ok"})
        elif url.path == "/_sim/messages":
            self._json(200, {"items": [item for item in attempts if item["accepted"]]})
        elif url.path == "/_sim/attempts":
            self._json(200, {"items": attempts})
        elif url.path == "/_sim/rejected":
            self._json(200, {"items": rejected})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        length = self.headers.get("Content-Length", "")
        if not (length.isascii() and length.isdecimal()) or int(length) > MAX_REQUEST_BYTES:
            self._reject("Content-Length is missing or above the limit")
            return
        raw = self.rfile.read(int(length))
        if self.path == "/_sim/faults":
            self._program(raw)
        else:
            self._send_message(raw)

    def _send_message(self, raw: bytes) -> None:
        authorization = self.headers.get("Authorization", "").encode()
        try:
            if self.path != self.simulator.path:
                raise ContractError("unknown route or phone number id")
            if not hmac.compare_digest(authorization, f"Bearer {self.simulator.token}".encode()):
                raise ContractError("wrong access token")
            if self.headers.get_content_type() != "application/json":
                raise ContractError("Content-Type must be application/json")
            if self.headers.get("Accept-Encoding") != "identity":
                raise ContractError("Accept-Encoding must be identity")
            payload = check_message(raw)
        except ContractError as error:
            self._reject(str(error))
            return

        fault, provider_id = self.simulator.take(payload)
        kind = fault.kind if fault else "accepted"
        print(f"message outcome={kind}", file=sys.stderr, flush=True)
        if fault and kind == "429":
            headers = {}
            if fault.retry_after is not None:
                headers["Retry-After"] = str(fault.retry_after)
            self._json(429, {"error": "rate limited"}, headers)
        elif kind == "500":
            self._json(500, {"error": "unavailable"})
        elif kind == "drop":
            # Accepted, but the answer never leaves.
            self.close_connection = True
        else:
            if fault and self.simulator.stopping.wait(fault.seconds):
                return
            self._json(200, {"messages": [{"id": provider_id}]})

    def _program(self, raw: bytes) -> None:
        try:
            document = json.loads(raw)
            recipient, kind = document["to"], document["kind"]
            times = int(document.get("times", 1))
            seconds = float(document.get("seconds", 0))
            retry_after = document.get("retry_after")
            if not isinstance(recipient, str) or kind not in FAULTS:
                raise ValueError
            if not (1 <= times <= 20 and 0 <= seconds <= 60):
                raise ValueError
            fault = Fault(kind, seconds, None if retry_after is None else int(retry_after))
        except (ValueError, TypeError, KeyError):
            self._json(400, {"error": f"expected to, kind in {FAULTS}, times 1-20, seconds 0-60"})
            return
        with self.simulator.lock:
            self.simulator.faults.setdefault(recipient, []).extend([fault] * times)
        self._json(200, {"status": "programmed"})

    def _reject(self, reason: str) -> None:
        with self.simulator.lock:
            self.simulator.rejected.append(reason)
        print(f"rejected: {reason}", file=sys.stderr, flush=True)
        self._json(400, {"error": reason})

    def _json(self, status: int, document: object, headers: dict[str, str] | None = None) -> None:
        body = json.dumps(document).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:
            # The caller gave up, which is expected after a programmed delay.
            self.close_connection = True


def main() -> None:
    server = Simulator(
        ("0.0.0.0", 8080),
        token=os.environ["WHATSAPP_ACCESS_TOKEN"],
        phone_number_id=os.environ["WHATSAPP_PHONE_NUMBER_ID"],
    )
    print("simulator listening on port 8080", file=sys.stderr, flush=True)
    with server:
        server.serve_forever()


if __name__ == "__main__":
    main()
