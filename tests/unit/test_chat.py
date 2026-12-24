import json

from bot import conversation_messages as messages
from bot.models import InboundKind
from bot.payload import parse_webhook
from bot.signature import is_valid_signature
from simulator.chat import chat
from simulator.client import Webhook

PHONE = "5500000000001"
SECRET = "synthetic-secret"
MENU = messages.menu("Open", [{"id": "row:a", "title": "First"}], "Pick one")


class FakeSimulator:
    def __init__(self):
        self.items = []

    def add(self, payload):
        self.items.append({"seq": len(self.items) + 1, "payload": payload})

    def messages(self, to, after=0):
        return [item for item in self.items if item["seq"] > after]


class FakeWebhook(Webhook):
    def __init__(self, simulator, replies):
        super().__init__("http://unused", SECRET, "000000000000009")
        object.__setattr__(self, "bodies", [])
        object.__setattr__(self, "simulator", simulator)
        object.__setattr__(self, "replies", list(replies))

    def post(self, body):
        self.bodies.append(body)
        if self.replies:
            self.simulator.add(self.replies.pop(0))
        return 200


def talk(lines, replies=(), history=()):
    simulator = FakeSimulator()
    for payload in history:
        simulator.add(payload)
    webhook = FakeWebhook(simulator, replies)
    output = []
    remaining = iter(lines)

    def read(prompt):
        try:
            return next(remaining)
        except StopIteration:
            raise EOFError from None

    chat(simulator, webhook, PHONE, read=read, write=output.append, reply_timeout=0)
    sent = [parse_webhook(body, "000000000000009").messages[0] for body in webhook.bodies]
    return sent, "\n".join(output)


def test_text_then_option_number():
    sent, output = talk(["oi", "1", "/sair", "ignored"], replies=[MENU])

    assert [message.kind for message in sent] == [InboundKind.TEXT, InboundKind.SELECTION]
    assert sent[1].selection_id == "row:a"
    assert sent[0].message_id != sent[1].message_id
    assert "bot> Pick one\n  1. First" in output


def test_number_out_of_range_is_not_sent():
    sent, output = talk(["oi", "2"], replies=[MENU])

    assert len(sent) == 1
    assert "de 1 a 1" in output


def test_number_without_a_menu_is_plain_text():
    sent, output = talk(["1"])

    assert sent[0].kind == InboundKind.TEXT
    assert "Sem resposta ainda" in output


def talk_with_late_reply(late, lines, replies=()):
    """`late` arrives while the person is typing the line at its position."""
    simulator = FakeSimulator()
    webhook = FakeWebhook(simulator, replies)
    output = []
    remaining = iter(enumerate(lines))

    def read(prompt):
        try:
            position, line = next(remaining)
        except StopIteration:
            raise EOFError from None
        if position in late:
            simulator.add(late[position])
        return line

    chat(simulator, webhook, PHONE, read=read, write=output.append, reply_timeout=0)
    sent = [parse_webhook(body, "000000000000009").messages[0] for body in webhook.bodies]
    return sent, "\n".join(output)


def test_number_typed_as_the_first_menu_arrives_asks_again():
    sent, output = talk_with_late_reply({1: MENU}, ["oi", "1", "1"])

    assert [message.kind for message in sent] == [InboundKind.TEXT, InboundKind.SELECTION]
    assert output.index("1. First") < output.index("Escolha outra vez")


def test_number_meant_for_a_replaced_menu_is_not_sent():
    newer = messages.menu("Open", [{"id": "row:b", "title": "Second"}], "Pick again")

    sent, output = talk_with_late_reply({1: newer}, ["oi", "1", "1"], replies=[MENU])

    assert [message.selection_id for message in sent] == ["", "row:b"]
    assert "1. Second" in output


def test_endless_number_is_out_of_range():
    sent, output = talk(["oi", "9" * 5000, "1"], replies=[MENU])

    assert [message.kind for message in sent] == [InboundKind.TEXT, InboundKind.SELECTION]
    assert "de 1 a 1" in output


def test_earlier_replies_are_not_shown_again():
    _, output = talk([""], history=[messages.text_message("old reply")])

    assert "old reply" not in output


def test_webhook_signs_the_exact_body(monkeypatch):
    captured = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    def open_request(request, timeout):
        captured.append(request)
        return Response()

    monkeypatch.setattr("simulator.client._OPENER.open", open_request)
    webhook = Webhook("http://127.0.0.1:1/webhook", SECRET, "000000000000009")
    body = webhook.text(PHONE, "olá")

    assert webhook.post(body) == 200
    signature = captured[0].get_header("X-hub-signature-256")
    assert is_valid_signature(captured[0].data, signature, SECRET)
    assert json.loads(captured[0].data)["object"] == "whatsapp_business_account"
