import ast
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from bot import conversation_messages as messages
from simulator.client import SimulatorApi, wait_for
from simulator.contract import ContractError, check_message
from simulator.server import Simulator

PHONE = "5500000000001"
TOKEN = "synthetic-token"
OPENER = build_opener(ProxyHandler({}))


@pytest.fixture
def server():
    with Simulator(("127.0.0.1", 0), token=TOKEN, phone_number_id="000000000000009") as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        server.url = f"http://127.0.0.1:{server.server_port}"
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=5)


def rows(count, **extra):
    return [{"id": f"row:{n}", "title": f"Option {n}", **extra} for n in range(count)]


def listing(count=1, **extra):
    message = messages.menu("Open", rows(count, **extra), "Body")
    return {**message, "to": PHONE}


def buttons(count=1):
    return {**messages.confirmation(rows(count), "Body"), "to": PHONE}


def text(body="Hello"):
    return {**messages.text_message(body), "to": PHONE}


def post(server, payload, **headers):
    sent = {
        "Authorization": f"Bearer {TOKEN}",
        "Content-Type": "application/json",
        "Accept-Encoding": "identity",
        **headers,
    }
    url = f"{server.url}/000000000000009/messages"
    request = Request(url, data=json.dumps(payload).encode(), headers=sent)
    try:
        with OPENER.open(request, timeout=5) as response:
            return response.status, json.load(response), response.headers
    except HTTPError as error:
        return error.code, json.load(error), error.headers


def test_accepts_what_the_bot_builds(server):
    start = datetime(2030, 1, 1, 12, tzinfo=UTC)
    service = messages.service_row("service:token:1", "A service name longer than the title limit")
    titles = messages.slot_titles([start, start], UTC)
    payloads = [
        text(),
        listing(10),
        {**messages.menu(messages.SERVICES, [service], messages.CHOOSE_SERVICE), "to": PHONE},
        {**messages.menu(messages.SLOTS, rows(1) + [{"id": "x", "title": titles[1]}], "Body")},
        buttons(3),
    ]
    for payload in payloads:
        check_message(json.dumps({**payload, "to": PHONE}).encode())


def test_returns_a_new_id_and_keeps_the_message(server):
    first = post(server, text())[1]["messages"][0]["id"]
    second = post(server, text())[1]["messages"][0]["id"]

    assert first != second
    kept = SimulatorApi(server.url).messages(PHONE)
    assert [item["id"] for item in kept] == [first, second]
    assert kept[0]["payload"] == text()


def change(payload, path, value):
    target = payload
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return payload


ROW = ["interactive", "action", "sections", 0, "rows", 0]
BUTTON = ["interactive", "action", "buttons", 0, "reply"]


@pytest.mark.parametrize(
    "payload",
    [
        change(text(), ["messaging_product"], "other"),
        change(text(), ["to"], "+55 00"),
        change(text(), ["text", "body"], ""),
        change(text(), ["text", "body"], "x" * 4097),
        change(text(), ["extra"], 1),
        change(listing(), ["type"], "image"),
        change(listing(), ["interactive", "action", "button"], "x" * 21),
        change(listing(), ["interactive", "body", "text"], "x" * 4097),
        change(listing(), ["interactive", "action", "sections"], []),
        change(listing(), ["interactive", "action", "sections", 0, "rows"], rows(11)),
        change(listing(), [*ROW, "id"], "x" * 201),
        change(listing(), [*ROW, "title"], "x" * 25),
        change(listing(), [*ROW, "description"], "x" * 73),
        change(listing(2), [*ROW, "id"], "row:1"),
        change(buttons(), ["interactive", "body", "text"], "x" * 1025),
        change(buttons(), ["interactive", "action", "buttons"], []),
        change(buttons(), [*BUTTON, "id"], "x" * 257),
        change(buttons(), [*BUTTON, "title"], "x" * 21),
        change(buttons(), [*BUTTON, "id"], " option "),
        change(listing(), [*ROW, "id"], "row "),
    ],
)
def test_refuses_what_breaks_the_contract(payload):
    with pytest.raises(ContractError):
        check_message(json.dumps(payload).encode())


def test_refuses_a_fourth_button():
    payload = buttons(3)
    payload["interactive"]["action"]["buttons"].append(
        {"type": "reply", "reply": {"id": "row:4", "title": "Four"}}
    )

    with pytest.raises(ContractError, match="action.buttons"):
        check_message(json.dumps(payload).encode())


@pytest.mark.parametrize(
    ("headers", "reason"),
    [
        ({"Authorization": "Bearer wrong"}, "wrong access token"),
        ({"Content-Type": "text/plain"}, "Content-Type must be application/json"),
        ({"Accept-Encoding": "gzip"}, "Accept-Encoding must be identity"),
    ],
)
def test_logs_why_a_request_was_refused(server, capsys, headers, reason):
    status, body, _ = post(server, text(), **headers)

    assert (status, body) == (400, {"error": reason})
    assert f"rejected: {reason}" in capsys.readouterr().err
    assert SimulatorApi(server.url).rejected() == [reason]
    assert SimulatorApi(server.url).attempts(PHONE) == []


def test_programmed_failures_apply_once_and_only_to_their_contact(server):
    api = SimulatorApi(server.url)
    api.add_fault(PHONE, "429", retry_after=7)
    api.add_fault(PHONE, "500")
    other = {**text(), "to": "5500000000002"}

    assert post(server, other)[0] == 200
    status, _, headers = post(server, text())
    assert (status, headers["Retry-After"]) == (429, "7")
    assert post(server, text())[0] == 500
    assert api.messages(PHONE) == []
    assert post(server, text())[0] == 200
    assert [item["outcome"] for item in api.attempts(PHONE)] == ["429", "500", "accepted"]


def test_delay_answers_late_with_the_message_already_kept(server):
    api = SimulatorApi(server.url)
    api.add_fault(PHONE, "delay", seconds=2)

    with ThreadPoolExecutor(1) as pool:
        answer = pool.submit(post, server, text())
        assert wait_for(lambda: api.messages(PHONE), timeout=5)
        with pytest.raises(TimeoutError):
            answer.result(timeout=0.5)
        assert answer.result(timeout=5)[0] == 200
    assert [item["outcome"] for item in api.messages(PHONE)] == ["delay"]


def test_drop_keeps_the_message_and_closes_without_answering(server):
    api = SimulatorApi(server.url)
    api.add_fault(PHONE, "drop")

    with pytest.raises(OSError):
        post(server, text())
    assert [item["outcome"] for item in api.messages(PHONE)] == ["drop"]


def test_refuses_an_unknown_failure(server):
    with pytest.raises(HTTPError):
        SimulatorApi(server.url).add_fault(PHONE, "explode")


def test_simulator_imports_neither_the_application_nor_packages():
    imported = set()
    for path in Path(__file__).parents[2].joinpath("simulator").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module.split(".")[0])

    assert imported - {"simulator"} <= sys.stdlib_module_names
