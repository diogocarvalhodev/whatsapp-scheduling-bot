"""Check one send request against the documented format and limits.

Written from the provider's documentation, without importing the application: a mistake there
must not be repeated here.
"""

import json
import re
from typing import Any

MAX_REQUEST_BYTES = 64 * 1024
MAX_ROWS = 10
MAX_BUTTONS = 3
_PHONE = re.compile(r"[0-9]{1,32}")


class ContractError(Exception):
    """The reason names fields only, never their content."""


def check_message(raw: bytes) -> dict[str, Any]:
    try:
        document = json.loads(raw)
    except (ValueError, RecursionError):
        raise ContractError("body is not JSON") from None
    kind = document.get("type") if isinstance(document, dict) else None
    if kind not in ("text", "interactive"):
        raise ContractError("type must be 'text' or 'interactive'")
    message = _object(document, "message", {"messaging_product", "to", "type", kind})
    if message.get("messaging_product") != "whatsapp":
        raise ContractError("messaging_product must be 'whatsapp'")
    recipient = message.get("to")
    if not isinstance(recipient, str) or not _PHONE.fullmatch(recipient):
        raise ContractError("to must be a string of digits")
    if kind == "text":
        text = _object(message.get("text"), "text", {"body"})
        _string(text.get("body"), "text.body", 4096)
    else:
        _check_interactive(message.get("interactive"))
    return message


def _check_interactive(value: Any) -> None:
    interactive = _object(value, "interactive", {"type", "body", "action"})
    kind = interactive.get("type")
    if kind not in ("list", "button"):
        raise ContractError("interactive.type must be 'list' or 'button'")
    body = _object(interactive.get("body"), "interactive.body", {"text"})
    _string(body.get("text"), "interactive.body.text", 4096 if kind == "list" else 1024)
    if kind == "list":
        _check_list(interactive.get("action"))
    else:
        _check_buttons(interactive.get("action"))


def _check_list(value: Any) -> None:
    action = _object(value, "action", {"button", "sections"})
    _string(action.get("button"), "action.button", 20)
    sections = _array(action.get("sections"), "action.sections", MAX_ROWS)
    rows: list[Any] = []
    for item in sections:
        section = _object(item, "section", {"title", "rows"})
        if "title" in section or len(sections) > 1:
            _string(section.get("title"), "section.title", 24)
        rows += _array(section.get("rows"), "section.rows", MAX_ROWS)
    if len(rows) > MAX_ROWS:
        raise ContractError(f"a list takes at most {MAX_ROWS} rows")
    ids = []
    for item in rows:
        row = _object(item, "row", {"id", "title", "description"})
        ids.append(_identifier(row.get("id"), "row.id", 200))
        _string(row.get("title"), "row.title", 24)
        if "description" in row:
            _string(row["description"], "row.description", 72)
    _unique(ids, "row.id")


def _check_buttons(value: Any) -> None:
    action = _object(value, "action", {"buttons"})
    ids, titles = [], []
    for item in _array(action.get("buttons"), "action.buttons", MAX_BUTTONS):
        button = _object(item, "button", {"type", "reply"})
        if button.get("type") != "reply":
            raise ContractError("button.type must be 'reply'")
        reply = _object(button.get("reply"), "button.reply", {"id", "title"})
        ids.append(_identifier(reply.get("id"), "button.reply.id", 256))
        titles.append(_string(reply.get("title"), "button.reply.title", 20))
    _unique(ids, "button.reply.id")
    _unique(titles, "button.reply.title")


def _object(value: Any, name: str, allowed: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ContractError(f"{name} must be an object")
    if not value.keys() <= allowed:
        raise ContractError(f"{name} has an unexpected field")
    return value


def _array(value: Any, name: str, limit: int) -> list[Any]:
    if not isinstance(value, list) or not 1 <= len(value) <= limit:
        raise ContractError(f"{name} must have 1 to {limit} items")
    return value


def _string(value: Any, name: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ContractError(f"{name} must have 1 to {limit} characters")
    return value


def _identifier(value: Any, name: str, limit: int) -> str:
    text = _string(value, name, limit)
    if text != text.strip():
        raise ContractError(f"{name} must not start or end with spaces")
    return text


def _unique(values: list[str], name: str) -> None:
    if len(set(values)) != len(values):
        raise ContractError(f"{name} must be unique")
