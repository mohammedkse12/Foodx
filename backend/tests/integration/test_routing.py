"""Integration tests for SPA routing, legacy 404s, health and error handling."""
import pytest


@pytest.fixture
def built_app(app, tmp_path):
    """Point Flask's static folder at a temporary built React entry."""
    react_dir = tmp_path / "react"
    react_dir.mkdir()
    (react_dir / "main.js").write_text("console.log('foodx');", encoding="utf-8")
    (react_dir / "index.css").write_text("body{}", encoding="utf-8")
    original = app.static_folder
    app.static_folder = str(tmp_path)
    try:
        yield app
    finally:
        app.static_folder = original


class TestGeneralRoutes:
    def test_root_and_app_redirect(self, client):
        root = client.get("/", follow_redirects=False)
        assert root.status_code == 302
        assert root.headers["Location"].endswith("/app/")

        app_redirect = client.get("/app", follow_redirects=False)
        assert app_redirect.status_code == 302
        assert app_redirect.headers["Location"].endswith("/app/")

    def test_health(self, client):
        response = client.get("/health")
        assert response.status_code == 200
        assert response.get_json() == {"status": "healthy", "service": "FoodX API"}


class TestSpaServing:
    @pytest.mark.parametrize("path", [
        "/app/",
        "/app/login",
        "/app/signup",
        "/app/catalog",
        "/app/orders",
        "/app/factory",
        "/app/factory/orders",
        "/app/admin/withdrawals",
        "/app/some/deep/link",
    ])
    def test_deep_links_serve_spa_shell(self, built_app, path):
        response = built_app.test_client().get(path)
        assert response.status_code == 200
        assert response.mimetype == "text/html"
        html = response.get_data(as_text=True)
        assert 'id="root"' in html
        assert "react/main.js" in html
        assert 'dir="rtl"' in html
        assert response.headers["Cache-Control"] == "no-cache"

    def test_static_react_assets_served(self, built_app):
        response = built_app.test_client().get("/static/react/main.js")
        assert response.status_code == 200
        assert b"foodx" in response.data

    def test_missing_build_returns_503_instructions(self, app, tmp_path):
        original = app.static_folder
        app.static_folder = str(tmp_path)
        try:
            response = app.test_client().get("/app/")
        finally:
            app.static_folder = original
        assert response.status_code == 503
        html = response.get_data(as_text=True)
        assert "الواجهة الجديدة غير مبنية بعد" in html
        assert "npm run build" in html

    def test_root_redirect_follows_to_spa(self, built_app):
        response = built_app.test_client().get("/", follow_redirects=True)
        assert response.status_code == 200
        assert 'id="root"' in response.get_data(as_text=True)


class TestLegacyRoutesRemoved:
    @pytest.mark.parametrize("path", [
        "/login",
        "/signup",
        "/register",
        "/catalog",
        "/products",
        "/cart",
        "/checkout",
        "/factory",
        "/factory/orders",
        "/dashboard",
        "/api/login",
        "/api/refresh",
        "/api/me",
        "/api/logout",
    ])
    def test_legacy_routes_return_404(self, client, path):
        assert client.get(path).status_code == 404

    def test_unknown_api_route_returns_404(self, client):
        assert client.get("/api/does-not-exist").status_code == 404

    @pytest.mark.parametrize("method,path", [
        ("post", "/health"),
        ("get", "/api/auth/logout"),
        ("get", "/api/orders"),
        ("post", "/api/catalog"),
        ("delete", "/api/categories"),
        ("get", "/api/products/1"),
    ])
    def test_wrong_method_returns_405(self, client, method, path):
        response = getattr(client, method)(path)
        assert response.status_code == 405


class TestErrorHandlers:
    def test_api_payload_too_large_returns_json_413(self, app, client):
        original = app.config["MAX_CONTENT_LENGTH"]
        app.config["MAX_CONTENT_LENGTH"] = 64
        try:
            response = client.post(
                "/api/auth/login",
                json={"user_id": "x" * 200, "password": "y" * 200},
            )
        finally:
            app.config["MAX_CONTENT_LENGTH"] = original
        assert response.status_code == 413
        assert response.is_json
        assert response.get_json() == {
            "ok": False,
            "message": "حجم الملف المرفوع أكبر من المسموح.",
            "code": "FILE_TOO_LARGE",
        }

    def test_api_jwt_errors_are_json(self, client):
        response = client.get("/api/wallet")
        assert response.status_code == 401
        assert response.is_json
        assert response.get_json()["ok"] is False
