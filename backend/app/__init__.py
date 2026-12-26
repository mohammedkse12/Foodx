"""FoodX Flask application factory."""
import hashlib
import hmac
import secrets
from datetime import datetime, timezone
from urllib.parse import urlsplit

from flask import Flask, jsonify, redirect, request, url_for
from flask_cors import CORS
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import Config
from .database import run_schema_migrations
from .extensions import db, jwt
from .models import RevokedToken
from .sessions import DatabaseSessionInterface

_WEAK_SECRETS = {
    "",
    "change-me-in-production",
    "your-secret-key-here",
    "your-secret-key",
    "secret",
    "dev",
}

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "base-uri 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'none'; "
    "form-action 'self'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' https://fonts.gstatic.com data:; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "script-src 'self'; "
    "connect-src 'self'; "
    "manifest-src 'self'; "
    "worker-src 'self'"
)

_API_ERROR_MESSAGES = {
    400: ("طلب غير صالح.", "BAD_REQUEST"),
    404: ("المسار المطلوب غير موجود.", "NOT_FOUND"),
    405: ("طريقة الطلب غير مسموحة.", "METHOD_NOT_ALLOWED"),
    415: ("نوع المحتوى غير مدعوم.", "UNSUPPORTED_MEDIA_TYPE"),
}


def _jwt_error(message, status=401):
    """Return JSON for API calls and send browsers to the React app."""
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "message": message}), status
    return redirect(url_for("main.app_index"))


@jwt.unauthorized_loader
def _missing_token(reason):
    return _jwt_error("Authentication required")


@jwt.invalid_token_loader
def _invalid_token(reason):
    return _jwt_error("Invalid token")


@jwt.expired_token_loader
def _expired_token(jwt_header, jwt_payload):
    return _jwt_error("Token has expired")


@jwt.revoked_token_loader
def _revoked_token(jwt_header, jwt_payload):
    return _jwt_error("Token has been revoked")


@jwt.token_in_blocklist_loader
def _is_token_revoked(jwt_header, jwt_payload):
    jti = jwt_payload.get("jti")
    if not jti:
        return False
    try:
        row = db.session.get(RevokedToken, str(jti))
    except SQLAlchemyError:
        # Fail closed: never accept a token when revocation state is unknown.
        db.session.rollback()
        return True
    if row is None:
        return False
    expires_at = row.expires_at
    if expires_at is None:
        return True
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at > datetime.now(timezone.utc)


_WEAK_SECRET_PREFIXES = (
    "change-me",
    "change_me",
    "replace-with",
    "replace-with-",
    "your-secret",
    "your_secret",
    "placeholder",
)


def _looks_weak_secret(value):
    if not isinstance(value, str):
        return True
    stripped = value.strip()
    lowered = stripped.lower()
    return (
        stripped in _WEAK_SECRETS
        or lowered in _WEAK_SECRETS
        or lowered.startswith(_WEAK_SECRET_PREFIXES)
        or len(stripped) < 32
    )


def _harden_secret_config(app):
    """Refuse placeholder keys outside tests; always derive a separate JWT key."""
    secret = app.config.get("SECRET_KEY")
    if _looks_weak_secret(secret):
        if not app.config.get("TESTING"):
            raise RuntimeError(
                "SECRET_KEY must be set to a unique random value of at least "
                "32 characters (for example: python -c "
                "\"import secrets; print(secrets.token_urlsafe(48))\")."
            )
        secret = secrets.token_urlsafe(48)
        app.config["SECRET_KEY"] = secret

    jwt_secret = app.config.get("JWT_SECRET_KEY")
    if _looks_weak_secret(jwt_secret) or jwt_secret == secret:
        derived = hmac.new(
            str(secret).encode("utf-8"),
            b"foodx-jwt-signing-key",
            hashlib.sha256,
        ).hexdigest()
        app.config["JWT_SECRET_KEY"] = derived


def _normalize_cors_origins(values):
    """Keep only explicit http(s) origins; reject wildcard and paths."""
    origins = []
    for raw in values or []:
        origin = str(raw).strip().rstrip("/")
        if not origin:
            continue
        if origin == "*":
            continue
        try:
            parsed = urlsplit(origin)
        except ValueError:
            continue
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            continue
        if parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
            continue
        if origin not in origins:
            origins.append(origin)
    return origins


