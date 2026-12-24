from collections.abc import Sequence
from datetime import datetime, timedelta
from functools import partial

from django.db import connection, transaction

from bot.models import Contact, InboundStatus
from bot.payload import IncomingMessage
from bot.queue import PROCESS_CONTACT, publish_within_deadline

# The ORM cannot tell which rows ON CONFLICT DO NOTHING inserted; RETURNING can.
_INSERT_MESSAGES = """
    INSERT INTO bot_inboundmessage
        (message_id, contact_id, kind, selection_id, received_at, status, attempts, error)
    SELECT message_id, contact_id, kind, selection_id, received_at, %s, 0, ''
    FROM unnest(%s::text[], %s::bigint[], %s::text[], %s::text[], %s::timestamptz[])
        WITH ORDINALITY AS item
            (message_id, contact_id, kind, selection_id, received_at, position)
    ORDER BY position
    ON CONFLICT (message_id) DO NOTHING
    RETURNING contact_id
"""


def save_messages(messages: Sequence[IncomingMessage], *, received_at: datetime) -> list[int]:
    """Save each message once and return the ids of the contacts that got a new one.

    Those contacts are published after the commit, so a task never looks for an unsaved row.
    """
    if not messages:
        return []
    # Every batch inserts in the same order, so concurrent batches cannot deadlock.
    # One microsecond per position keeps the order in which the batch arrived.
    rows = sorted(
        (
            (message, received_at + timedelta(microseconds=position))
            for position, message in enumerate(messages)
        ),
        key=lambda row: row[0].message_id,
    )
    wa_ids = sorted({message.wa_id for message in messages})

    with transaction.atomic():
        Contact.objects.bulk_create(
            [Contact(wa_id=wa_id) for wa_id in wa_ids], ignore_conflicts=True
        )
        contacts = dict(Contact.objects.filter(wa_id__in=wa_ids).values_list("wa_id", "pk"))
        with connection.cursor() as cursor:
            cursor.execute(
                _INSERT_MESSAGES,
                [
                    InboundStatus.PENDING.value,
                    [message.message_id for message, _ in rows],
                    [contacts[message.wa_id] for message, _ in rows],
                    [message.kind.value for message, _ in rows],
                    [message.selection_id for message, _ in rows],
                    [moment for _, moment in rows],
                ],
            )
            contact_ids = sorted({contact_id for (contact_id,) in cursor.fetchall()})
        # The messages are already safe: a failure here must not turn the answer into an error.
        transaction.on_commit(
            partial(publish_within_deadline, PROCESS_CONTACT, contact_ids), robust=True
        )
        return contact_ids
