"""What the person's phone would do: send signed webhooks and read the replies."""

import hashlib
import hmac
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

# Local addresses only: a proxy from the environment must not receive these requests.
_OPENER = build_opener(ProxyHandler({}))
REQUEST_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class Option:
    id: str
    title: str
    description: str
    reply_type: str


def options(payload: dict[str, Any]) -> list[Option]:
    if payload["type"] != "interactive":
        return []
    interactive = payload["interactive"]
    if interactive["type"] == "list":
        rows = [row for section in interactive["action"]["sections"] for row in section["rows"]]
        reply_type = "list_reply"
    else:
        rows = [button["reply"] for button in interactive["action"]["buttons"]]
        reply_type = "button_reply"
    return [Option(row["id"], row["title"], row.get("description", ""), reply_type) for row in rows]


def body_text(payload: dict[str, Any]) -> str:
    if payload["type"] == "text":
        return str(payload["text"]["body"])
    return str(payload["interactive"]["body"]["text"])


def request_json(url: str, document: object | None = None) -> Any:
    data = None if document is None else json.dumps(document).encode()
    request = Request(url, data=data, headers={"Content-Type": "application/json"})
    with _OPENER.open(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
        return json.load(response)


@dataclass(frozen=True)
class SimulatorApi:
    url: str

    def messages(self, to: str, after: int = 0) -> list[dict[str, Any]]:
        return self._items("messages", to=to, after=after)

    def attempts(self, to: str) -> list[dict[str, Any]]:
        return self._items("attempts", to=to)

    def rejected(self) -> list[str]:
        return list(request_json(f"{self.url}/_sim/rejected")["items"])

    def add_fault(self, to: str, kind: str, **settings: float) -> None:
        request_json(f"{self.url}/_sim/faults", {"to": to, "kind": kind, **settings})

    def _items(self, route: str, **query: object) -> list[dict[str, Any]]:
        return list(request_json(f"{self.url}/_sim/{route}?{urlencode(query)}")["items"])


@dataclass(frozen=True)
class Webhook:
    url: str
    app_secret: str
    phone_number_id: str

    def text(self, phone: str, text: str) -> bytes:
        return self._body(phone, {"type": "text", "text": {"body": text}})

    def selection(self, phone: str, option: Option) -> bytes:
        reply = {"id": option.id, "title": option.title}
        interactive = {"type": option.reply_type, option.reply_type: reply}
        return self._body(phone, {"type": "interactive", "interactive": interactive})

    def post(self, body: bytes) -> int:
        signature = hmac.new(self.app_secret.encode(), body, hashlib.sha256).hexdigest()
        request = Request(
            self.url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "X-Hub-Signature-256": f"sha256={signature}",
            },
        )
        try:
            with _OPENER.open(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                return int(response.status)
        except HTTPError as error:
            return error.code

    def _body(self, phone: str, content: dict[str, Any]) -> bytes:
        message = {
            "from": phone,
            "id": f"wamid.synthetic.client.{uuid4().hex}",
            "timestamp": str(int(time.time())),
            **content,
        }
        value = {
            "messaging_product": "whatsapp",
            "metadata": {"phone_number_id": self.phone_number_id},
            "messages": [message],
        }
        entry = {"id": "000000000000000", "changes": [{"field": "messages", "value": value}]}
        return json.dumps({"object": "whatsapp_business_account", "entry": [entry]}).encode()


def wait_for[T](probe: Callable[[], T], timeout: float, interval: float = 0.2) -> T | None:
    """Ask until the answer is truthy; None once the deadline passes."""
    deadline = time.monotonic() + timeout
    while True:
        result = probe()
        if result:
            return result
        if time.monotonic() >= deadline:
            return None
        time.sleep(interval)
