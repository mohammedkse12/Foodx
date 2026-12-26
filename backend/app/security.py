"""Security helpers: client identity, safe logging and URL validation."""
import re
from urllib.parse import urlsplit

from flask import current_app, request

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]+")


def _clean(value, limit=200):
    text = _CONTROL_RE.sub(" ", str(value))
    return text[:limit]


def client_ip():
    """Return the peer address; ProxyFix only runs for trusted proxies."""
    address = (request.remote_addr or "").strip()
    return _clean(address, 64) if address else "unknown"


def log_security_event(event, level="warning", **fields):
    """Emit a structured, injection-safe security log line."""
    parts = [f"security_event={_clean(event, 64)}", f"ip={client_ip()}"]
    for key, value in fields.items():
        if value is None:
            continue
        safe_key = re.sub(r"[^a-z0-9_]", "", str(key).lower()) or "field"
        parts.append(f"{safe_key}={_clean(value)}")
    message = " ".join(parts)
    logger = current_app.logger
    if level == "error":
        logger.error(message)
    elif level == "info":
        logger.info(message)
    elif level == "debug":
        logger.debug(message)
    else:
        logger.warning(message)


def safe_external_url(value):
    """Return an absolute http(s) URL or a safe local path, else None."""
    if not value or not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw or len(raw) > 500:
        return None
    if _CONTROL_RE.search(raw):
        return None
    # Reject backslashes and whitespace: browsers normalise backslashes to
    # slashes, which could turn "/\\evil.example" into "//evil.example".
    if "\\" in raw or any(ch.isspace() for ch in raw):
        return None
    if raw.startswith("/") and not raw.startswith("//"):
        return raw
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None
    if parsed.username or parsed.password:
        return None
    return raw


def safe_download_name(value, fallback):
    if value:
        cleaned = str(value).replace("\\", "/").rsplit("/", 1)[-1]
        cleaned = _CONTROL_RE.sub("", cleaned).strip()
        if cleaned and cleaned not in (".", ".."):
            return cleaned[:255]
    return fallback


SAFE_MEDIA_MIMES = {
    "image/jpeg": "image/jpeg",
    "image/jpg": "image/jpeg",
    "image/png": "image/png",
    "image/webp": "image/webp",
    "application/pdf": "application/pdf",
}


def safe_media_mime(value, fallback="application/octet-stream"):
    mime = (value or "").split(";", 1)[0].strip().lower()
    return SAFE_MEDIA_MIMES.get(mime, fallback)
