from django.conf import settings
from django.http import HttpRequest, JsonResponse
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from bot.models import Booking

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
