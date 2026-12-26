import os
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

from dotenv import load_dotenv

# Expected layout: foodx/backend/app/config.py -> the environment file is
# foodx/.env at the repository root.
BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BACKEND_DIR.parent
load_dotenv(PROJECT_ROOT / ".env")


def env_bool(name, default=False):
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def env_int(name, default, minimum=None):
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    if minimum is not None and value < minimum:
        return minimum
    return value


def _postgres_url_with_driver(url):
    """Use the installed psycopg2 driver explicitly (SQLAlchemy 2.1 default is psycopg 3)."""
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg2://" + url[len(prefix):]
    return url


class Config:
    DB_HOST = os.getenv("DB_HOST", "localhost")
    DB_PORT = os.getenv("DB_PORT", "5432")
    DB_NAME = os.getenv("DB_NAME", "foodx_db")
    DB_USER = os.getenv("DB_USER", "mohammed")
    DB_PASSWORD = os.getenv("DB_PASSWORD", "")

    use_postgres = env_bool("USE_POSTGRES", False)
    DB_SCHEMA = os.getenv("DB_SCHEMA", "public")
    if use_postgres:
        SQLALCHEMY_DATABASE_URI = _postgres_url_with_driver(os.getenv(
            "DATABASE_URL",
            f"postgresql+psycopg2://{DB_USER}:{DB_PASSWORD}@{DB_HOST}:{DB_PORT}/{DB_NAME}"
        ))
        if DB_SCHEMA and DB_SCHEMA != "public":
            SQLALCHEMY_DATABASE_URI += (
                "?options=" + quote(f"-c search_path={DB_SCHEMA}")
            )
    else:
        SQLALCHEMY_DATABASE_URI = os.getenv(
            "SQLALCHEMY_DATABASE_URI",
            "sqlite:///foodx.db"
        )

    SQLALCHEMY_TRACK_MODIFICATIONS = False
    DEBUG = env_bool("DEBUG", False)
    TESTING = False

    # Request/body limits (defence against oversized or deeply split forms)
    MAX_CONTENT_LENGTH = env_int("MAX_CONTENT_LENGTH", 4 * 1024 * 1024, 1024)
    MAX_FORM_MEMORY_SIZE = env_int("MAX_FORM_MEMORY_SIZE", 2 * 1024 * 1024, 1024)
    MAX_FORM_PARTS = env_int("MAX_FORM_PARTS", 50, 1)

    SECRET_KEY = os.getenv("SECRET_KEY", "change-me-in-production")
    WTF_CSRF_ENABLED = False

    # Server-side sessions: only a signed opaque session id is sent to the
    # browser; pending OTP/password data stays in the database.
    SESSION_COOKIE_NAME = "foodx_session"
    SESSION_COOKIE_PATH = "/"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_TTL_SECONDS = env_int("SESSION_TTL_SECONDS", 60 * 60, 60)
    SESSION_COOKIE_SECURE = env_bool("SESSION_COOKIE_SECURE", False)

    # JWT authentication (HttpOnly cookies + CSRF double-submit protection)
    JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY", "")
    JWT_ACCESS_TOKEN_EXPIRES = timedelta(
        minutes=env_int("JWT_ACCESS_TOKEN_MINUTES", 60, 1)
    )
    JWT_REFRESH_TOKEN_EXPIRES = timedelta(
        days=env_int("JWT_REFRESH_TOKEN_DAYS", 30, 1)
    )
    JWT_TOKEN_LOCATION = ["headers", "cookies"]
    JWT_ACCESS_COOKIE_PATH = "/"
    JWT_COOKIE_CSRF_PROTECT = True
    JWT_CSRF_IN_COOKIES = True
    JWT_CSRF_HEADER_NAME = "X-CSRF-TOKEN"
    JWT_COOKIE_SECURE = env_bool("JWT_COOKIE_SECURE", False)
    JWT_COOKIE_SAMESITE = "Lax"

    # Only honour X-Forwarded-* when explicitly deployed behind this many
    # trusted reverse proxies. Zero means direct connections (ignore header).
    TRUSTED_PROXY_HOPS = env_int("TRUSTED_PROXY_HOPS", 0, 0)

    # Optional HSTS when served over HTTPS (or behind a trusted TLS proxy)
    ENABLE_HSTS = env_bool("ENABLE_HSTS", False)

    # Mail configuration for OTP
    MAIL_SERVER = os.getenv("MAIL_SERVER", "smtp.gmail.com")
    MAIL_PORT = env_int("MAIL_PORT", 587, 1)
    MAIL_USE_TLS = env_bool("MAIL_USE_TLS", True)
    MAIL_USERNAME = os.getenv("MAIL_USERNAME", "")
    MAIL_PASSWORD = os.getenv("MAIL_PASSWORD", "")
    MAIL_DEFAULT_SENDER = os.getenv("MAIL_DEFAULT_SENDER", "no-reply@foodx.com")
    MAIL_TIMEOUT = env_int("MAIL_TIMEOUT", 10, 1)
    # Explicit opt-in for printing OTP codes to stdout in local demos only.
    ALLOW_CONSOLE_OTP = env_bool("ALLOW_CONSOLE_OTP", False)
    # Local-only fake OTP mode: skips SMTP and returns the OTP to the client
    # (displayed by the React UI). Never enable this in production.
    OTP_FAKE_MODE = env_bool("OTP_FAKE_MODE", False)

    CORS_ORIGINS = [
        origin.strip()
        for origin in os.getenv("CORS_ORIGINS", "").split(",")
        if origin.strip()
    ]
