"""Unit tests for authentication and OTP helper functions."""
import pytest
from flask import session

from app.routes import auth
from app.services.authentication_service import (
    AuthenticationService,
    LOCKOUT_SECONDS,
    MAX_FAILED_ATTEMPTS,
)
from app.extensions import db
from sqlalchemy import text


class TestMaskEmail:
    @pytest.mark.parametrize("email,expected", [
        ("user@example.com", "u***@example.com"),
        ("a@b.co", "a***@b.co"),
        ("UPPER@Example.COM", "U***@Example.COM"),
        (None, None),
        ("", ""),
        ("not-an-email", "not-an-email"),
    ])
    def test_mask_email(self, email, expected):
        assert auth._mask_email(email) == expected


class TestOtpGeneration:
    def test_new_otp_is_six_digits(self):
        for _ in range(50):
            otp = auth._new_otp()
            assert len(otp) == 6
            assert otp.isdigit()
            assert 100000 <= int(otp) <= 999999

    def test_new_otp_varies(self):
        values = {auth._new_otp() for _ in range(30)}
        assert len(values) > 1


class TestLoginLockout:
    def test_lockout_cycle(self, app):
        with app.app_context():
            clock = [1000.0]
            service = AuthenticationService(clock=lambda: clock[0])
            identity, ip = "user:1", "10.0.0.1"
            assert service.check_lockout(identity, ip).is_locked is False

            for attempt in range(1, MAX_FAILED_ATTEMPTS + 1):
                state = service.record_failure(identity, ip)
                assert state.failed_attempts == attempt
                if attempt < MAX_FAILED_ATTEMPTS:
                    assert state.is_locked is False

            assert state.is_locked is True
            assert service.check_lockout(identity, ip).is_locked is True

            # Still locked one second before expiry.
            clock[0] = 1000.0 + LOCKOUT_SECONDS - 1
            assert service.check_lockout(identity, ip).is_locked is True

            # Once the lockout elapses the entry is cleared.
            clock[0] = 1000.0 + LOCKOUT_SECONDS
            state = service.check_lockout(identity, ip)
            assert state.is_locked is False
            assert state.failed_attempts == 0
            count = db.session.execute(
                text("SELECT COUNT(*) FROM login_attempts")
            ).scalar_one()
            assert count == 0

    def test_record_extends_window_during_lockout(self, app):
        with app.app_context():
            clock = [2000.0]
            service = AuthenticationService(clock=lambda: clock[0])
            identity, ip = "user:2", "10.0.0.2"
            for _ in range(MAX_FAILED_ATTEMPTS):
                state = service.record_failure(identity, ip)
            assert state.locked_until == 2000.0 + LOCKOUT_SECONDS

            clock[0] = 2500.0
            state = service.record_failure(identity, ip)
            assert state.failed_attempts == MAX_FAILED_ATTEMPTS + 1
            assert state.locked_until == 2500.0 + LOCKOUT_SECONDS

    def test_reset_failed_attempts(self, app):
        with app.app_context():
            service = AuthenticationService(clock=lambda: 3000.0)
            identity, ip = "user:3", "1.2.3.4"
            for _ in range(3):
                service.record_failure(identity, ip)
            service.clear_failures(identity, ip)
            assert service.check_lockout(identity, ip).failed_attempts == 0
            # Clearing an unknown entry is a no-op.
            service.clear_failures("user:4", "9.9.9.9")

    def test_stale_failures_restart_at_one(self, app):
        with app.app_context():
            clock = [4000.0]
            service = AuthenticationService(clock=lambda: clock[0])
            identity, ip = "user:5", "10.0.0.5"
            for _ in range(4):
                service.record_failure(identity, ip)

            clock[0] = 4000.0 + LOCKOUT_SECONDS
            state = service.check_lockout(identity, ip)
            assert state.failed_attempts == 0
            state = service.record_failure(identity, ip)
            assert state.failed_attempts == 1
            assert state.is_locked is False

    def test_keys_are_isolated_by_account_and_ip(self, app):
        with app.app_context():
            service = AuthenticationService(clock=lambda: 5000.0)
            for _ in range(MAX_FAILED_ATTEMPTS):
                service.record_failure("user:6", "10.0.0.6")

            assert service.check_lockout("user:6", "10.0.0.6").is_locked is True
            assert service.check_lockout("user:7", "10.0.0.6").is_locked is False
            assert service.check_lockout("user:6", "10.0.0.7").is_locked is False


