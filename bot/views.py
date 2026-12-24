import logging

from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.db import Error as DatabaseFailure
from django.http import HttpRequest, HttpResponse, JsonResponse, UnreadablePostError
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods

from bot.inbox import save_messages
from bot.models import Booking
from bot.payload import DiscardCode, parse_webhook
from bot.signature import is_valid_signature

logger = logging.getLogger(__name__)

DEFAULT_PAGE_SIZE = 10
MAX_PAGE_SIZE = 50
MAX_PAGE = 10_000


@require_GET
def health(request: HttpRequest) -> JsonResponse:
    return JsonResponse({"status": "ok"})


def mask_phone(wa_id: str) -> str:
    suffix = wa_id[-4:]
    if len(wa_id) > 4 and suffix.isascii() and suffix.isdecimal():
        return f"***{suffix}"
    return "***"


@never_cache
@require_GET
def bookings(request: HttpRequest) -> JsonResponse:
    if not constant_time_compare(request.headers.get("X-API-Key", ""), settings.BOOKINGS_API_KEY):
        return JsonResponse({"error": "forbidden"}, status=403)

    try:
        page = int(request.GET.get("page", "1"))
        page_size = int(request.GET.get("page_size", str(DEFAULT_PAGE_SIZE)))
    except ValueError:
        return JsonResponse({"error": "invalid_pagination"}, status=400)
    if not (1 <= page <= MAX_PAGE and 1 <= page_size <= MAX_PAGE_SIZE):
        return JsonResponse({"error": "invalid_pagination"}, status=400)

    offset = (page - 1) * page_size
    rows = list(
        Booking.objects.order_by("slot__starts_at", "id").values_list(
            "id", "slot__starts_at", "service__name", "slot__resource__name", "contact__wa_id"
        )[offset : offset + page_size + 1]
    )
    items = [
        {
            "id": booking_id,
            "starts_at": starts_at.astimezone(settings.DISPLAY_TIME_ZONE).isoformat(),
            "service": service,
            "resource": resource,
            "phone": mask_phone(wa_id),
        }
        for booking_id, starts_at, service, resource, wa_id in rows[:page_size]
    ]
    return JsonResponse(
        {"items": items, "page": page, "page_size": page_size, "has_next": len(rows) > page_size}
    )


@csrf_exempt
@require_http_methods(["GET", "POST"])
def webhook(request: HttpRequest) -> HttpResponse:
    if request.method == "GET":
        return _verify_subscription(request)
    return _receive_events(request)


def _verify_subscription(request: HttpRequest) -> HttpResponse:
    challenge = request.GET.get("hub.challenge", "")
    valid_token = constant_time_compare(
        request.GET.get("hub.verify_token", ""), settings.WHATSAPP_VERIFY_TOKEN
    )
    if not (valid_token and request.GET.get("hub.mode") == "subscribe" and challenge):
        return HttpResponse(status=403)
    return HttpResponse(challenge, content_type="text/plain; charset=utf-8")


def _read_body(request: HttpRequest) -> bytes:
    limit = settings.DATA_UPLOAD_MAX_MEMORY_SIZE
    length = request.META.get("CONTENT_LENGTH", "")
    if length and not (length.isascii() and length.isdecimal()):
        raise ValueError("invalid Content-Length")
    if length or not request.META.get("wsgi.input_terminated"):
        # Django compares Content-Length with the limit before reading.
        return request.body

    # Chunked: without Content-Length, Django would see an empty body.
    body = bytearray()
    while len(body) <= limit:
        try:
            piece = request.META["wsgi.input"].read(limit + 1 - len(body))
        except Exception as error:
            # Malformed chunks raise exceptions specific to each WSGI server.
            raise UnreadablePostError("unreadable chunked body") from error
        if not piece:
            return bytes(body)
        body += piece
    raise RequestDataTooBig("chunked body above the limit")


def _receive_events(request: HttpRequest) -> HttpResponse:
    try:
        body = _read_body(request)
    except RequestDataTooBig:
        return HttpResponse(status=413)
    except (UnreadablePostError, ValueError):
        return HttpResponse(status=400)

    signature = request.headers.get("X-Hub-Signature-256", "")
    if not is_valid_signature(body, signature, settings.WHATSAPP_APP_SECRET):
        return HttpResponse(status=403)

    parsed = parse_webhook(body, settings.WHATSAPP_PHONE_NUMBER_ID)
    for code, count in parsed.discarded.items():
        # Delivery receipts are routine; anything else deserves attention.
        level = logging.INFO if code is DiscardCode.DELIVERY_STATUS else logging.WARNING
        logger.log(level, "webhook_discarded code=%s count=%d", code.value, count)
    try:
        save_messages(parsed.messages, received_at=timezone.now())
    except DatabaseFailure as error:
        # The error text may quote the row, so only its type is logged.
        logger.error("webhook_failed code=database_error type=%s", type(error).__name__)
        return HttpResponse(status=503)
    return HttpResponse(status=200)
