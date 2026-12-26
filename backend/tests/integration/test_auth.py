"""Integration tests for authentication, signup, OTP, lockout and sessions."""
import time
from datetime import timedelta

import pytest
from flask_jwt_extended import create_access_token
from sqlalchemy import text

from app import create_app
from app.config import Config
from app.extensions import db
from tests.helpers import PASSWORD, ApiClient, PASSWORD_HASH


def merchant_payload(**overrides):
    payload = {
        "username": "new_merchant",
        "password": "Password123",
        "email": "newmerchant@example.com",
        "phone": "0912345678",
        "detailed_location": "الخرطوم - شارع النيل",
        "national_id": "12345678901",
    }
    payload.update(overrides)
    return payload


def factory_payload(**overrides):
    payload = {
        "username": "new_factory_user",
        "password": "Factory@123",
        "factory_name": "مصنع الاختبار الجديد",
        "email": "newfactory@example.com",
        "phone": "0999999999",
        "location": "بحري - المنطقة الصناعية",
        "shipping_available": "yes",
        "commercial_register": "123456",
    }
    payload.update(overrides)
    return payload


class TestMerchantSignupValidation:
    @pytest.mark.parametrize("overrides,code", [
        ({"username": "abc"}, "INVALID_USERNAME"),
        ({"username": "x" * 31}, "INVALID_USERNAME"),
        ({"password": "short"}, "INVALID_PASSWORD"),
        ({"password": "x" * 33}, "INVALID_PASSWORD"),
        ({"email": "not-an-email"}, "INVALID_EMAIL"),
        ({"email": "missing-domain@"}, "INVALID_EMAIL"),
        ({"phone": "12345"}, "INVALID_PHONE"),
        ({"phone": "abcdefghij"}, "INVALID_PHONE"),
        ({"phone": "1234567890123"}, "INVALID_PHONE"),
        ({"detailed_location": "   "}, "INVALID_LOCATION"),
        ({"national_id": "12345abcde"}, "INVALID_NATIONAL_ID"),
        ({"national_id": "1234567890"}, "INVALID_NATIONAL_ID"),
    ])
    def test_validation_errors(self, client, overrides, code):
        response = client.post(
            "/api/auth/signup/merchant", json=merchant_payload(**overrides)
        )
        assert response.status_code == 400
        assert response.get_json()["code"] == code
        assert client.pending()["signup"] is None

    def test_accepts_form_encoded_payload(self, client):
        response = client.client.post(
            "/api/auth/signup/merchant", data=merchant_payload()
        )
        assert response.status_code == 200
        assert response.get_json()["step"] == "otp"
        assert client.pending()["signup"] is not None

    def test_existing_username_or_email_rejected(self, client, seed_data):
        for overrides in (
            {"username": "test_merchant"},
            {"email": "test_merchant@test.local"},
        ):
            response = client.post(
                "/api/auth/signup/merchant", json=merchant_payload(**overrides)
            )
            assert response.status_code == 409
            assert response.get_json()["code"] == "ACCOUNT_EXISTS"
        assert client.pending()["signup"] is None

    def test_existing_national_id_rejected(self, app, client, seed_data):
        with app.app_context():
            db.session.execute(
                text("UPDATE merchants SET nationa_num = 345678901 WHERE id = :id"),
                {"id": seed_data["users"]["merchant"]},
            )
            db.session.commit()
        response = client.post(
            "/api/auth/signup/merchant",
            json=merchant_payload(national_id="12345678901"),
        )
        assert response.status_code == 409
        assert response.get_json()["code"] == "NATIONAL_ID_EXISTS"


