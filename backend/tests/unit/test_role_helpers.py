"""Unit tests for current-user lookup and role guards."""
from flask_jwt_extended import create_access_token, verify_jwt_in_request

from app.routes.api_common import current_user, require_role


def _auth_header(app, identity):
    with app.app_context():
        token = create_access_token(identity=str(identity))
    return {"Authorization": f"Bearer {token}"}


def test_current_user_returns_user(app, seed_data):
    headers = _auth_header(app, seed_data["users"]["merchant"])
    with app.test_request_context("/api/wallet", headers=headers):
        verify_jwt_in_request()
        user = current_user()
    assert user == {
        "id": seed_data["users"]["merchant"],
        "username": "test_merchant",
        "email": "test_merchant@test.local",
        "role": "merchant",
        "phone": "0912345678",
    }


def test_current_user_invalid_identity_or_missing_user(app, seed_data):
    with app.test_request_context(
        "/api/wallet", headers=_auth_header(app, "not-an-int")
    ):
        verify_jwt_in_request()
        assert current_user() is None

    with app.test_request_context(
        "/api/wallet", headers=_auth_header(app, 999999)
    ):
        verify_jwt_in_request()
        assert current_user() is None


def test_require_role_allows_and_denies(app, seed_data):
    headers = _auth_header(app, seed_data["users"]["merchant"])

    with app.test_request_context("/api/wallet", headers=headers):
        verify_jwt_in_request()
        user, auth_error = require_role({"merchant"})
        assert auth_error is None
        assert user["username"] == "test_merchant"

    with app.test_request_context("/api/wallet", headers=headers):
        verify_jwt_in_request()
        user, auth_error = require_role({"Manufacturer"})
        assert user is None
        response, status = auth_error
        assert status == 403
        assert response.get_json()["code"] == "FORBIDDEN"

    with app.test_request_context(
        "/api/wallet", headers=_auth_header(app, "invalid")
    ):
        verify_jwt_in_request()
        user, auth_error = require_role({"merchant"})
        assert user is None
        response, status = auth_error
        assert status == 401
        assert response.get_json()["code"] == "UNAUTHORIZED"