class TestPendingFlows:
    def test_no_pending(self, app):
        with app.test_request_context():
            assert auth._get_pending_flow() == (None, None)

    def test_signup_only(self, app):
        with app.test_request_context():
            session["pending_signup"] = {"expires_at": 200, "role": "merchant"}
            pending, mode = auth._get_pending_flow()
            assert mode == "signup"
            assert pending["role"] == "merchant"

    def test_login_only(self, app):
        with app.test_request_context():
            session["pending_login"] = {"expires_at": 100, "role": "Admin"}
            pending, mode = auth._get_pending_flow()
            assert mode == "login"
            assert pending["role"] == "Admin"

    def test_both_picks_newest_login(self, app):
        with app.test_request_context():
            session["pending_signup"] = {"expires_at": 100}
            session["pending_login"] = {"expires_at": 200}
            pending, mode = auth._get_pending_flow()
            assert mode == "login"
            assert pending["expires_at"] == 200

    def test_both_picks_newest_signup_on_tie(self, app):
        with app.test_request_context():
            session["pending_signup"] = {"expires_at": 300}
            session["pending_login"] = {"expires_at": 200}
            pending, mode = auth._get_pending_flow()
            assert mode == "signup"
            assert pending["expires_at"] == 300

        with app.test_request_context():
            session["pending_signup"] = {"expires_at": 500}
            session["pending_login"] = {"expires_at": 500}
            _, mode = auth._get_pending_flow()
            assert mode == "signup"

    def test_save_pending(self, app):
        with app.test_request_context():
            auth._save_pending("signup", {"otp_code": "111111"})
            assert session["pending_signup"]["otp_code"] == "111111"
            auth._save_pending("login", {"otp_code": "222222"})
            assert session["pending_login"]["otp_code"] == "222222"


class TestJsonBodyAndOtpResponse:
    def test_json_body(self, app):
        with app.test_request_context(
            "/", method="POST", json={"user_id": "u", "password": "p"}
        ):
            assert auth._json_body() == {"user_id": "u", "password": "p"}

    def test_json_body_list_becomes_empty_dict(self, app):
        with app.test_request_context("/", method="POST", json=[1, 2, 3]):
            assert auth._json_body() == {}

    def test_form_body_is_accepted(self, app):
        with app.test_request_context(
            "/", method="POST", data={"user_id": "u", "password": "p"}
        ):
            assert auth._json_body() == {"user_id": "u", "password": "p"}

    def test_get_client_ip_ignores_forwarded_header(self, app):
        with app.test_request_context(
            "/", headers={"X-Forwarded-For": "203.0.113.5"}
        ):
            assert auth._get_client_ip() == "unknown"

    def test_get_client_ip_uses_peer_address(self, app):
        with app.test_request_context(
            "/",
            headers={"X-Forwarded-For": "203.0.113.5"},
            environ_base={"REMOTE_ADDR": "198.51.100.20"},
        ):
            assert auth._get_client_ip() == "198.51.100.20"

    def test_send_otp_response_console_fallback(self, app):
        with app.app_context():
            response = auth._send_otp_response("login", "user@example.com", "123456")
            payload = response.get_json()
            assert payload["ok"] is True
            assert payload["step"] == "otp"
            assert payload["mode"] == "login"
            assert payload["masked_email"] == "u***@example.com"
            assert "OTP" in payload["message"] or "البريد" in payload["message"]

    def test_send_otp_response_sent_message(self, app, monkeypatch):
        monkeypatch.setattr(auth, "send_otp_email", lambda email, otp: True)
        with app.app_context():
            payload = auth._send_otp_response("signup", "a@b.co", "654321").get_json()
            assert "تم إرسال" in payload["message"]