class TestMerchantSignupFlow:
    def test_otp_pending_and_account_creation(self, app, client, seed_data):
        response = client.post(
            "/api/auth/signup/merchant", json=merchant_payload()
        )
        assert response.status_code == 200
        payload = response.get_json()
        assert payload == {
            "ok": True,
            "step": "otp",
            "mode": "signup",
            "masked_email": "n***@example.com",
            "message": payload["message"],
        }

        pending = client.pending()["signup"]
        assert pending["role"] == "merchant"
        assert pending["email"] == "newmerchant@example.com"
        assert pending["attempts"] == 0
        assert len(pending["otp_code"]) == 6
        assert pending["form_data"]["username"] == "new_merchant"

        pending_response = client.get("/api/auth/pending")
        assert pending_response.status_code == 200
        assert pending_response.get_json() == {
            "mode": "signup",
            "masked_email": "n***@example.com",
            "state": "ok",
        }

        wrong = client.post("/api/auth/verify-otp", json={"otp": "000000"})
        assert wrong.status_code == 400
        assert wrong.get_json()["code"] == "INVALID_OTP"
        assert client.pending()["signup"]["attempts"] == 1

        resend = client.post("/api/auth/resend-otp")
        assert resend.status_code == 200
        assert resend.get_json()["ok"] is True
        pending = client.pending()["signup"]
        assert pending["attempts"] == 0

        verified = client.post(
            "/api/auth/verify-otp", json={"otp": pending["otp_code"]}
        )
        assert verified.status_code == 201
        body = verified.get_json()
        assert body["ok"] is True
        assert body["mode"] == "signup"
        assert client.pending()["signup"] is None

        with app.app_context():
            user = db.session.execute(
                text(
                    "SELECT id, username, email, role, phone FROM users "
                    "WHERE username = 'new_merchant'"
                )
            ).mappings().one()
            assert user["email"] == "newmerchant@example.com"
            assert user["role"] == "merchant"
            assert user["phone"] == "0912345678"

            merchant = db.session.execute(
                text(
                    "SELECT shipping_address, nationa_num FROM merchants "
                    "WHERE id = :id"
                ),
                {"id": user["id"]},
            ).mappings().one()
            assert merchant["shipping_address"] == "الخرطوم - شارع النيل"
            assert merchant["nationa_num"] == 345678901

            wallets = db.session.execute(
                text("SELECT balance, frozen_balance FROM wallets WHERE user_id = :id"),
                {"id": user["id"]},
            ).mappings().all()
            assert len(wallets) == 1
            assert float(wallets[0]["balance"]) == 0.0
            assert float(wallets[0]["frozen_balance"]) == 0.0

        # The new account can log in with the password it signed up with.
        login_client = ApiClient(app)
        user = login_client.login("new_merchant", "Password123")
        assert user["role"] == "merchant"

    def test_no_pending_after_verification(self, client, seed_data):
        response = client.post(
            "/api/auth/signup/merchant", json=merchant_payload()
        )
        assert response.status_code == 200
        otp = client.pending()["signup"]["otp_code"]
        assert client.post(
            "/api/auth/verify-otp", json={"otp": otp}
        ).status_code == 201

        assert client.get("/api/auth/pending").get_json() is None
        assert client.post(
            "/api/auth/resend-otp"
        ).get_json()["code"] == "NO_PENDING"
        assert client.post(
            "/api/auth/verify-otp", json={"otp": otp}
        ).get_json()["code"] == "NO_PENDING"

    def test_duplicate_created_at_verification(self, app, client, seed_data):
        response = client.post(
            "/api/auth/signup/merchant", json=merchant_payload()
        )
        assert response.status_code == 200
        otp = client.pending()["signup"]["otp_code"]
        with app.app_context():
            db.session.execute(
                text(
                    "INSERT INTO users (username, email, password, role) "
                    "VALUES ('new_merchant', 'other@test.local', :p, 'merchant')"
                ),
                {"p": PASSWORD_HASH},
            )
            db.session.commit()
        verified = client.post("/api/auth/verify-otp", json={"otp": otp})
        assert verified.status_code == 409
        assert verified.get_json()["code"] == "DUPLICATE_ACCOUNT"
        assert client.pending()["signup"] is None


