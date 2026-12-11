import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parents[1]
DEBUG = os.getenv("PODAROK_DEBUG", "0") == "1"
SECRET_KEY = os.getenv("PODAROK_SECRET", "")
if DEBUG and not SECRET_KEY:
    SECRET_KEY = "local-development-key-not-for-public-use"
if not DEBUG and len(SECRET_KEY) < 50:
    raise ImproperlyConfigured("Set PODAROK_SECRET to a random secret of at least 50 characters.")

ALLOWED_HOSTS = os.getenv("PODAROK_HOSTS", "localhost,127.0.0.1").split(",")
INSTALLED_APPS = [
    "django.contrib.auth", "django.contrib.contenttypes",
    "django.contrib.sessions", "django.contrib.staticfiles", "podarok",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "podarok.views.limit_session",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "podarok.urls"
WSGI_APPLICATION = "podarok.wsgi.application"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "APP_DIRS": True, "OPTIONS": {"context_processors": ["django.template.context_processors.csrf"]},
}]

if os.getenv("PGHOST"):
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.postgresql", "HOST": os.environ["PGHOST"],
        "PORT": os.getenv("PGPORT", "5432"), "NAME": os.getenv("PGDATABASE", "podarok"),
        "USER": os.getenv("PGUSER", "podarok"), "PASSWORD": os.getenv("PGPASSWORD", ""),
    }}
elif DEBUG:
    DATABASES = {"default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.getenv("PODAROK_DB", BASE_DIR / "podarok-local.sqlite3"),
    }}
else:
    raise ImproperlyConfigured("Configure PostgreSQL with PGHOST, PGDATABASE, PGUSER and PGPASSWORD.")

AUTH_USER_MODEL = "podarok.Account"
PASSWORD_HASHERS = ["django.contrib.auth.hashers.Argon2PasswordHasher"]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]
LANGUAGE_CODE = "ru"
TIME_ZONE = "UTC"
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
SESSION_COOKIE_AGE = 86400
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_SSL_REDIRECT = not DEBUG
SECURE_REDIRECT_EXEMPT = [r"^healthz$"]
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_HSTS_SECONDS = 86400 if not DEBUG else 0
SECURE_REFERRER_POLICY = "no-referrer"
CSRF_FAILURE_VIEW = "podarok.views.csrf_failure"
DATA_UPLOAD_MAX_MEMORY_SIZE = 3_000_000
PASSWORD_RESET_TIMEOUT = 1800
EMAIL_HOST = os.getenv("SMTP_HOST", "")
EMAIL_PORT = int(os.getenv("SMTP_PORT", "587"))
EMAIL_HOST_USER = os.getenv("SMTP_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("SMTP_PASSWORD", "")
EMAIL_USE_TLS = os.getenv("SMTP_TLS", "1") == "1"
EMAIL_TIMEOUT = 8
DEFAULT_FROM_EMAIL = os.getenv("SMTP_FROM", "podarok@localhost")
PUBLIC_ORIGIN = os.getenv("PODAROK_ORIGIN", "")
