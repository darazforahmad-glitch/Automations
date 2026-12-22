"""Django settings for the social post scheduler."""

import sys
from datetime import timedelta
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv
import os

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.getenv(name, default).split(",") if item.strip()]


# --- Core -------------------------------------------------------------------

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "dev-only-insecure-key-change-me")

# Defaults to OFF. A deploy that forgets to set this should be boring, not a
# public traceback with SECRET_KEY in the stack frames — so local development
# opts in (DJANGO_DEBUG=True in .env) rather than production opting out.
DEBUG = env_bool("DJANGO_DEBUG", False)

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,0.0.0.0")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS", "http://localhost:3000")

if not DEBUG and SECRET_KEY == "dev-only-insecure-key-change-me":
    raise ImproperlyConfigured(
        "DJANGO_SECRET_KEY must be set when DEBUG is off. Generate one with:\n"
        '  python -c "from django.core.management.utils import get_random_secret_key; '
        'print(get_random_secret_key())"'
    )

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # third party
    "rest_framework",
    "rest_framework_simplejwt",
    "corsheaders",
    "django_filters",
    "django_celery_beat",
    # local
    "core",
    "accounts",
    "notifications",
    "posts",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    # Lets gunicorn serve the admin's CSS itself — no nginx needed in front.
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# --- Database ---------------------------------------------------------------

DATABASES = {
    "default": dj_database_url.config(
        default=os.getenv(
            "DATABASE_URL",
            "postgres://postgres:postgres@localhost:5432/scheduler",
        ),
        conn_max_age=600,
        conn_health_checks=True,
    )
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# --- i18n / tz --------------------------------------------------------------

LANGUAGE_CODE = "en-us"
# Everything is stored in UTC. The user's local posting times come from
# SchedulePreference.timezone, not from here.
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"
    },
}

# --- Production hardening ---------------------------------------------------

#: True while `manage.py test` is running. CI runs the suite with DEBUG off so
#: it exercises the real production configuration, which means the SSL redirect
#: below would turn every API request from the test client — which speaks plain
#: HTTP — into a 301. Only the redirect stands down; the rest still applies.
TESTING = sys.argv[1:2] == ["test"]

# Only applied with DEBUG off, so local HTTP development is unaffected. Set
# DJANGO_BEHIND_TLS=False if you terminate TLS somewhere that does not set
# X-Forwarded-Proto, otherwise the SSL redirect will loop.
if not DEBUG:
    BEHIND_TLS = env_bool("DJANGO_BEHIND_TLS", True)
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = BEHIND_TLS and not TESTING
    SESSION_COOKIE_SECURE = BEHIND_TLS
    CSRF_COOKIE_SECURE = BEHIND_TLS
    SECURE_HSTS_SECONDS = 31_536_000  # 1 year
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    X_FRAME_OPTIONS = "DENY"

# --- DRF / auth -------------------------------------------------------------

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "rest_framework_simplejwt.authentication.JWTAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
    "DEFAULT_FILTER_BACKENDS": (
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.OrderingFilter",
    ),
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 50,
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(hours=12),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=30),
    "ROTATE_REFRESH_TOKENS": True,
}

CORS_ALLOWED_ORIGINS = env_list("CORS_ALLOWED_ORIGINS", "http://localhost:3000")
CORS_ALLOW_CREDENTIALS = True

# --- Celery -----------------------------------------------------------------

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

# The cache holds one-shot OAuth `state` values, so it must be shared across
# web workers — LocMemCache would break the callback under more than one worker.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": os.getenv("CACHE_URL", REDIS_URL),
    }
}

CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", REDIS_URL)
CELERY_RESULT_BACKEND = os.getenv("CELERY_RESULT_BACKEND", REDIS_URL)
CELERY_TIMEZONE = "UTC"
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = 300
CELERY_TASK_SOFT_TIME_LIMIT = 240
CELERY_BEAT_SCHEDULER = "django_celery_beat.schedulers:DatabaseScheduler"
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True

