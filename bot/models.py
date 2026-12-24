from django.db import models
from django.db.models.functions import Mod
from django.db.models.lookups import Exact

SLOT_MINUTES = 30
BOOKING_SLOT_UNIQUE = "booking_slot_unique"


class Contact(models.Model):
    wa_id = models.CharField(max_length=32, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)


class Service(models.Model):
    name = models.CharField(max_length=100)
    active = models.BooleanField(default=True)


class Resource(models.Model):
    name = models.CharField(max_length=100)


class Slot(models.Model):
    resource = models.ForeignKey(Resource, on_delete=models.PROTECT)
    starts_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["starts_at", "resource"], name="slot_resource_start_uq"
            ),
            models.CheckConstraint(
                # PostgreSQL returns exact epoch seconds, including fractional seconds.
                condition=Exact(
                    Mod(
                        models.Func(
                            models.F("starts_at"),
                            template="EXTRACT(EPOCH FROM %(expressions)s)",
                            output_field=models.DecimalField(),
                        ),
                        models.Value(SLOT_MINUTES * 60),
                    ),
                    models.Value(0),
                ),
                name="slot_starts_at_half_hour",
            ),
        ]


class Booking(models.Model):
    slot = models.ForeignKey(Slot, on_delete=models.PROTECT)
    service = models.ForeignKey(Service, on_delete=models.PROTECT)
    contact = models.ForeignKey(Contact, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["slot"], name=BOOKING_SLOT_UNIQUE)]


class InboundKind(models.TextChoices):
    TEXT = "text"
    SELECTION = "selection"
    UNSUPPORTED = "unsupported"


class InboundStatus(models.TextChoices):
    PENDING = "pending"
    PROCESSED = "processed"
    FAILED = "failed"


class InboundError(models.TextChoices):
    PROCESSING_FAILED = "processing_failed"


class InboundMessage(models.Model):
    message_id = models.CharField(max_length=255, unique=True)
    contact = models.ForeignKey(Contact, on_delete=models.CASCADE)
    kind = models.CharField(max_length=11, choices=InboundKind.choices)
    selection_id = models.CharField(max_length=255, blank=True)
    received_at = models.DateTimeField()
    status = models.CharField(
        max_length=9, choices=InboundStatus.choices, default=InboundStatus.PENDING
    )
    attempts = models.PositiveIntegerField(default=0)
    processed_at = models.DateTimeField(null=True, blank=True)
    error = models.CharField(max_length=32, choices=InboundError.choices, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(kind__in=InboundKind.values), name="inbound_kind_valid"
            ),
            models.CheckConstraint(
                condition=models.Q(kind=InboundKind.SELECTION) | models.Q(selection_id=""),
                name="inbound_selection_id_matches_kind",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=InboundStatus.values), name="inbound_status_valid"
            ),
            models.CheckConstraint(
                condition=models.Q(error__in=["", *InboundError.values]), name="inbound_error_valid"
            ),
        ]
        indexes = [
            models.Index(
                fields=["contact", "received_at", "id"],
                condition=models.Q(status=InboundStatus.PENDING),
                name="inbound_pending_contact_idx",
            ),
        ]


class ConversationStep(models.TextChoices):
    CHOOSING_SERVICE = "choosing_service"
    CHOOSING_SLOT = "choosing_slot"
    CONFIRMING = "confirming"


class Conversation(models.Model):
    contact = models.OneToOneField(Contact, on_delete=models.CASCADE, primary_key=True)
    step = models.CharField(max_length=16, choices=ConversationStep.choices)
    service = models.ForeignKey(Service, on_delete=models.PROTECT, null=True, blank=True)
    slot = models.ForeignKey(Slot, on_delete=models.PROTECT, null=True, blank=True)
    token = models.CharField(max_length=64)
    expires_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(step__in=ConversationStep.values), name="conversation_step_valid"
            ),
        ]


class OutboundStatus(models.TextChoices):
    PENDING = "pending"
    SENDING = "sending"
    SENT = "sent"
    UNCERTAIN = "uncertain"
    FAILED = "failed"


class OutboundError(models.TextChoices):
    RATE_LIMITED = "rate_limited"
    CONNECTION_NOT_OPENED = "connection_not_opened"
    PROVIDER_REJECTED = "provider_rejected"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    SEND_TIMEOUT = "send_timeout"
    CONNECTION_LOST = "connection_lost"
    INVALID_PROVIDER_RESPONSE = "invalid_provider_response"
    LEASE_EXPIRED = "lease_expired"


class OutboundMessage(models.Model):
    logical_key = models.CharField(max_length=255, unique=True)
    contact = models.ForeignKey(Contact, on_delete=models.CASCADE)
    payload = models.JSONField()
    status = models.CharField(
        max_length=9, choices=OutboundStatus.choices, default=OutboundStatus.PENDING
    )
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField()
    claim_token = models.UUIDField(null=True, blank=True)
    lease_until = models.DateTimeField(null=True, blank=True)
    provider_message_id = models.CharField(max_length=255, blank=True)
    error = models.CharField(max_length=32, choices=OutboundError.choices, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=OutboundStatus.values), name="outbound_status_valid"
            ),
            models.CheckConstraint(
                condition=models.Q(error__in=["", *OutboundError.values]),
                name="outbound_error_valid",
            ),
            models.CheckConstraint(
                condition=~models.Q(status=OutboundStatus.SENDING)
                | models.Q(claim_token__isnull=False, lease_until__isnull=False),
                name="outbound_sending_requires_claim",
            ),
            models.UniqueConstraint(
                fields=["contact"],
                condition=models.Q(status=OutboundStatus.SENDING),
                name="outbound_one_sending_per_contact",
            ),
        ]
        indexes = [
            models.Index(
                fields=["contact", "id"],
                condition=models.Q(status=OutboundStatus.PENDING),
                name="outbound_pending_contact_idx",
            ),
        ]
