"""Integration tests for OWASP-oriented security hardening."""
from io import BytesIO

import pytest
from flask_jwt_extended import create_access_token
from itsdangerous import URLSafeSerializer
from sqlalchemy import text

from app import create_app
from app.config import Config
from app.extensions import db
from app.services.authentication_service import authentication_service
from app.sessions import _session_hash
from tests.helpers import JPEG_BYTES, PASSWORD, ApiClient, seed_base


def _build_app(tmp_path, index, **overrides):
    db_path = tmp_path / f"security_test_{index}.db"
    attrs = {
        "TESTING": True,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_path.as_posix()}",
        "SECRET_KEY": "foodx-test-secret-key-0123456789abcdef",
        "JWT_SECRET_KEY": "foodx-test-jwt-secret-key-0123456789abcdef",
        "JWT_COOKIE_SECURE": False,
        "SESSION_COOKIE_SECURE": False,
        "MAIL_SERVER": "",
        "MAIL_USERNAME": "",
        "MAIL_PASSWORD": "",
        "ALLOW_CONSOLE_OTP": False,
        "OTP_FAKE_MODE": False,
        "CORS_ORIGINS": [],
        **overrides,
    }

    class SecurityTestConfig(Config):
        pass

    for key, value in attrs.items():
        setattr(SecurityTestConfig, key, value)
    return create_app(SecurityTestConfig)


@pytest.fixture
def custom_app_factory(tmp_path):
    created = []

    def make(**overrides):
        application = _build_app(tmp_path, len(created), **overrides)
        created.append(application)
        return application

    yield make
    for application in created:
        with application.app_context():
            db.session.remove()
            db.engine.dispose()


def _merchant_payload(**overrides):
    payload = {
        "username": "sec_merchant",
        "password": "Password123",
        "email": "secmerchant@example.com",
        "phone": "0912345678",
        "detailed_location": "الخرطوم",
        "national_id": "12345678901",
    }
    payload.update(overrides)
    return payload


class TestSecurityHeaders:
    def test_api_response_security_headers(self, client):
        response = client.get("/api/auth/pending")
        assert response.status_code == 200
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["X-Frame-Options"] == "DENY"
        assert response.headers["X-XSS-Protection"] == "0"
        assert response.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
        assert "camera=()" in response.headers["Permissions-Policy"]
        assert response.headers["Cross-Origin-Opener-Policy"] == "same-origin"
        assert response.headers["Cross-Origin-Resource-Policy"] == "same-origin"
        assert response.headers["X-Permitted-Cross-Domain-Policies"] == "none"
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["Pragma"] == "no-cache"
        assert "Server" not in response.headers
        assert "X-Powered-By" not in response.headers

    def test_spa_html_has_restrictive_csp(self, app, tmp_path):
        react_dir = tmp_path / "react"
        react_dir.mkdir()
        (react_dir / "main.js").write_text("console.log('foodx');", encoding="utf-8")
        (react_dir / "index.css").write_text("body{}", encoding="utf-8")
        original = app.static_folder
        app.static_folder = str(tmp_path)
        try:
            response = app.test_client().get("/app/")
        finally:
            app.static_folder = original
        assert response.status_code == 200
        csp = response.headers["Content-Security-Policy"]
        assert "default-src 'self'" in csp
        assert "script-src 'self'" in csp
        assert "object-src 'none'" in csp
        assert "frame-ancestors 'none'" in csp
        assert "unsafe-eval" not in csp
        assert "unsafe-inline" not in csp.split("script-src", 1)[1].split(";", 1)[0]

    def test_hsts_only_with_enabled_flag_and_https(self, app):
        client = app.test_client()
        original = app.config["ENABLE_HSTS"]
        try:
            app.config["ENABLE_HSTS"] = True
            secure = client.get("/health", base_url="https://localhost")
            assert "Strict-Transport-Security" in secure.headers
            plain = client.get("/health", base_url="http://localhost")
            assert "Strict-Transport-Security" not in plain.headers
        finally:
            app.config["ENABLE_HSTS"] = original

    def test_secure_cookie_flags_when_configured(self, custom_app_factory):
        app = custom_app_factory(
            SESSION_COOKIE_SECURE=True,
            JWT_COOKIE_SECURE=True,
        )
        client = ApiClient(app)
        response = client.post(
            "/api/auth/signup/merchant",
            json=_merchant_payload(),
            base_url="https://localhost",
        )
        assert response.status_code == 200
        set_cookie = response.headers["Set-Cookie"]
        assert "HttpOnly" in set_cookie
        assert "SameSite=Lax" in set_cookie
        assert "Path=/" in set_cookie
        assert "Secure" in set_cookie


