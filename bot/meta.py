"""Send one request and classify the result without exposing request or response data."""

import asyncio
import json
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from time import monotonic
from typing import cast
from urllib.parse import quote

import httpx
from django.conf import settings

from bot.models import OutboundError, OutboundStatus

SEND_TIMEOUT_SECONDS = 10.0
CONNECT_TIMEOUT_SECONDS = 5.0
MAX_RESPONSE_BYTES = 16 * 1024
MAX_RETRY_AFTER = timedelta(minutes=5)


@dataclass(frozen=True)
class SendResult:
    status: OutboundStatus
    error: OutboundError | str = ""
    provider_id: str = field(default="", repr=False)
    retry_after: datetime | timedelta | None = None


def send(recipient: str, payload: dict[str, object], *, lease_deadline: float) -> SendResult:
    # Closing the loop must not wait for a resolver thread stuck in getaddrinfo.
    # Cancellation prevents its answer from being used to open a connection later.
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(_send(recipient, payload, lease_deadline))
    finally:
        loop.close()


async def _send(recipient: str, payload: dict[str, object], lease_deadline: float) -> SendResult:
    loop = asyncio.get_running_loop()
    # A stalled claim may have used up part or all of the lease before the HTTP step starts.
    remaining = min(SEND_TIMEOUT_SECONDS, lease_deadline - monotonic())
    if remaining <= 0:
        return SendResult(OutboundStatus.UNCERTAIN, OutboundError.SEND_TIMEOUT)

    now = loop.time()
    deadline = now + remaining
    connect_deadline = min(deadline, now + CONNECT_TIMEOUT_SECONDS)
    limit = asyncio.timeout_at(connect_deadline)
    started = False

    async def trace(event: str, _: dict[str, object]) -> None:
        # This HTTP/1.1 event runs after DNS, TCP and TLS and before any headers are written.
        nonlocal started
        if event == "http11.send_request_headers.started":
            if loop.time() >= connect_deadline:
                raise TimeoutError
            started = True
            limit.reschedule(deadline)

    try:
        async with limit:
            result = await _request(recipient, payload, trace)
        if loop.time() >= deadline:
            raise TimeoutError
        return result
    except TimeoutError:
        if not started:
            return SendResult(OutboundStatus.PENDING, OutboundError.CONNECTION_NOT_OPENED)
        return SendResult(OutboundStatus.UNCERTAIN, OutboundError.SEND_TIMEOUT)
    except httpx.ConnectError:
        # Direct transport failed during DNS, TCP or TLS, before sending the POST.
        return SendResult(OutboundStatus.PENDING, OutboundError.CONNECTION_NOT_OPENED)
    except httpx.HTTPError:
        return SendResult(OutboundStatus.UNCERTAIN, OutboundError.CONNECTION_LOST)


async def _request(
    recipient: str,
    payload: dict[str, object],
    trace: Callable[[str, dict[str, object]], Awaitable[None]],
) -> SendResult:
    phone_id = quote(settings.WHATSAPP_PHONE_NUMBER_ID, safe="")
    url = f"{settings.META_API_BASE_URL.rstrip('/')}/{phone_id}/messages"
    headers = {
        "Authorization": f"Bearer {settings.WHATSAPP_ACCESS_TOKEN}",
        "Accept-Encoding": "identity",
    }
    async with (
        httpx.AsyncClient(timeout=None, trust_env=False, follow_redirects=False) as client,
        client.stream(
            "POST",
            url,
            headers=headers,
            json={**payload, "to": recipient},
            extensions={"trace": trace},
        ) as response,
    ):
        status = response.status_code
        if status == 429:
            return SendResult(
                OutboundStatus.PENDING,
                OutboundError.RATE_LIMITED,
                retry_after=_retry_after(response.headers.get("Retry-After", "")),
            )
        if 400 <= status < 500:
            return SendResult(OutboundStatus.FAILED, OutboundError.PROVIDER_REJECTED)
        if 500 <= status < 600:
            return SendResult(OutboundStatus.UNCERTAIN, OutboundError.PROVIDER_UNAVAILABLE)
        if 200 <= status < 300:
            stream = cast(AsyncGenerator[bytes, None], response.aiter_raw(MAX_RESPONSE_BYTES + 1))
            async with aclosing(stream):
                body = await anext(stream, b"")
            provider_id = _message_id(body)
            if provider_id:
                return SendResult(OutboundStatus.SENT, provider_id=provider_id)
        return SendResult(OutboundStatus.UNCERTAIN, OutboundError.INVALID_PROVIDER_RESPONSE)


def _message_id(body: bytes) -> str:
    if len(body) > MAX_RESPONSE_BYTES:
        return ""
    try:
        document = json.loads(body)
        provider_id = document["messages"][0]["id"]
        if isinstance(provider_id, str) and provider_id.strip() and len(provider_id) <= 255:
            # PostgreSQL text rejects NUL and strings that cannot be encoded in UTF-8.
            if b"\0" not in provider_id.encode("utf-8"):
                return provider_id
    except (ValueError, TypeError, KeyError, IndexError, RecursionError):
        pass
    return ""


def _retry_after(value: str) -> datetime | timedelta | None:
    value = value.strip()
    if value.isascii() and value.isdecimal():
        digits = value.lstrip("0")
        return MAX_RETRY_AFTER if len(digits) > 3 else timedelta(seconds=int(digits or "0"))
    try:
        date = parsedate_to_datetime(value)
        return date if date.tzinfo else date.replace(tzinfo=UTC)
    except (ValueError, OverflowError):
        return None