class TestOtpPendingStates:
    def test_expired_and_blocked_states(self, client, seed_data):
        response = client.post(
            "/api/auth/signup/merchant", json=merchant_payload()
        )
        assert response.status_code == 200
        pending = client.pending()["signup"]

        pending["expires_at"] = time.time() - 5
        client.set_pending("pending_signup", pending)
        assert client.get("/api/auth/pending").get_json()["state"] == "expired"
        expired = client.post(
            "/api/auth/verify-otp", json={"otp": pending["otp_code"]}
        )
        assert expired.status_code == 400
        assert expired.get_json()["code"] == "OTP_EXPIRED"

        pending["expires_at"] = time.time() + 600
        pending["attempts"] = 5
        client.set_pending("pending_signup", pending)
        assert client.get("/api/auth/pending").get_json()["state"] == "blocked"
        blocked = client.post(
            "/api/auth/verify-otp", json={"otp": pending["otp_code"]}
        )
        assert blocked.status_code == 429
        assert blocked.get_json()["code"] == "OTP_BLOCKED"

    def test_five_wrong_attempts_block_until_resend(self, client, seed_data):
        assert client.post(
            "/api/auth/signup/merchant", json=merchant_payload()
        ).status_code == 200
        for _ in range(4):
            wrong = client.post("/api/auth/verify-otp", json={"otp": "000000"})
            assert wrong.status_code == 400
            assert wrong.get_json()["code"] == "INVALID_OTP"
        fifth = client.post("/api/auth/verify-otp", json={"otp": "000000"})
        assert fifth.status_code == 429
        assert fifth.get_json()["code"] == "OTP_BLOCKED"
        pending = client.pending()["signup"]
        assert pending["attempts"] == 5

        # Even the correct code is blocked until a new code is requested.
        correct = client.post(
            "/api/auth/verify-otp", json={"otp": pending["otp_code"]}
        )
        assert correct.status_code == 429
        assert correct.get_json()["code"] == "OTP_BLOCKED"

        resend = client.post("/api/auth/resend-otp")
        assert resend.status_code == 200
        pending = client.pending()["signup"]
        assert pending["attempts"] == 0
        assert pending["expires_at"] > time.time()
        ok = client.post(
            "/api/auth/verify-otp", json={"otp": pending["otp_code"]}
        )
        assert ok.status_code == 201

    def test_no_pending_endpoints(self, client):
        assert client.get("/api/auth/pending").get_json() is None
        response = client.post("/api/auth/verify-otp", json={"otp": "123456"})
        assert response.status_code == 400
        assert response.get_json()["code"] == "NO_PENDING"
        response = client.post("/api/auth/resend-otp")
        assert response.status_code == 400
        assert response.get_json()["code"] == "NO_PENDING"


class TestFactorySignup:
    @pytest.mark.parametrize("overrides,code", [
        ({"username": "short"}, "INVALID_USERNAME"),
        ({"username": "x" * 31}, "INVALID_USERNAME"),
        ({"password": "short"}, "INVALID_PASSWORD"),
        ({"password": "x" * 26}, "INVALID_PASSWORD"),
        ({"password": "Pass 1234"}, "INVALID_PASSWORD"),
        ({"factory_name": "a"}, "INVALID_FACTORY_NAME"),
        ({"factory_name": "x" * 51}, "INVALID_FACTORY_NAME"),
        ({"email": "bad-email"}, "INVALID_EMAIL"),
        ({"phone": "123"}, "INVALID_PHONE"),
        ({"location": ""}, "INVALID_LOCATION"),
        ({"shipping_available": "maybe"}, "INVALID_SHIPPING"),
        ({"commercial_register": "abc123"}, "INVALID_COMMERCIAL_REGISTER"),
    ])
    def test_validation_errors(self, client, overrides, code):
        response = client.post(
            "/api/auth/signup/factory", json=factory_payload(**overrides)
        )
        assert response.status_code == 400
        assert response.get_json()["code"] == code
        assert client.pending()["signup"] is None

    def test_existing_account_rejected(self, client, seed_data):
        for overrides in (
            {"username": "test_factory_one"},
            {"email": "test_factory_one@test.local"},
        ):
            response = client.post(
                "/api/auth/signup/factory", json=factory_payload(**overrides)
            )
            assert response.status_code == 409
            assert response.get_json()["code"] == "ACCOUNT_EXISTS"

    @pytest.mark.parametrize("shipping,expected_cars", [
        ("yes", True),
        ("no", False),
    ])
    def test_factory_signup_creates_manufacturer_and_wallet(
        self, app, client, seed_data, shipping, expected_cars
    ):
        response = client.post(
            "/api/auth/signup/factory",
            json=factory_payload(shipping_available=shipping),
        )
        assert response.status_code == 200
        body = response.get_json()
        assert body["step"] == "otp"
        assert body["mode"] == "signup"
        assert body["masked_email"] == "n***@example.com"

        pending = client.pending()["signup"]
        assert pending["role"] == "Manufacturer"
        assert pending["form_data"]["shipping_available"] == shipping

        verified = client.post(
            "/api/auth/verify-otp", json={"otp": pending["otp_code"]}
        )
        assert verified.status_code == 201
        assert verified.get_json()["mode"] == "signup"

        with app.app_context():
            user = db.session.execute(
                text(
                    "SELECT id, username, email, role, phone FROM users "
                    "WHERE username = 'new_factory_user'"
                )
            ).mappings().one()
            assert user["role"] == "Manufacturer"
            assert user["email"] == "newfactory@example.com"
            assert user["phone"] == "0999999999"

            manufacturer = db.session.execute(
                text(
                    "SELECT factory_name, commercial_register, address, have_cars "
                    "FROM manufacturers WHERE id = :id"
                ),
                {"id": user["id"]},
            ).mappings().one()
            assert manufacturer["factory_name"] == "مصنع الاختبار الجديد"
            assert manufacturer["commercial_register"] == "123456"
            assert manufacturer["address"] == "بحري - المنطقة الصناعية"
            assert bool(manufacturer["have_cars"]) is expected_cars

            wallets = db.session.execute(
                text("SELECT balance FROM wallets WHERE user_id = :id"),
                {"id": user["id"]},
            ).mappings().all()
            assert len(wallets) == 1
            assert float(wallets[0]["balance"]) == 0.0

        login_client = ApiClient(app)
        logged_in = login_client.login("new_factory_user", "Factory@123")
        assert logged_in["role"] == "Manufacturer"
        me = login_client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.get_json()["user"]["role"] == "Manufacturer"


