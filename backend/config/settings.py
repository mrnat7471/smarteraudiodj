import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "unsafe-local-demo-key")
DEBUG = os.getenv("DJANGO_DEBUG", "0") == "1"
if not DEBUG and SECRET_KEY in ("", "unsafe-local-demo-key", "change-me"):
    from django.core.exceptions import ImproperlyConfigured
    raise ImproperlyConfigured("Set DJANGO_SECRET_KEY in .env to a long random value (openssl rand -hex 32).")
ALLOWED_HOSTS = os.getenv("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,backend").split(",")
INSTALLED_APPS = [
    "django.contrib.admin", "django.contrib.auth", "django.contrib.contenttypes",
    "django.contrib.sessions", "django.contrib.messages", "django.contrib.staticfiles",
    "corsheaders", "rest_framework", "django_filters", "drf_spectacular", "django_celery_beat",
    "core", "accounts", "stations", "music", "scheduling", "presenters",
    "ai_providers", "production", "traffic", "news", "playout", "shoutouts", "adverts",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware", "whitenoise.middleware.WhiteNoiseMiddleware", "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware", "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware", "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware", "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "config.urls"
TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "DIRS": [], "APP_DIRS": True,
              "OPTIONS": {"context_processors": ["django.template.context_processors.request", "django.contrib.auth.context_processors.auth", "django.contrib.messages.context_processors.messages"]}}]
WSGI_APPLICATION = "config.wsgi.application"
DATABASES = {"default": {"ENGINE": "django.db.backends.mysql", "NAME": os.getenv("MYSQL_DATABASE", "smarter_audiodj"),
    "USER": os.getenv("MYSQL_USER", "smarter"), "PASSWORD": os.getenv("MYSQL_PASSWORD", ""),
    "HOST": os.getenv("DATABASE_HOST", "mysql"), "PORT": os.getenv("DATABASE_PORT", "3306"),
    "OPTIONS": {"charset": "utf8mb4"}}}
AUTH_PASSWORD_VALIDATORS = []
LANGUAGE_CODE = "en-gb"
TIME_ZONE = "Europe/London"
USE_I18N = True
USE_TZ = True
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "static"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
CORS_ALLOWED_ORIGINS = ["http://localhost:3000", "http://127.0.0.1:3000"]
CORS_ALLOW_CREDENTIALS = True
CSRF_TRUSTED_ORIGINS = ["http://localhost:3000", "http://127.0.0.1:3000", "http://localhost:8001", "http://127.0.0.1:8001"]
# People sign in with AzuraCast (accounts/sso.py). Basic auth with the local
# demo operator is off unless ALLOW_LOCAL_LOGIN=1 (development only).
_AUTH = ["accounts.sso.BearerTokenAuthentication", "rest_framework.authentication.SessionAuthentication"]
if os.getenv("ALLOW_LOCAL_LOGIN") == "1":
    _AUTH.insert(1, "rest_framework.authentication.BasicAuthentication")
REST_FRAMEWORK = {"DEFAULT_AUTHENTICATION_CLASSES": _AUTH,
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_FILTER_BACKENDS": ["django_filters.rest_framework.DjangoFilterBackend", "rest_framework.filters.SearchFilter", "rest_framework.filters.OrderingFilter"],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema"}
SPECTACULAR_SETTINGS = {"TITLE": "SMARTERaudiodj API", "DESCRIPTION": "Radio automation, production and playout control API", "VERSION": "0.1.0"}
CELERY_BROKER_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
CELERY_RESULT_BACKEND = CELERY_BROKER_URL
CELERY_BEAT_SCHEDULE = {
    "replenish-queue": {"task": "scheduling.tasks.replenish_all_queues", "schedule": 60.0},
    "fetch-traffic": {"task": "traffic.tasks.fetch_all_traffic", "schedule": 300.0},
    "sync-azuracast-library": {"task": "music.tasks.sync_azuracast_library", "schedule": 300.0},
    "sync-azuracast-queue": {"task": "music.tasks.sync_azuracast_queue", "schedule": 60.0},
    "plan-dj-links": {"task": "presenters.tasks.plan_dj_links", "schedule": 60.0},
    "process-shoutouts": {"task": "shoutouts.tasks.process_shoutouts", "schedule": 60.0},
    "ad-breaks": {"task": "adverts.tasks.run_ad_breaks", "schedule": 60.0},
    "traffic-schedule": {"task": "traffic.tasks.run_traffic_schedules", "schedule": 60.0},
    "fetch-news": {"task": "news.tasks.fetch_all_news", "schedule": 900.0},
}
DEMO_MODE = os.getenv("DEMO_MODE", "1") == "1"
LIQUIDSOAP_CALLBACK_TOKEN = os.getenv("LIQUIDSOAP_CALLBACK_TOKEN", "")  # required; engine requests are refused without it
# Last-resort release of items reserved by an engine that disappeared without
# restarting. Normal restarts release reservations immediately
# (engine_started), so this must exceed the longest prefetch wait.
PLAYOUT_COMMIT_LEASE_SECONDS = int(os.getenv("PLAYOUT_COMMIT_LEASE_SECONDS", "1800"))
PLAYOUT_STATE_DIR = BASE_DIR / "playout-state"
LOGGING = {"version": 1, "disable_existing_loggers": False, "formatters": {"json": {"format": '{{"time":"{asctime}","level":"{levelname}","logger":"{name}","message":"{message}"}}', "style": "{"}}, "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "json"}}, "root": {"handlers": ["console"], "level": "INFO"}}