# DatabaseScheduler syncs these into django_celery_beat's tables on startup, so
# they are both version-controlled here and editable from the admin.
# IMPORTANT: run exactly one `celery beat` process. Two schedulers means every
# post is dispatched twice.
CELERY_BEAT_SCHEDULE = {
    "dispatch-due-publications": {
        "task": "posts.dispatch_due_publications",
        "schedule": 60.0,
    },
    "requeue-stuck-publications": {
        "task": "posts.requeue_stuck_publications",
        "schedule": 600.0,
    },
    "refresh-expiring-tokens": {
        "task": "accounts.refresh_expiring_tokens",
        "schedule": 3600.0,
    },
    "warn-about-expiring-tokens": {
        "task": "accounts.warn_about_expiring_tokens",
        "schedule": 86400.0,
    },
}

# --- Publishing -------------------------------------------------------------

# When true, nothing is sent to LinkedIn or X — publishes are logged instead.
# Keep this on until the OAuth flows are wired and you have verified the queue.
DRY_RUN_PUBLISHING = env_bool("DRY_RUN_PUBLISHING", True)

# Fernet key used to encrypt OAuth tokens at rest.
# Generate with: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
FERNET_KEY = os.getenv("FERNET_KEY", "")

# Posts allowed per account in any rolling 24 hours. Checked before publishing
# so the quota is respected rather than discovered as a 429 — a rate-limit
# rejection still consumes an API call and, on X's free tier, those are scarce.
# X free tier is roughly 17 writes per 24h per user; LinkedIn allows ~150.
# Set to 0 to disable the check for a platform.
PLATFORM_DAILY_POST_LIMITS = {
    "x": int(os.getenv("X_DAILY_POST_LIMIT", "17")),
    "linkedin": int(os.getenv("LINKEDIN_DAILY_POST_LIMIT", "150")),
}

# How many due publications a single dispatcher tick may claim.
DISPATCH_BATCH_SIZE = int(os.getenv("DISPATCH_BATCH_SIZE", "20"))
# A publication older than this is considered stale and will not be fired late.
DISPATCH_GRACE_PERIOD_MINUTES = int(os.getenv("DISPATCH_GRACE_PERIOD_MINUTES", "120"))
# Warn this many days before a LinkedIn token expires (it cannot be refreshed).
TOKEN_EXPIRY_WARNING_DAYS = int(os.getenv("TOKEN_EXPIRY_WARNING_DAYS", "7"))

OAUTH_REDIRECT_BASE = os.getenv("OAUTH_REDIRECT_BASE", "http://localhost:8000")
FRONTEND_BASE_URL = os.getenv("FRONTEND_BASE_URL", "http://localhost:3000")

X_CLIENT_ID = os.getenv("X_CLIENT_ID", "")
X_CLIENT_SECRET = os.getenv("X_CLIENT_SECRET", "")

LINKEDIN_CLIENT_ID = os.getenv("LINKEDIN_CLIENT_ID", "")
LINKEDIN_CLIENT_SECRET = os.getenv("LINKEDIN_CLIENT_SECRET", "")
LINKEDIN_API_VERSION = os.getenv("LINKEDIN_API_VERSION", "202506")

# --- Notifications ----------------------------------------------------------

# Where operational alerts go. "console" only writes to the log, which nobody
# reads — add "ntfy" (easiest: a topic name is the entire setup) or "telegram"
# so a dying LinkedIn token actually reaches you.
NOTIFY_CHANNELS = env_list("NOTIFY_CHANNELS", "console")

# Suppress repeats of the same condition within this window. The token-expiry
# check runs daily for a week before expiry; without this it would nag daily.
NOTIFY_THROTTLE_SECONDS = int(os.getenv("NOTIFY_THROTTLE_SECONDS", str(60 * 60 * 20)))

NTFY_SERVER = os.getenv("NTFY_SERVER", "https://ntfy.sh")
NTFY_TOPIC = os.getenv("NTFY_TOPIC", "")

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

NOTIFY_EMAIL_TO = os.getenv("NOTIFY_EMAIL_TO", "")
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "")
EMAIL_BACKEND = os.getenv(
    "DJANGO_EMAIL_BACKEND", "django.core.mail.backends.smtp.EmailBackend"
)
EMAIL_HOST = os.getenv("EMAIL_HOST", "")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", True)

# --- Logging ----------------------------------------------------------------

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "simple": {"format": "{levelname} {asctime} {name} {message}", "style": "{"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "simple"},
    },
    "root": {"handlers": ["console"], "level": "INFO"},
    "loggers": {
        "publishing": {"handlers": ["console"], "level": "DEBUG", "propagate": False},
        "posts.tasks": {"handlers": ["console"], "level": "DEBUG", "propagate": False},
    },
}