class TestCorsConfiguration:
    def test_allowlisted_origin_only(self, custom_app_factory):
        app = custom_app_factory(
            CORS_ORIGINS=[
                "https://app.example",
                "*",
                "https://bad.example/path",
            ]
        )
        client = app.test_client()
        allowed = client.get(
            "/api/auth/pending", headers={"Origin": "https://app.example"}
        )
        assert allowed.headers.get("Access-Control-Allow-Origin") == "https://app.example"
        assert allowed.headers.get("Access-Control-Allow-Credentials") == "true"

        denied = client.get(
            "/api/auth/pending", headers={"Origin": "https://evil.example"}
        )
        assert "Access-Control-Allow-Origin" not in denied.headers

    def test_wildcard_origin_is_rejected(self, custom_app_factory):
        app = custom_app_factory(CORS_ORIGINS=["*"])
        response = app.test_client().get(
            "/api/auth/pending", headers={"Origin": "https://evil.example"}
        )
        assert "Access-Control-Allow-Origin" not in response.headers


class TestProxyTrust:
    def test_untrusted_forwarded_for_is_ignored(self, app, client, seed_data):
        response = client.post(
            "/api/auth/login",
            json={"user_id": "test_merchant", "password": "wrong"},
            headers={"X-Forwarded-For": "203.0.113.70"},
        )
        assert response.status_code == 401
        identity = f"user:{seed_data['users']['merchant']}"
        with app.app_context():
            assert authentication_service.check_lockout(
                identity, "203.0.113.70"
            ).failed_attempts == 0
            assert authentication_service.check_lockout(
                identity, "127.0.0.1"
            ).failed_attempts == 1

    def test_trusted_proxy_hops_honour_forwarded_for(self, custom_app_factory):
        app = custom_app_factory(TRUSTED_PROXY_HOPS=1)
        seed_data = seed_base(app)
        client = ApiClient(app)
        response = client.post(
            "/api/auth/login",
            json={"user_id": "test_merchant", "password": "wrong"},
            headers={"X-Forwarded-For": "203.0.113.50"},
        )
        assert response.status_code == 401
        identity = f"user:{seed_data['users']['merchant']}"
        with app.app_context():
            assert authentication_service.check_lockout(
                identity, "203.0.113.50"
            ).failed_attempts == 1
            assert authentication_service.check_lockout(
                identity, "127.0.0.1"
            ).failed_attempts == 0


