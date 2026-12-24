import os
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.exceptions import ImproperlyConfigured

from config.env import bearer_token, flag, http_base_url, postgres_database, required

SECRET_KEY = required("DJANGO_SECRET_KEY")
BOOKINGS_API_KEY = required("BOOKINGS_API_KEY")
WHATSAPP_APP_SECRET = required("WHATSAPP_APP_SECRET")
WHATSAPP_VERIFY_TOKEN = required("WHATSAPP_VERIFY_TOKEN")
WHATSAPP_PHONE_NUMBER_ID = required("WHATSAPP_PHONE_NUMBER_ID")
WHATSAPP_ACCESS_TOKEN = bearer_token("WHATSAPP_ACCESS_TOKEN")
META_API_BASE_URL = http_base_url("META_API_BASE_URL")
DEBUG = flag("DJANGO_DEBUG")
ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if host.strip()
]

# No admin, sessions or login: the system has no human users.
INSTALLED_APPS = ["bot"]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
]
# Largest webhook body that Meta sends (3 MB).
DATA_UPLOAD_MAX_MEMORY_SIZE = 3 * 1024 * 1024
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {"default": postgres_database("DATABASE_URL")}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Merged with Django's own defaults.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(levelname)s %(name)s %(message)s"}},
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "plain"},
        "null": {"class": "logging.NullHandler"},
    },
    "loggers": {
        "bot": {"handlers": ["console"], "level": "INFO", "propagate": False},
        # SQL parameters are logged at DEBUG and may hold personal data.
        "django.db.backends": {"level": "INFO"},
        # Access lines carry the query string, where Meta sends the verification token.
        "django.server": {"handlers": ["null"], "propagate": False},
        # Transport diagnostics may quote headers or other data from the provider.
        "httpx": {"handlers": ["null"], "propagate": False},
        "httpcore": {"handlers": ["null"], "propagate": False},
    },
}

USE_TZ = True
TIME_ZONE = "UTC"
try:
    DISPLAY_TIME_ZONE = ZoneInfo(os.environ.get("DISPLAY_TIME_ZONE", "America/Sao_Paulo"))
except (ValueError, ZoneInfoNotFoundError):
    raise ImproperlyConfigured("DISPLAY_TIME_ZONE must be a valid IANA time zone") from None

# Redis is only a transport: no result backend, JSON only, and fail fast when it is down.
CELERY_BROKER_URL = required("REDIS_URL")
CELERY_TASK_SERIALIZER = "json"
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_IGNORE_RESULT = True
CELERY_TASK_PUBLISH_RETRY = False
CELERY_BROKER_CONNECTION_TIMEOUT = 2
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_BROKER_TRANSPORT_OPTIONS = {"socket_connect_timeout": 2, "socket_timeout": 5}
# Recovery belongs to the database: tasks have neither retry nor late acknowledgement.
CELERY_BEAT_SCHEDULE = {
    # A queue delayed for up to a minute keeps its sweeps: at most six are valid at a time.
    # Expired ones stay in Redis until a worker discards them without running.
    "sweep": {"task": "bot.sweep", "schedule": 10.0, "options": {"expires": 60}},
}
