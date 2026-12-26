"""Pytest fixtures for FoodX tests.

Every test gets an isolated temporary SQLite database so the live PostgreSQL
database (foodx_db) is never touched by the test suite.
"""
import sqlite3
from decimal import Decimal

import pytest
from sqlalchemy import event

from app import create_app
from app.config import Config
from app.extensions import db
from tests.helpers import ApiClient, seed_base

# SQLite has no native Decimal binding; the API passes Decimal money values
# to raw SQL parameters. Register an adapter for the test SQLite driver.
sqlite3.register_adapter(Decimal, lambda value: float(value))


@pytest.fixture
def app(tmp_path):
    db_path = tmp_path / "foodx_test.db"

    class TestConfig(Config):
        TESTING = True
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{db_path.as_posix()}"
        SECRET_KEY = "foodx-test-secret-key-0123456789abcdef"
        JWT_SECRET_KEY = "foodx-test-jwt-secret-key-0123456789abcdef"
        JWT_COOKIE_SECURE = False
        MAIL_SERVER = ""
        MAIL_USERNAME = ""
        MAIL_PASSWORD = ""
        ALLOW_CONSOLE_OTP = False
        OTP_FAKE_MODE = False
        CORS_ORIGINS = []
        MAX_CONTENT_LENGTH = 4 * 1024 * 1024

    application = create_app(TestConfig)

    # Match PostgreSQL's ON DELETE CASCADE / foreign key enforcement in tests.
    with application.app_context():
        @event.listens_for(db.engine, "connect")
        def _enable_sqlite_foreign_keys(dbapi_connection, _record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        db.session.remove()
        db.engine.dispose()

    yield application
    with application.app_context():
        db.session.remove()
        db.engine.dispose()


@pytest.fixture
def client(app):
    return ApiClient(app)


@pytest.fixture
def seed_data(app):
    return seed_base(app)


def _logged_in(app, username):
    client = ApiClient(app)
    client.login(username)
    return client


@pytest.fixture
def merchant(app, seed_data):
    return _logged_in(app, "test_merchant")


@pytest.fixture
def merchant2(app, seed_data):
    return _logged_in(app, "test_merchant2")


@pytest.fixture
def factory1(app, seed_data):
    return _logged_in(app, "test_factory_one")


@pytest.fixture
def factory2(app, seed_data):
    return _logged_in(app, "test_factory_two")


@pytest.fixture
def factory3(app, seed_data):
    return _logged_in(app, "test_factory_three")


@pytest.fixture
def admin(app, seed_data):
    return _logged_in(app, "test_admin")