class TestCsrfAndLogoutRevocation:
    def test_cookie_logout_requires_csrf_header(self, app, seed_data):
        client = ApiClient(app)
        client.login("test_merchant")
        raw_token = client.client.get_cookie("access_token_cookie").value

        # Bypass the helper's automatic CSRF header.
        missing = client.client.post("/api/auth/logout")
        assert missing.status_code == 401
        assert missing.get_json()["code"] == "CSRF_ERROR"
        assert client.get("/api/auth/me").status_code == 200

        logout = client.post("/api/auth/logout")
        assert logout.status_code == 200
        assert client.client.get_cookie("access_token_cookie") is None

        # The signed-out token is revoked, even if replayed directly.
        replay = client.client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {raw_token}"},
        )
        assert replay.status_code == 401
        assert replay.get_json()["message"] == "Token has been revoked"
        with app.app_context():
            count = db.session.execute(
                text("SELECT COUNT(*) FROM revoked_tokens")
            ).scalar_one()
            assert count == 1

    def test_bearer_logout_revokes_without_csrf(self, app, seed_data):
        with app.app_context():
            token = create_access_token(identity=str(seed_data["users"]["merchant"]))
        client = app.test_client()
        response = client.post(
            "/api/auth/logout",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 200
        replay = client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert replay.status_code == 401
        assert replay.get_json()["message"] == "Token has been revoked"


class TestServerSideSessions:
    def test_cookie_is_opaque_and_otp_stays_in_database(self, app, client):
        response = client.post(
            "/api/auth/signup/merchant", json=_merchant_payload()
        )
        assert response.status_code == 200
        pending = client.pending()["signup"]
        cookie = client.client.get_cookie("foodx_session").value
        assert pending["otp_code"] not in cookie
        assert "pending_signup" not in cookie
        assert "hashed_password" not in cookie
        assert "secmerchant@example.com" not in cookie

        serializer = URLSafeSerializer(
            app.config["SECRET_KEY"], salt="foodx-server-session"
        )
        session_id = serializer.loads(cookie)
        session_hash = _session_hash(session_id)
        with app.app_context():
            row = db.session.execute(
                text(
                    "SELECT data FROM server_sessions WHERE session_hash = :h"
                ),
                {"h": session_hash},
            ).scalar_one()
            assert pending["otp_code"] in row

        verified = client.post(
            "/api/auth/verify-otp", json={"otp": pending["otp_code"]}
        )
        assert verified.status_code == 201
        with app.app_context():
            assert db.session.execute(
                text("SELECT COUNT(*) FROM server_sessions")
            ).scalar_one() == 0

        # Replaying the pre-verification cookie cannot restore pending state.
        replay = app.test_client()
        replay.set_cookie("foodx_session", cookie)
        assert replay.get("/api/auth/pending").get_json() is None

    def test_expired_server_session_is_rejected_and_deleted(self, app, client):
        client.post("/api/auth/signup/merchant", json=_merchant_payload())
        cookie = client.client.get_cookie("foodx_session").value
        serializer = URLSafeSerializer(
            app.config["SECRET_KEY"], salt="foodx-server-session"
        )
        session_hash = _session_hash(serializer.loads(cookie))
        with app.app_context():
            db.session.execute(
                text(
                    "UPDATE server_sessions SET expires_at = :past "
                    "WHERE session_hash = :h"
                ),
                {"past": "2000-01-01 00:00:00", "h": session_hash},
            )
            db.session.commit()

        response = client.get("/api/auth/pending")
        assert response.get_json() is None
        with app.app_context():
            assert db.session.execute(
                text("SELECT COUNT(*) FROM server_sessions")
            ).scalar_one() == 0


class TestOtpHardening:
    def test_resend_limit(self, client, seed_data):
        assert client.post(
            "/api/auth/signup/merchant", json=_merchant_payload()
        ).status_code == 200
        for _ in range(5):
            resend = client.post("/api/auth/resend-otp")
            assert resend.status_code == 200
        blocked = client.post("/api/auth/resend-otp")
        assert blocked.status_code == 429
        assert blocked.get_json()["code"] == "OTP_RESEND_LIMIT"
        assert client.pending()["signup"]["resend_count"] == 5

    def test_fake_otp_mode_returns_demo_code_without_smtp(self, custom_app_factory):
        app = custom_app_factory(OTP_FAKE_MODE=True)
        seed_base(app)
        client = ApiClient(app)
        response = client.post(
            "/api/auth/login",
            json={"user_id": "test_merchant", "password": PASSWORD},
        )
        assert response.status_code == 200
        body = response.get_json()
        pending = client.pending()["login"]
        assert body["demo_code"] == pending["otp_code"]
        assert "وضع التجربة" in body["message"]

        pending_response = client.get("/api/auth/pending").get_json()
        assert pending_response["demo_code"] == pending["otp_code"]

        resend = client.post("/api/auth/resend-otp")
        assert resend.status_code == 200
        new_code = resend.get_json()["demo_code"]
        assert new_code == client.pending()["login"]["otp_code"]

        wrong = client.post("/api/auth/verify-otp", json={"otp": "000000"})
        assert wrong.status_code == 400
        verified = client.post(
            "/api/auth/verify-otp", json={"otp": new_code}
        )
        assert verified.status_code == 200
        assert verified.get_json()["mode"] == "login"


class TestMediaHardening:
    def test_product_image_mime_and_filename_sanitised(self, app, client, seed_data):
        with app.app_context():
            image_id = db.session.execute(
                text(
                    "INSERT INTO product_images "
                    "(product_id, image_url, alt_text, sort_order, is_primary, "
                    " image_data, mime_type, file_name, size_bytes, updated_at) "
                    "VALUES (:pid, NULL, 'evil', 1, false, :data, 'text/html', "
                    "        :name, :size, CURRENT_TIMESTAMP) RETURNING id"
                ),
                {
                    "pid": seed_data["products"]["p1"],
                    "data": b"<html><script>alert(1)</script></html>",
                    "name": "../../evil\r\nx.html",
                    "size": 37,
                },
            ).scalar_one()
            db.session.commit()
        response = client.get(f"/api/product-images/{image_id}")
        assert response.status_code == 200
        assert response.mimetype == "application/octet-stream"
        disposition = response.headers["Content-Disposition"]
        assert "\r" not in disposition
        assert "\n" not in disposition
        assert "evilx.html" in disposition

    def test_dangerous_legacy_image_url_is_rejected(self, app, client, seed_data):
        with app.app_context():
            image_id = db.session.execute(
                text(
                    "INSERT INTO product_images "
                    "(product_id, image_url, is_primary, sort_order) "
                    "VALUES (:pid, 'javascript:alert(1)', false, 0) RETURNING id"
                ),
                {"pid": seed_data["products"]["p2"]},
            ).scalar_one()
            db.session.commit()
        response = client.get(f"/api/product-images/{image_id}")
        assert response.status_code == 404
        catalog = {p["id"]: p for p in client.get("/api/catalog").get_json()}
        assert catalog[seed_data["products"]["p2"]]["image_url"] is None

    def test_site_asset_mime_and_filename_sanitised(self, app, client, seed_data):
        with app.app_context():
            db.session.execute(
                text(
                    "INSERT INTO site_assets "
                    "(asset_key, file_name, mime_type, size_bytes, data) "
                    "VALUES ('evil', :name, 'text/html', :size, :data)"
                ),
                {
                    "name": "../../banner\r\nx.html",
                    "size": 7,
                    "data": b"<b>x</b>",
                },
            )
            db.session.commit()
        response = client.get("/api/site-assets/evil")
        assert response.status_code == 200
        assert response.mimetype == "application/octet-stream"
        disposition = response.headers["Content-Disposition"]
        assert "\r" not in disposition and "\n" not in disposition
        assert "bannerx.html" in disposition

    def test_receipt_mime_filename_and_legacy_url_sanitised(
        self, app, merchant, seed_data
    ):
        merchant_id = seed_data["users"]["merchant"]
        with app.app_context():
            html_id = db.session.execute(
                text(
                    "INSERT INTO topup_requests "
                    "(user_id, amount, reference, receipt_name, receipt_data, "
                    " receipt_mime, receipt_size, status) "
                    "VALUES (:uid, 100, 'SEC-HTML', :name, :data, 'text/html', "
                    "        :size, 'pending') RETURNING id"
                ),
                {
                    "uid": merchant_id,
                    "name": "../../receipt\r\nx.html",
                    "data": b"<html>receipt</html>",
                    "size": 21,
                },
            ).scalar_one()
            legacy_id = db.session.execute(
                text(
                    "INSERT INTO topup_requests "
                    "(user_id, amount, reference, receipt_url, receipt_name) "
                    "VALUES (:uid, 100, 'SEC-LEGACY', 'javascript:alert(1)', 'x.pdf') "
                    "RETURNING id"
                ),
                {"uid": merchant_id},
            ).scalar_one()
            db.session.commit()

        served = merchant.get(f"/api/receipts/{html_id}")
        assert served.status_code == 200
        assert served.mimetype == "application/octet-stream"
        assert served.headers["Cache-Control"] == "private, no-store"
        disposition = served.headers["Content-Disposition"]
        assert "\r" not in disposition and "\n" not in disposition
        assert "receiptx.html" in disposition

        rejected = merchant.get(f"/api/receipts/{legacy_id}")
        assert rejected.status_code == 404
        listed = {
            item["id"]: item for item in merchant.get("/api/wallet/topups").get_json()
        }
        assert listed[legacy_id]["receipt_url"] is None


class TestApiErrorHandlers:
    def test_not_found_and_method_not_allowed_are_json(self, client):
        missing = client.get("/api/does-not-exist")
        assert missing.status_code == 404
        assert missing.get_json() == {
            "ok": False,
            "message": "المسار المطلوب غير موجود.",
            "code": "NOT_FOUND",
        }
        method = client.put("/api/catalog")
        assert method.status_code == 405
        assert method.get_json()["code"] == "METHOD_NOT_ALLOWED"

    def test_unhandled_error_returns_generic_json(self, custom_app_factory):
        app = custom_app_factory()

        @app.route("/api/_boom")
        def boom():
            raise RuntimeError("sensitive internal detail")

        response = app.test_client().get("/api/_boom")
        assert response.status_code == 500
        body = response.get_json()
        assert body["code"] == "INTERNAL_ERROR"
        assert "sensitive internal detail" not in body["message"]