class TestLogin:
    def test_missing_credentials(self, client):
        for payload in ({}, {"user_id": "test_merchant"}, {"password": PASSWORD}, {
            "user_id": "  ", "password": PASSWORD
        }):
            response = client.post("/api/auth/login", json=payload)
            assert response.status_code == 400
            assert response.get_json()["code"] == "INVALID_INPUT"

    def test_invalid_credentials(self, client, seed_data):
        response = client.post(
            "/api/auth/login",
            json={"user_id": "test_merchant", "password": "wrong-password"},
        )
        assert response.status_code == 401
        assert response.get_json()["code"] == "INVALID_CREDENTIALS"
        assert client.pending()["login"] is None

        response = client.post(
            "/api/auth/login",
            json={"user_id": "does-not-exist", "password": PASSWORD},
        )
        assert response.status_code == 401
        assert response.get_json()["code"] == "INVALID_CREDENTIALS"

    def test_login_pending_by_username_email_and_form(self, client, seed_data):
        response = client.post("/api/auth/login", json={
            "user_id": "test_merchant", "password": PASSWORD
        })
        assert response.status_code == 200
        payload = response.get_json()
        assert payload["ok"] is True
        assert payload["step"] == "otp"
        assert payload["mode"] == "login"
        assert payload["masked_email"] == "t***@test.local"
        pending = client.pending()["login"]
        assert pending["user_id"] == seed_data["users"]["merchant"]
        assert pending["role"] == "merchant"
        assert pending["attempts"] == 0
        assert len(pending["otp_code"]) == 6

        # Logging in with an email address and the `username` alias works.
        response = client.post("/api/auth/login", json={
            "username": "test_merchant@test.local", "password": PASSWORD
        })
        assert response.status_code == 200
        assert client.pending()["login"]["user_id"] == seed_data["users"]["merchant"]

        # Form-encoded login is accepted too.
        response = client.post("/api/auth/login", data={
            "user_id": "test_factory_one", "password": PASSWORD
        })
        assert response.status_code == 200
        assert client.pending()["login"]["role"] == "Manufacturer"

    def test_login_alias_uses_the_same_account_lockout(self, client, seed_data):
        for _ in range(4):
            response = client.post(
                "/api/auth/login",
                json={"user_id": "test_merchant", "password": "wrong"},
            )
            assert response.status_code == 401
        fifth = client.post(
            "/api/auth/login",
            json={"user_id": "test_merchant@test.local", "password": "wrong"},
        )
        assert fifth.status_code == 401
        assert "5 محاولات" in fifth.get_json()["message"]

        locked = client.post(
            "/api/auth/login",
            json={"user_id": "test_merchant", "password": PASSWORD},
        )
        assert locked.status_code == 429
        assert locked.get_json()["code"] == "LOCKED_OUT"

    def test_login_fails_closed_when_lockout_store_is_unavailable(
        self, app, client, seed_data
    ):
        with app.app_context():
            db.session.execute(text("DROP TABLE login_attempts"))
            db.session.commit()
        response = client.post(
            "/api/auth/login",
            json={"user_id": "test_merchant", "password": PASSWORD},
        )
        assert response.status_code == 503
        assert response.get_json()["code"] == "AUTH_UNAVAILABLE"
        assert client.pending()["login"] is None

    def test_login_replaces_pending_signup(self, client, seed_data):
        assert client.post(
            "/api/auth/signup/merchant", json=merchant_payload()
        ).status_code == 200
        assert client.pending()["signup"] is not None
        response = client.post(
            "/api/auth/login",
            json={"user_id": "test_merchant", "password": PASSWORD},
        )
        assert response.status_code == 200
        assert client.pending()["signup"] is None
        assert client.pending()["login"] is not None

    def test_otp_login_cookies_me_and_logout(self, client, seed_data):
        response = client.client.post(
            "/api/auth/login",
            json={"user_id": "test_merchant", "password": PASSWORD},
        )
        assert response.status_code == 200
        pending = client.pending()["login"]

        # No JWT yet: me is unauthorized.
        before = client.get("/api/auth/me")
        assert before.status_code == 401
        assert before.is_json

        wrong = client.post("/api/auth/verify-otp", json={"otp": "000000"})
        assert wrong.status_code == 400
        assert wrong.get_json()["code"] == "INVALID_OTP"
        assert client.pending()["login"]["attempts"] == 1

        verified = client.post(
            "/api/auth/verify-otp", json={"otp": pending["otp_code"]}
        )
        assert verified.status_code == 200
        body = verified.get_json()
        assert body["ok"] is True
        assert body["mode"] == "login"
        assert body["user"] == {
            "id": seed_data["users"]["merchant"],
            "username": "test_merchant",
            "email": "test_merchant@test.local",
            "role": "merchant",
        }
        assert client.pending()["login"] is None
        assert client.client.get_cookie("access_token_cookie") is not None
        assert client.client.get_cookie("csrf_access_token") is not None

        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.get_json() == {
            "ok": True,
            "user": {
                "id": seed_data["users"]["merchant"],
                "username": "test_merchant",
                "email": "test_merchant@test.local",
                "role": "merchant",
                "phone": "0912345678",
            },
        }

        # A cookie-authenticated state-changing/unsafe request still needs CSRF
        # when the JWT is read from cookies; GET /me only requires the token.
        logout = client.post("/api/auth/logout")
        assert logout.status_code == 200
        assert logout.get_json()["ok"] is True
        assert client.pending()["login"] is None
        assert client.client.get_cookie("access_token_cookie") is None

        after = client.get("/api/auth/me")
        assert after.status_code == 401
        assert after.is_json
        assert client.post(
            "/api/auth/verify-otp", json={"otp": pending["otp_code"]}
        ).get_json()["code"] == "NO_PENDING"

    def test_logout_without_session_is_safe(self, client):
        response = client.post("/api/auth/logout")
        assert response.status_code == 200
        assert response.get_json()["ok"] is True

    def test_lockout_after_five_failures(self, app, client, seed_data):
        ip = "127.0.0.1"
        headers = {"X-Forwarded-For": "198.51.100.10"}
        for attempt in range(1, 6):
            response = client.post(
                "/api/auth/login",
                json={"user_id": "test_merchant", "password": "wrong"},
                headers=headers,
            )
            assert response.status_code == 401
            assert response.get_json()["code"] == "INVALID_CREDENTIALS"
            if attempt < 5:
                assert str(5 - attempt) in response.get_json()["message"]

        with app.app_context():
            rows = db.session.execute(
                text(
                    "SELECT account_hash, ip_hash, failed_count, locked_until "
                    "FROM login_attempts"
                )
            ).mappings().all()
            assert len(rows) == 1
            assert rows[0]["failed_count"] == 5
            assert rows[0]["locked_until"] is not None
            assert len(rows[0]["account_hash"]) == 64
            assert len(rows[0]["ip_hash"]) == 64
            assert "127.0.0.1" not in rows[0]["ip_hash"]
            db.session.rollback()

        # A spoofed X-Forwarded-For header cannot bypass the peer lockout.
        locked = client.post(
            "/api/auth/login",
            json={"user_id": "test_merchant", "password": PASSWORD},
            headers={"X-Forwarded-For": "198.51.100.99"},
        )
        assert locked.status_code == 429
        assert locked.get_json()["code"] == "LOCKED_OUT"
        assert client.pending()["login"] is None

        # A different account behind the same shared IP is not locked out.
        same_ip_other_account = client.post(
            "/api/auth/login",
            json={"user_id": "test_merchant2", "password": PASSWORD},
        )
        assert same_ip_other_account.status_code == 200
        assert client.pending()["login"]["username"] == "test_merchant2"

        # Another direct peer is unaffected.
        other_ip = client.post(
            "/api/auth/login",
            json={"user_id": "test_merchant", "password": PASSWORD},
            environ_base={"REMOTE_ADDR": "198.51.100.11"},
        )
        assert other_ip.status_code == 200

        # After the lockout window the peer can log in again.
        with app.app_context():
            db.session.execute(
                text("UPDATE login_attempts SET locked_until = 0")
            )
            db.session.commit()
        unlocked = client.post(
            "/api/auth/login",
            json={"user_id": "test_merchant", "password": PASSWORD},
        )
        assert unlocked.status_code == 200
        with app.app_context():
            count = db.session.execute(
                text("SELECT COUNT(*) FROM login_attempts")
            ).scalar_one()
            assert count == 0

    def test_lockout_is_shared_across_app_instances(self, app, client, seed_data):
        """Another worker/restarted process sees the same database lockout."""
        for _ in range(5):
            response = client.post(
                "/api/auth/login",
                json={"user_id": "test_merchant", "password": "wrong"},
            )
            assert response.status_code == 401

        class SharedConfig(Config):
            pass

        for key, value in app.config.items():
            if key.isupper():
                setattr(SharedConfig, key, value)

        second_app = create_app(SharedConfig)
        try:
            second_client = ApiClient(second_app)
            locked = second_client.post(
                "/api/auth/login",
                json={"user_id": "test_merchant", "password": PASSWORD},
            )
            assert locked.status_code == 429
            assert locked.get_json()["code"] == "LOCKED_OUT"
        finally:
            with second_app.app_context():
                db.session.remove()
                db.engine.dispose()


