"""Unit tests for security helpers, secret hardening and safe URLs."""
from flask import Flask

from app import (
    _harden_secret_config,
    _normalize_cors_origins,
    _looks_weak_secret,
)
from app.security import (
    safe_download_name,
    safe_external_url,
    safe_media_mime,
)


class TestSafeExternalUrl:
    def test_allows_http_https_and_local_paths(self):
        assert safe_external_url("https://cdn.example/a.jpg") == (
            "https://cdn.example/a.jpg"
        )
        assert safe_external_url("http://cdn.example/a.jpg") == (
            "http://cdn.example/a.jpg"
        )
        assert safe_external_url("/api/product-images/5") == (
            "/api/product-images/5"
        )

    def test_rejects_dangerous_schemes_and_protocol_relative(self):
        for value in (
            None,
            "",
            "   ",
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "vbscript:msgbox(1)",
            "//evil.example/a.jpg",
            "ftp://example.com/a.jpg",
            "file:///etc/passwd",
            "https://cdn.example/a.jpg\r\nSet-Cookie: x=1",
            "/api/ok\nX: y",
            "/\\evil.example/a.jpg",
            "https://cdn.example/a b.jpg",
            "https://user:pass@cdn.example/a.jpg",
            "https://" + "a" * 600,
            ["https://cdn.example"],
        ):
            assert safe_external_url(value) is None, value


class TestSafeMediaTypesAndNames:
    def test_mime_allowlist_normalises_and_blocks_markup(self):
        assert safe_media_mime("IMAGE/JPEG; charset=binary") == "image/jpeg"
        assert safe_media_mime("image/jpg") == "image/jpeg"
        assert safe_media_mime("application/pdf") == "application/pdf"
        assert safe_media_mime("image/svg+xml") == "application/octet-stream"
        assert safe_media_mime("text/html") == "application/octet-stream"
        assert safe_media_mime(None) == "application/octet-stream"

    def test_download_name_strips_paths_and_control_characters(self):
        assert safe_download_name("../../evil\r\nname.jpg", "fallback") == "evilname.jpg"
        assert safe_download_name("C:\\temp\\pic.png", "fallback") == "pic.png"
        assert safe_download_name("\x00\x1f", "fallback") == "fallback"
        assert safe_download_name("..", "fallback") == "fallback"
        assert safe_download_name("", "fallback") == "fallback"
        assert len(safe_download_name("a" * 400, "fallback")) == 255


class TestSecretHardening:
    def test_weak_secret_detection(self):
        assert _looks_weak_secret(None) is True
        assert _looks_weak_secret("") is True
        assert _looks_weak_secret("your-secret-key-here") is True
        assert _looks_weak_secret("replace-with-at-least-32-random-characters") is True
        assert _looks_weak_secret("CHANGE-ME-in-production-0123456789") is True
        assert _looks_weak_secret("short") is True
        assert _looks_weak_secret("x" * 32) is False

    def test_weak_secret_is_rejected_outside_testing(self):
        flask_app = Flask(__name__)
        flask_app.config.update(
            TESTING=False,
            SECRET_KEY="change-me-in-production",
            JWT_SECRET_KEY="",
        )
        try:
            _harden_secret_config(flask_app)
        except RuntimeError as exc:
            assert "SECRET_KEY" in str(exc)
        else:  # pragma: no cover
            raise AssertionError("weak SECRET_KEY must fail outside testing")

    def test_testing_weak_secret_becomes_random_and_derives_jwt(self):
        flask_app = Flask(__name__)
        flask_app.config.update(
            TESTING=True,
            SECRET_KEY="change-me-in-production",
            JWT_SECRET_KEY="",
        )
        _harden_secret_config(flask_app)
        assert len(flask_app.config["SECRET_KEY"]) >= 32
        assert flask_app.config["SECRET_KEY"] != "change-me-in-production"
        assert len(flask_app.config["JWT_SECRET_KEY"]) >= 32
        assert (
            flask_app.config["JWT_SECRET_KEY"]
            != flask_app.config["SECRET_KEY"]
        )

    def test_strong_secret_keeps_distinct_jwt_secret(self):
        flask_app = Flask(__name__)
        secret = "s" * 48
        jwt_secret = "j" * 48
        flask_app.config.update(
            TESTING=False,
            SECRET_KEY=secret,
            JWT_SECRET_KEY=jwt_secret,
        )
        _harden_secret_config(flask_app)
        assert flask_app.config["SECRET_KEY"] == secret
        assert flask_app.config["JWT_SECRET_KEY"] == jwt_secret

    def test_shared_secret_derives_separate_jwt_key(self):
        flask_app = Flask(__name__)
        secret = "s" * 48
        flask_app.config.update(
            TESTING=False,
            SECRET_KEY=secret,
            JWT_SECRET_KEY=secret,
        )
        _harden_secret_config(flask_app)
        assert flask_app.config["SECRET_KEY"] == secret
        assert flask_app.config["JWT_SECRET_KEY"] != secret


class TestCorsOrigins:
    def test_only_explicit_http_origins_are_kept(self):
        origins = _normalize_cors_origins([
            "https://app.example/",
            "http://localhost:5173",
            "*",
            "https://app.example/path",
            "https://user:pass@app.example",
            "javascript:alert(1)",
            "https://app.example?x=1",
            "https://app.example",
        ])
        assert origins == ["https://app.example", "http://localhost:5173"]

    def test_empty_and_none(self):
        assert _normalize_cors_origins(None) == []
        assert _normalize_cors_origins([]) == []
        assert _normalize_cors_origins(["", "  "]) == []
