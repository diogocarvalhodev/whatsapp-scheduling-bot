"""Run the whole Compose stack under its own project name and prove the delivery guarantees."""

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

from simulator.client import (
    Option,
    SimulatorApi,
    Webhook,
    body_text,
    options,
    request_json,
    wait_for,
)

APP_SECRET = "local-demo-app-secret"
PHONE_NUMBER_ID = "000000000000001"
BOOKINGS_KEY = "local-demo-bookings-key"
# The same fictitious values Compose defaults to, so an outer .env cannot change the run.
ENVIRONMENT = {
    "DJANGO_SECRET_KEY": "local-demo-secret-key",
    "BOOKINGS_API_KEY": BOOKINGS_KEY,
    "WHATSAPP_APP_SECRET": APP_SECRET,
    "WHATSAPP_VERIFY_TOKEN": "local-demo-verify-token",
    "WHATSAPP_PHONE_NUMBER_ID": PHONE_NUMBER_ID,
    "WHATSAPP_ACCESS_TOKEN": "local-demo-access-token",
    "DISPLAY_TIME_ZONE": "America/Sao_Paulo",
    "WEB_PORT": "",
}
PROJECT = f"bot-scenario-{uuid4().hex[:8]}"
REPLY_TIMEOUT = 20.0
# A 429 waits 10 s; a message left without Redis waits 30 s. Both then wait for a sweep.
RETRY_TIMEOUT = 45.0
RECOVERY_TIMEOUT = 90.0


