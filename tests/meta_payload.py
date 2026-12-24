"""Synthetic webhook bodies in the format documented by Meta. Area code 00 does not exist."""

import hashlib
import hmac
import json

APP_SECRET = "synthetic-app-secret"
VERIFY_TOKEN = "synthetic-verify-token"
PHONE_NUMBER_ID = "000000000000009"
PHONE = "5500000000001"
OTHER_PHONE = "5500000000002"


def text(message_id, phone=PHONE, body="synthetic text"):
    return {
        "from": phone,
        "id": message_id,
        "timestamp": "1893585600",
        "type": "text",
        "text": {"body": body},
    }


def reply(message_id, selection_id, reply_type="list_reply", phone=PHONE):
    return {
        "from": phone,
        "id": message_id,
        "timestamp": "1893585600",
        "type": "interactive",
        "interactive": {"type": reply_type, reply_type: {"id": selection_id, "title": "Option"}},
    }


def change(*messages, phone_number_id=PHONE_NUMBER_ID, **extra):
    value = {
        "messaging_product": "whatsapp",
        "metadata": {"display_phone_number": "5500000000009", "phone_number_id": phone_number_id},
        **extra,
    }
    if messages:
        value["messages"] = list(messages)
    return {"field": "messages", "value": value}


def envelope(*changes):
    return {
        "object": "whatsapp_business_account",
        "entry": [{"id": "000000000000008", "changes": [item]} for item in changes],
    }


def encode(*messages):
    return json.dumps(envelope(change(*messages))).encode()


def sign(body, secret=APP_SECRET):
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
