import json
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from bot.models import InboundKind

MAX_ID_LENGTH = 255
_PHONE = re.compile(r"[0-9]{1,32}")


class DiscardCode(StrEnum):
    INVALID_JSON = "invalid_json"
    UNKNOWN_FORMAT = "unknown_format"
    OTHER_NUMBER = "other_number"
    DELIVERY_STATUS = "delivery_status"
    MISSING_PHONE = "missing_phone"
    INVALID_PHONE = "invalid_phone"
    INVALID_MESSAGE_ID = "invalid_message_id"
    INVALID_SELECTION_ID = "invalid_selection_id"


@dataclass(frozen=True)
class IncomingMessage:
    # Kept out of repr: Meta's message ids embed the phone number.
    message_id: str = field(repr=False)
    wa_id: str = field(repr=False)
    kind: InboundKind
    selection_id: str = field(default="", repr=False)


@dataclass(frozen=True)
class ParsedWebhook:
    messages: list[IncomingMessage]
    discarded: Counter[DiscardCode]


class _Discard(Exception):
    def __init__(self, code: DiscardCode) -> None:
        super().__init__(code.value)
        self.code = code


def parse_webhook(body: bytes, phone_number_id: str) -> ParsedWebhook:
    """Extract every usable message; whatever is unusable only counts as a discard code."""
    parsed = ParsedWebhook([], Counter())
    try:
        document = json.loads(body)
    except (ValueError, RecursionError):
        parsed.discarded[DiscardCode.INVALID_JSON] += 1
        return parsed

    for item in _messages(document, phone_number_id, parsed.discarded):
        try:
            parsed.messages.append(_message(item))
        except _Discard as discard:
            parsed.discarded[discard.code] += 1
    return parsed


def _messages(
    document: Any, phone_number_id: str, discarded: Counter[DiscardCode]
) -> Iterator[Any]:
    if not isinstance(document, dict) or document.get("object") != "whatsapp_business_account":
        discarded[DiscardCode.UNKNOWN_FORMAT] += 1
        return
    for entry in _list(document, "entry", discarded):
        for change in _list(entry, "changes", discarded):
            value = change.get("value") if isinstance(change, dict) else None
            if not isinstance(value, dict) or change.get("field") != "messages":
                discarded[DiscardCode.UNKNOWN_FORMAT] += 1
                continue
            metadata = value.get("metadata")
            if not isinstance(metadata, dict) or metadata.get("phone_number_id") != phone_number_id:
                discarded[DiscardCode.OTHER_NUMBER] += 1
                continue
            if "statuses" in value:
                discarded[DiscardCode.DELIVERY_STATUS] += 1
                if "messages" not in value:
                    continue
            yield from _list(value, "messages", discarded)


def _list(container: Any, key: str, discarded: Counter[DiscardCode]) -> list[Any]:
    items = container.get(key) if isinstance(container, dict) else None
    if isinstance(items, list):
        return items
    discarded[DiscardCode.UNKNOWN_FORMAT] += 1
    return []


def _message(item: Any) -> IncomingMessage:
    if not isinstance(item, dict) or not isinstance(item.get("type"), str):
        raise _Discard(DiscardCode.UNKNOWN_FORMAT)
    wa_id = item.get("from")
    if wa_id is None:
        raise _Discard(DiscardCode.MISSING_PHONE)
    if not isinstance(wa_id, str) or not _PHONE.fullmatch(wa_id):
        raise _Discard(DiscardCode.INVALID_PHONE)
    message_id = _identifier(item.get("id"), DiscardCode.INVALID_MESSAGE_ID)

    if item["type"] == "text":
        return IncomingMessage(message_id, wa_id, InboundKind.TEXT)
    if item["type"] == "interactive":
        interactive = item.get("interactive")
        if not isinstance(interactive, dict):
            raise _Discard(DiscardCode.UNKNOWN_FORMAT)
        reply_type = interactive.get("type")
        if reply_type in ("list_reply", "button_reply"):
            reply = interactive.get(reply_type)
            selection = reply.get("id") if isinstance(reply, dict) else None
            return IncomingMessage(
                message_id,
                wa_id,
                InboundKind.SELECTION,
                _identifier(selection, DiscardCode.INVALID_SELECTION_ID),
            )
    return IncomingMessage(message_id, wa_id, InboundKind.UNSUPPORTED)


def _identifier(value: Any, code: DiscardCode) -> str:
    # Printable ASCII also excludes what PostgreSQL would refuse: NUL and lone surrogates.
    if (
        isinstance(value, str)
        and 1 <= len(value) <= MAX_ID_LENGTH
        and value.isascii()
        and value.isprintable()
    ):
        return value
    raise _Discard(code)