def compose(*args: str, check: bool = True, timeout: float = 600, stdin: str = "") -> str:
    result = subprocess.run(
        ["docker", "compose", "--project-name", PROJECT, *args],
        env={**os.environ, **ENVIRONMENT},
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if check and result.returncode:
        print("\n".join((result.stdout + result.stderr).splitlines()[-50:]), file=sys.stderr)
        result.check_returncode()
    return result.stdout.strip()


def published_url(service: str, port: int) -> str:
    return f"http://127.0.0.1:{compose('port', service, str(port)).rsplit(':', 1)[1]}"


class Failure(Exception):
    pass


def expect(condition: object, description: str) -> None:
    if not condition:
        raise Failure(description)


class Phone:
    """One fictitious contact and the replies it has read."""

    def __init__(self, number: int, webhook: Webhook, simulator: SimulatorApi) -> None:
        self.number = f"55000000000{number:02d}"
        self.webhook = webhook
        self.simulator = simulator
        self.seen = 0

    def deliver(self, body: bytes) -> None:
        status = self.webhook.post(body)
        expect(status == 200, f"webhook answered {status}")

    def say(self, text: str = "oi") -> None:
        self.deliver(self.webhook.text(self.number, text))

    def choose(self, option: Option) -> None:
        self.deliver(self.webhook.selection(self.number, option))

    def reply(self, timeout: float = REPLY_TIMEOUT) -> dict[str, Any]:
        items = wait_for(lambda: self.simulator.messages(self.number, after=self.seen), timeout)
        if not items:
            raise Failure(f"no reply within {timeout:.0f} s")
        self.seen = items[0]["seq"]
        return dict(items[0]["payload"])

    def received(self) -> int:
        return len(self.simulator.messages(self.number))

    def reach_confirmation(self) -> tuple[Option, list[Option]]:
        """Take the latest slot on offer, which will not start during the run."""
        self.say()
        self.choose(options(self.reply())[0])
        slot = options(self.reply())[-1]
        self.choose(slot)
        return slot, options(self.reply())


def bookings(web: str) -> list[dict[str, Any]]:
    request = Request(f"{web}/bookings", headers={"X-API-Key": BOOKINGS_KEY})
    with build_opener(ProxyHandler({})).open(request, timeout=10) as response:
        return list(json.load(response)["items"])


def status_without_key(web: str) -> int:
    try:
        request_json(f"{web}/bookings")
    except HTTPError as error:
        return error.code
    return 200


def rows(query: str) -> list[str]:
    arguments = ("psql", "-U", "demo", "-d", "scheduling", "-Atc", query)
    return compose("exec", "-T", "db", *arguments).split()


def outbound_statuses(phone: str) -> list[str]:
    return rows(
        "SELECT o.status FROM bot_outboundmessage o JOIN bot_contact c ON c.id = o.contact_id "
        f"WHERE c.wa_id = '{phone}' ORDER BY o.id"
    )


def message_id(body: bytes) -> str:
    return str(json.loads(body)["entry"][0]["changes"][0]["value"]["messages"][0]["id"])


def effects(wanted: str) -> list[str]:
    """One "status|replies" line per stored inbound message with this id."""
    return rows(
        "SELECT i.status, count(o.id) FROM bot_inboundmessage i "
        "LEFT JOIN bot_outboundmessage o ON o.logical_key = 'reply:' || i.id::text "
        f"WHERE i.message_id = '{wanted}' GROUP BY i.id"
    )


def terminal_client(web: str) -> None:
    before = len(bookings(web))
    # A greeting, the first service, the fifth slot, the confirm button and the exit command.
    output = compose(
        "exec",
        "-T",
        "simulator",
        "python",
        "-m",
        "simulator.chat",
        "--phone",
        "5500000000099",
        stdin="oi\n1\n5\n1\n/sair\n",
    )
    expect("Reserva confirmada" in output, "the terminal client did not reach a booking")
    expect(len(bookings(web)) == before + 1, "the terminal booking is missing")


def seeded_once() -> None:
    compose("exec", "-T", "web", "python", "manage.py", "seed_demo")
    counts = rows("SELECT (SELECT count(*) FROM bot_service), (SELECT count(*) FROM bot_resource)")
    expect(counts == ["3|1"], f"seeding again duplicated the examples: {counts}")


def full_booking(web: str, phone: Phone) -> None:
    _, buttons = phone.reach_confirmation()
    phone.choose(buttons[0])
    expect("Reserva confirmada" in body_text(phone.reply()), "booking was not confirmed")
    items = bookings(web)
    expect(len(items) == 1, f"expected one booking, found {len(items)}")
    expect(items[0]["phone"] == f"***{phone.number[-4:]}", "phone is not masked in /bookings")
    expect(status_without_key(web) == 403, "/bookings answered without the key")


def repeated_delivery(phone: Phone) -> None:
    body = phone.webhook.text(phone.number, "oi")
    phone.deliver(body)
    phone.deliver(body)
    phone.reply()
    control = phone.webhook.text(phone.number, "outra")
    phone.deliver(control)
    phone.reply()
    processed = wait_for(
        lambda: effects(message_id(control)) == ["processed|1"], REPLY_TIMEOUT, interval=1
    )
    expect(processed, "the control message was not processed")
    found = effects(message_id(body))
    expect(found == ["processed|1"], f"effects of the repeated message: {found}")
    replies = outbound_statuses(phone.number)
    expect(len(replies) == 2, f"expected two replies for two messages, found {len(replies)}")


def same_slot(web: str, first: Phone, second: Phone) -> None:
    before = len(bookings(web))
    slot, first_buttons = first.reach_confirmation()
    other_slot, second_buttons = second.reach_confirmation()
    expect(slot.title == other_slot.title, "the contacts were not offered the same slot")
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(Phone.choose, (first, second), (first_buttons[0], second_buttons[0])))
    replies = [first.reply(), second.reply()]
    confirmed = [r for r in replies if "Reserva confirmada" in body_text(r)]
    refused = [r for r in replies if "acabou de ser reservado" in body_text(r)]
    expect(len(confirmed) == 1 and len(refused) == 1, "expected one winner and one refusal")
    new_titles = [option.title for option in options(refused[0])]
    expect(new_titles and slot.title not in new_titles, "no new list without the taken slot")
    expect(len(bookings(web)) == before + 1, "the slot was not booked exactly once")


def rate_limited(phone: Phone) -> None:
    phone.simulator.add_fault(phone.number, "429")
    phone.say()
    phone.reply(RETRY_TIMEOUT)
    attempts = phone.simulator.attempts(phone.number)
    outcomes = [item["outcome"] for item in attempts]
    expect(outcomes == ["429", "accepted"], f"attempts after 429: {outcomes}")
    expect(attempts[0]["payload"] == attempts[1]["payload"], "a different reply was sent again")


