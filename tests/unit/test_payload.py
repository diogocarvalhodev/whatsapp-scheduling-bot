import json

import pytest

from bot.payload import parse_webhook
from tests.meta_payload import (
    OTHER_PHONE,
    PHONE,
    PHONE_NUMBER_ID,
    change,
    encode,
    envelope,
    reply,
    text,
)


def parse(document):
    body = document if isinstance(document, bytes) else json.dumps(document).encode()
    parsed = parse_webhook(body, PHONE_NUMBER_ID)
    messages = [(m.message_id, m.wa_id, m.kind.value, m.selection_id) for m in parsed.messages]
    return messages, {code.value: count for code, count in parsed.discarded.items()}


def test_reads_whole_batch_and_keeps_order():
    image = {"from": PHONE, "id": "wamid.4", "type": "image", "image": {"id": "media"}}
    form = reply("wamid.5", "ignored", "nfm_reply")

    messages, discarded = parse(
        envelope(
            change(text("wamid.1"), reply("wamid.2", "service:1", phone=OTHER_PHONE)),
            change(reply("wamid.3", "confirm", "button_reply"), image, form),
        )
    )

    assert messages == [
        ("wamid.1", PHONE, "text", ""),
        ("wamid.2", OTHER_PHONE, "selection", "service:1"),
        ("wamid.3", PHONE, "selection", "confirm"),
        ("wamid.4", PHONE, "unsupported", ""),
        ("wamid.5", PHONE, "unsupported", ""),
    ]
    assert discarded == {}


INVALID_IDS = ["", "x" * 256, "nul\0", "\ud800", "é", "line\n", 7, None, ["x"]]


@pytest.mark.parametrize(
    ("item", "code"),
    [
        *[(text(value), "invalid_message_id") for value in INVALID_IDS],
        *[(reply("wamid.bad", value), "invalid_selection_id") for value in INVALID_IDS],
        *[
            (text("wamid.bad", phone), "invalid_phone")
            for phone in ("", "1" * 33, "55\0", "+5500", "٣", 55, ["55"])
        ],
        (text("wamid.bad", None), "missing_phone"),
        ({"id": "wamid.bad", "type": "text"}, "missing_phone"),
        ({"id": "wamid.bad", "from": PHONE}, "unknown_format"),
        ({"id": "wamid.bad", "from": PHONE, "type": "interactive"}, "unknown_format"),
        (
            {
                "id": "wamid.bad",
                "from": PHONE,
                "type": "interactive",
                "interactive": {"type": "list_reply", "list_reply": "x"},
            },
            "invalid_selection_id",
        ),
        ("not an object", "unknown_format"),
    ],
)
def test_invalid_message_does_not_drop_its_neighbours(item, code):
    messages, discarded = parse(encode(text("wamid.1"), item, text("wamid.2")))

    assert [message[0] for message in messages] == ["wamid.1", "wamid.2"]
    assert discarded == {code: 1}


def test_accepts_ids_at_the_limit():
    messages, discarded = parse(encode(reply("m" * 255, "s" * 255, phone="0" * 32)))

    assert messages == [("m" * 255, "0" * 32, "selection", "s" * 255)]
    assert discarded == {}


@pytest.mark.parametrize(
    ("document", "code"),
    [
        (b"", "invalid_json"),
        (b"{", "invalid_json"),
        (b"\xff\xfe\xfa", "invalid_json"),
        pytest.param(b"[" * 200_000, "invalid_json", id="deep-nesting"),
        pytest.param(b"9" * 5_000, "invalid_json", id="huge-number"),
        ([], "unknown_format"),
        ({"object": "page", "entry": []}, "unknown_format"),
        ({"object": "whatsapp_business_account"}, "unknown_format"),
        ({"object": "whatsapp_business_account", "entry": [None]}, "unknown_format"),
        (envelope(None), "unknown_format"),
        (envelope({"field": "messages", "value": []}), "unknown_format"),
        (envelope(change(text("wamid.1")) | {"field": "account_update"}), "unknown_format"),
        (envelope(change(errors=[{"code": 1}])), "unknown_format"),
        (envelope(change(text("wamid.1"), phone_number_id="1")), "other_number"),
        (envelope(change(text("wamid.1"), phone_number_id=int(PHONE_NUMBER_ID))), "other_number"),
        (envelope(change(text("wamid.1"), metadata=None)), "other_number"),
        (envelope(change(statuses=[{"id": "wamid.1", "status": "sent"}])), "delivery_status"),
    ],
)
def test_unusable_content_becomes_a_code(document, code):
    assert parse(document) == ([], {code: 1})


def test_other_number_does_not_drop_the_configured_one():
    messages, discarded = parse(
        envelope(change(text("wamid.1"), phone_number_id="1"), change(text("wamid.2")))
    )

    assert [message[0] for message in messages] == ["wamid.2"]
    assert discarded == {"other_number": 1}


def test_repr_hides_personal_data():
    parsed = parse_webhook(encode(reply("wamid.marked", "marked-choice")), PHONE_NUMBER_ID)

    assert PHONE not in repr(parsed)
    assert "marked" not in repr(parsed)
