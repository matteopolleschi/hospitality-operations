"""Django settings for the Hospitality Operations Platform.

Configuration is read from environment variables so the same code runs in
local development, CI and an EU-hosted production environment.
"""

import importlib.util
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def env_bool(name: str, default: bool = False) -> bool:
    return os.environ.get(name, str(default)).lower() in {"1", "true", "yes", "on"}


# "server" (gunicorn/container, PostgreSQL) or "cloudflare" (Python Worker, D1 + R2 bindings).
RUNTIME = os.environ.get("HOSPITALITY_RUNTIME", "server")
ON_CLOUDFLARE = RUNTIME == "cloudflare"
# Cloudflare's build step (collectstatic) runs without a database.
WORKERS_CI = os.environ.get("WORKERS_CI") == "1"

DEBUG = env_bool("DJANGO_DEBUG", False)
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-insecure-key-change-me")
if not DEBUG and SECRET_KEY.startswith("dev-") and env_bool("DJANGO_REQUIRE_SECRET", False):
    raise RuntimeError("DJANGO_SECRET_KEY must be set in production")

ALLOWED_HOSTS = [h for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,testserver").split(",") if h]
CSRF_TRUSTED_ORIGINS = [o for o in os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "apps.core",
    "apps.crm",
    "apps.catalog",
    "apps.access",
    "apps.contracts",
    "apps.orders",
    "apps.workforce",
    "apps.planning",
    "apps.attendance",
    "apps.quality",
    "apps.finance",
    "apps.notifications",
]

# OpenAPI generation is optional (not bundled in the Python Worker).
HAS_SPECTACULAR = importlib.util.find_spec("drf_spectacular") is not None
if HAS_SPECTACULAR:
    INSTALLED_APPS.append("drf_spectacular")

MIDDLEWARE = [
    "apps.core.middleware.CorrelationIdMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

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

# --------------------------------------------------------------------- database
# DB_ENGINE: "postgres" (default, via DATABASE_URL), "sqlite", "d1" (Cloudflare
# binding, Python Workers only) or "d1-emulation" (SQLite with D1 semantics, tests).
DB_ENGINE = os.environ.get("DB_ENGINE", "d1" if ON_CLOUDFLARE else "postgres")

if WORKERS_CI:
    DATABASES = {}
elif DB_ENGINE == "d1":
    DATABASES = {
        "default": {
            "ENGINE": "django_cf.db.backends.d1",
            "CLOUDFLARE_BINDING": os.environ.get("D1_BINDING", "DB"),
        }
    }
elif DB_ENGINE in {"sqlite", "d1-emulation"}:
    DATABASES = {
        "default": {
            "ENGINE": "apps.core.db_backends.d1_emulation" if DB_ENGINE == "d1-emulation" else "django.db.backends.sqlite3",
            "NAME": os.environ.get("SQLITE_PATH", str(BASE_DIR / "db.sqlite3")),
        }
    }
else:
    import dj_database_url

    DATABASES = {
        "default": dj_database_url.config(
            env="DATABASE_URL",
            default="postgres://hospitality:hospitality@localhost:5432/hospitality",
            conn_max_age=60,
        )
    }

# The audit append-only trigger blocks DELETE, which the D1-emulation test
# backend needs for flushing between tests.
AUDIT_DB_TRIGGER = env_bool("AUDIT_DB_TRIGGER", DB_ENGINE != "d1-emulation")

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# All timestamps are stored in UTC; site-local rendering uses Site.timezone.
LANGUAGE_CODE = "it"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
DEFAULT_SITE_TIMEZONE = "Europe/Rome"

STATIC_URL = "/static/"
# On Cloudflare, static files are collected outside backend/ (so they are not
# bundled as Python modules) and served by Workers Static Assets from ./staticfiles.
STATIC_ROOT = (BASE_DIR.parent if (ON_CLOUDFLARE or WORKERS_CI) else BASE_DIR) / "staticfiles" / "static"

# -------------------------------------------------------------------- documents
# Documents are private: they are never served from a public bucket URL but
# streamed through an authorised API view (GET /api/v1/documents/{id}/download).
DOCUMENT_STORAGE = os.environ.get(
    "DOCUMENT_STORAGE", "r2-binding" if ON_CLOUDFLARE else ("r2-s3" if os.environ.get("R2_BUCKET") else "local")
)
if DOCUMENT_STORAGE == "r2-binding":
    _documents = {
        "BACKEND": "django_cf.storage.R2Storage",
        "OPTIONS": {"binding": os.environ.get("R2_BINDING", "DOCUMENTS"), "location": "", "allow_overwrite": False},
    }
elif DOCUMENT_STORAGE == "r2-s3":
    # R2 through its S3-compatible API (container / VM deployments). Requires django-storages + boto3.
    _documents = {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": {
            "bucket_name": os.environ["R2_BUCKET"],
            "endpoint_url": os.environ.get(
                "R2_ENDPOINT_URL", f"https://{os.environ.get('R2_ACCOUNT_ID', '')}.r2.cloudflarestorage.com"
            ),
            "access_key": os.environ.get("R2_ACCESS_KEY_ID"),
            "secret_key": os.environ.get("R2_SECRET_ACCESS_KEY"),
            "region_name": "auto",
            "signature_version": "s3v4",
            "default_acl": None,
            "file_overwrite": False,
            "querystring_auth": True,
            "querystring_expire": 300,  # short-lived signed URLs (§11)
        },
    }
elif DOCUMENT_STORAGE == "memory":
    _documents = {"BACKEND": "django.core.files.storage.InMemoryStorage"}
else:
    _documents = {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
        "OPTIONS": {"location": os.environ.get("DOCUMENT_ROOT", str(BASE_DIR / "private_documents"))},
    }
STORAGES = {
    "default": _documents,
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
DOCUMENT_MAX_BYTES = int(os.environ.get("DOCUMENT_MAX_BYTES", str(20 * 1024 * 1024)))

PWA_ROOT = os.environ.get("PWA_ROOT", str(BASE_DIR.parent / "frontend" / "worker-app" / "out"))

# Token for the one-off operations endpoints (/ops/migrate, /ops/bootstrap) used
# on Cloudflare, where there is no shell to run manage.py. Disabled when empty.
OPS_TOKEN = os.environ.get("OPS_TOKEN", "")

# Demo data through POST /ops/seed: never enable it on an installation with real data.
ALLOW_DEMO_SEED = env_bool("ALLOW_DEMO_SEED", False)
CONSOLE_ROOT = os.environ.get("CONSOLE_ROOT", str(BASE_DIR.parent / "frontend" / "console" / "out"))

# TOTP for admin, finance and HR. On by default outside DEBUG.
MFA_ENFORCED = env_bool("MFA_ENFORCED", not DEBUG)
MFA_KEY = os.environ.get("MFA_KEY", SECRET_KEY)

# "manual" (default) or "sandbox" (development only); see apps/finance/providers.py.
INVOICING_PROVIDER = os.environ.get("INVOICING_PROVIDER", "manual")
ALLOW_SANDBOX_INVOICING = DEBUG
INVOICING_WEBHOOK_SECRET = os.environ.get("INVOICING_WEBHOOK_SECRET", "")

# Email needs SMTP, so it works on a server but not on Workers (in-app notifications work on both).
EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", True)
EMAIL_TIMEOUT = 10
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "noreply@localhost")
PUBLIC_URL = os.environ.get("PUBLIC_URL", "")

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework.authentication.SessionAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_PAGINATION_CLASS": "apps.core.pagination.DefaultCursorPagination",
    "PAGE_SIZE": 50,
    "EXCEPTION_HANDLER": "apps.core.errors.exception_handler",
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema" if HAS_SPECTACULAR else "rest_framework.schemas.openapi.AutoSchema",
    "COERCE_DECIMAL_TO_STRING": True,
    "UNAUTHENTICATED_USER": "django.contrib.auth.models.AnonymousUser",
    "DEFAULT_THROTTLE_RATES": {"login": os.environ.get("LOGIN_THROTTLE", "10/min"), "mfa": "10/min"},
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Hospitality Operations Platform API",
    "DESCRIPTION": "ERP verticale per appalti di servizi alberghieri (Daphne Solutions).",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "SCHEMA_PATH_PREFIX": "/api/v1",
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": os.environ.get("LOG_LEVEL", "INFO")},
}

# Error monitoring, optional: pip install sentry-sdk and set SENTRY_DSN.
if os.environ.get("SENTRY_DSN") and importlib.util.find_spec("sentry_sdk"):
    import sentry_sdk

    sentry_sdk.init(dsn=os.environ["SENTRY_DSN"], send_default_pii=False, max_request_body_size="never",
                    include_local_variables=False,
                    traces_sample_rate=float(os.environ.get("SENTRY_TRACES_SAMPLE_RATE", "0")))