class TestMeTokenErrors:
    def test_unauthorized_and_invalid_token(self, client):
        missing = client.get("/api/auth/me")
        assert missing.status_code == 401
        assert missing.get_json()["ok"] is False
        assert missing.get_json()["message"] == "Authentication required"

        invalid = client.get(
            "/api/auth/me", headers={"Authorization": "Bearer not-a-jwt"}
        )
        assert invalid.status_code == 401
        assert invalid.get_json()["message"] == "Invalid token"

    def test_expired_token(self, app, client):
        with app.app_context():
            token = create_access_token(
                identity="1", expires_delta=timedelta(seconds=-5)
            )
        response = client.get(
            "/api/auth/me", headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 401
        assert response.get_json()["message"] == "Token has expired"

    def test_invalid_identity_type(self, app, client):
        with app.app_context():
            token = create_access_token(identity="not-an-int")
        response = client.get(
            "/api/auth/me", headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 401
        assert response.get_json()["message"] == "invalid token identity"

    def test_missing_user(self, app, client):
        with app.app_context():
            token = create_access_token(identity="999999")
        response = client.get(
            "/api/auth/me", headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 404
        assert response.get_json()["message"] == "user not found"

    def test_bearer_token_authenticates_me(self, app, client, seed_data):
        with app.app_context():
            token = create_access_token(identity=str(seed_data["users"]["admin"]))
        response = client.get(
            "/api/auth/me", headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 200
        user = response.get_json()["user"]
        assert user["username"] == "test_admin"
        assert user["role"] == "Admin"