def _configure_cors(app):
    origins = _normalize_cors_origins(app.config.get("CORS_ORIGINS"))
    if not origins:
        return
    CORS(
        app,
        resources={
            r"/api/*": {
                "origins": origins,
                "methods": ["GET", "POST", "PUT", "PATCH", "DELETE"],
                "allow_headers": ["Content-Type", "Authorization", "X-CSRF-TOKEN"],
                "supports_credentials": True,
                "max_age": 600,
            }
        },
    )


def _register_security_headers(app):
    @app.after_request
    def _security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-XSS-Protection", "0")
        response.headers.setdefault(
            "Referrer-Policy", "strict-origin-when-cross-origin"
        )
        response.headers.setdefault(
            "Permissions-Policy",
            "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
        )
        response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        response.headers.setdefault(
            "X-Permitted-Cross-Domain-Policies", "none"
        )
        if response.mimetype == "text/html":
            response.headers.setdefault(
                "Content-Security-Policy", CONTENT_SECURITY_POLICY
            )
        if app.config.get("ENABLE_HSTS") and request.is_secure:
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )
        if request.path.startswith("/api/"):
            if "Cache-Control" not in response.headers:
                response.headers["Cache-Control"] = "no-store"
            response.headers.setdefault("Pragma", "no-cache")
        response.headers.pop("Server", None)
        response.headers.pop("X-Powered-By", None)
        return response


def _register_error_handlers(app):
    @app.errorhandler(413)
    def _payload_too_large(error):
        if request.path.startswith("/api/"):
            return jsonify({
                "ok": False,
                "message": "حجم الملف المرفوع أكبر من المسموح.",
                "code": "FILE_TOO_LARGE",
            }), 413
        return error

    @app.errorhandler(HTTPException)
    def _http_exception(error):
        if request.path.startswith("/api/"):
            status = error.code or 500
            message, code = _API_ERROR_MESSAGES.get(
                status, ("تعذر تنفيذ الطلب.", "HTTP_ERROR")
            )
            return jsonify({"ok": False, "message": message, "code": code}), status
        return error

    @app.errorhandler(Exception)
    def _unhandled_exception(error):
        if isinstance(error, HTTPException):
            return _http_exception(error)
        db.session.rollback()
        app.logger.exception(
            "Unhandled error on %s %s", request.method, request.path
        )
        if request.path.startswith("/api/"):
            return jsonify({
                "ok": False,
                "message": "حدث خطأ غير متوقع. حاول مرة أخرى لاحقاً.",
                "code": "INTERNAL_ERROR",
            }), 500
        return "Internal Server Error", 500


def create_app(config_object=Config):
    """Application factory for the FoodX API."""
    app = Flask(__name__)
    app.config.from_object(config_object)

    # Normalise any string DEBUG value passed by a custom config.
    debug_value = app.config.get("DEBUG", False)
    if isinstance(debug_value, str):
        app.config["DEBUG"] = debug_value.strip().lower() in (
            "1", "true", "yes", "on"
        )

    _harden_secret_config(app)
    app.session_interface = DatabaseSessionInterface()
    if app.config.get("OTP_FAKE_MODE"):
        app.logger.warning(
            "OTP_FAKE_MODE is enabled: OTP codes are returned to clients and "
            "SMTP delivery is skipped. Use only for local development."
        )

    proxy_hops = app.config.get("TRUSTED_PROXY_HOPS", 0)
    if isinstance(proxy_hops, int) and proxy_hops > 0:
        app.wsgi_app = ProxyFix(
            app.wsgi_app,
            x_for=proxy_hops,
            x_proto=proxy_hops,
            x_host=proxy_hops,
            x_port=proxy_hops,
            x_prefix=proxy_hops,
        )

    db.init_app(app)
    jwt.init_app(app)
    _configure_cors(app)
    _register_security_headers(app)
    _register_error_handlers(app)

    # Blueprints
    from .routes.admin import bp as admin_bp
    from .routes.auth import bp as auth_bp
    from .routes.catalog import bp as catalog_bp
    from .routes.main import bp as main_bp
    from .routes.orders import bp as orders_bp
    from .routes.wallet import bp as wallet_bp

    for blueprint in (
        auth_bp,
        catalog_bp,
        main_bp,
        orders_bp,
        wallet_bp,
        admin_bp,
    ):
        app.register_blueprint(blueprint)

    run_schema_migrations(app)

    return app