def dropped_after_accepting(phone: Phone) -> None:
    phone.simulator.add_fault(phone.number, "drop")
    phone.say()
    phone.reply()
    # A pending retry would hold this reply back and show up as a third attempt.
    phone.say("outra")
    phone.reply(RETRY_TIMEOUT)
    outcomes = [item["outcome"] for item in phone.simulator.attempts(phone.number)]
    expect(outcomes == ["drop", "accepted"], f"attempts after the drop: {outcomes}")
    statuses = wait_for(
        lambda: (found := outbound_statuses(phone.number)) == ["uncertain", "sent"] and found,
        REPLY_TIMEOUT,
        interval=1,
    )
    expect(statuses, "the dropped reply is not marked uncertain")


def publication_failed() -> bool:
    log = compose("logs", "--no-color", "web")
    return "publish_failed code=broker_unavailable task=bot.process_contact" in log


def without_redis(phone: Phone) -> None:
    body = phone.webhook.text(phone.number, "oi")
    wanted = message_id(body)
    compose("stop", "redis")
    try:
        phone.deliver(body)
        # Once the publication has failed for good, only the sweep can deliver this message.
        stranded = wait_for(
            lambda: effects(wanted) == ["pending|0"] and publication_failed(),
            REPLY_TIMEOUT,
            interval=1,
        )
        expect(stranded, "the message was not left pending after a failed publication")
        running = compose("ps", "--status", "running", "--services").split()
        expect("redis" not in running, "Redis came back too early")
        expect(effects(wanted) == ["pending|0"], "the message was processed without Redis")
    finally:
        compose("start", "redis")
    phone.reply(RECOVERY_TIMEOUT)
    recovered = wait_for(lambda: effects(wanted) == ["processed|1"], REPLY_TIMEOUT, interval=1)
    expect(recovered, "the stored message did not get exactly one reply")
    expect(phone.received() == 1, "expected one reply after Redis came back")


def run() -> None:
    web = published_url("web", 8000)
    simulator = SimulatorApi(published_url("simulator", 8080))
    webhook = Webhook(f"{web}/webhook", APP_SECRET, PHONE_NUMBER_ID)
    phones = [Phone(number, webhook, simulator) for number in range(1, 8)]
    steps: list[tuple[str, Callable[[], None]]] = [
        ("full booking, masked in /bookings", lambda: full_booking(web, phones[0])),
        ("booking through the terminal client", lambda: terminal_client(web)),
        ("seeding again adds no duplicates", seeded_once),
        ("same message twice, one reply", lambda: repeated_delivery(phones[1])),
        ("two contacts, one slot", lambda: same_slot(web, phones[2], phones[3])),
        ("429, then delivered", lambda: rate_limited(phones[4])),
        ("connection lost after accepting, no resend", lambda: dropped_after_accepting(phones[5])),
        ("Redis stopped and started, message recovered", lambda: without_redis(phones[6])),
    ]
    for name, step in steps:
        started = time.monotonic()
        try:
            step()
        except Failure as failure:
            raise Failure(f"{name}: {failure}") from None
        print(f"ok  {name} ({time.monotonic() - started:.1f} s)", flush=True)
    expect(not simulator.rejected(), f"the simulator refused requests: {simulator.rejected()}")


def show_logs() -> None:
    try:
        print(compose("logs", "--no-color", "--tail", "50", check=False), file=sys.stderr)
    except Exception as error:
        print(f"could not read the logs: {error}", file=sys.stderr)


def remove_services() -> bool:
    arguments = ("down", "--volumes", "--remove-orphans")
    try:
        compose(*arguments)
    except Exception as error:
        command = " ".join(("docker", "compose", "--project-name", PROJECT, *arguments))
        print(
            f"CLEANUP FAILED for project {PROJECT}: {error}\nRemove it by hand: {command}",
            file=sys.stderr,
        )
        return False
    return True


def main() -> None:
    print(f"project {PROJECT}: building images", flush=True)
    passed = removed = False
    try:
        compose("build", timeout=900)
        started = time.monotonic()
        compose("up", "-d", "--wait", "--wait-timeout", "180")
        print(f"ok  services healthy ({time.monotonic() - started:.1f} s)", flush=True)
        run()
        passed = True
        print(f"scenario passed in {time.monotonic() - started:.1f} s after the images were built")
    except Failure as failure:
        print(f"FAILED  {failure}", file=sys.stderr)
        sys.exit(1)
    finally:
        try:
            if not passed:
                show_logs()
        finally:
            removed = remove_services()
    if not removed:
        sys.exit(1)


if __name__ == "__main__":
    main()
