"""Database-backed server-side sessions.

Only a signed, random session identifier is stored in the browser cookie.
Pending signup/login data (including OTP codes and password hashes) stays on
the server in ``server_sessions``, never in a client-readable Flask cookie.
"""
import hashlib
import json
import logging
import secrets
from datetime import datetime, timedelta, timezone

from flask import request
from flask.json.tag import TaggedJSONSerializer
from flask.sessions import SecureCookieSession, SessionInterface
from itsdangerous import BadSignature, SignatureExpired, URLSafeSerializer
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError

from .extensions import db
from .models import ServerSession

_SERIALIZER = TaggedJSONSerializer()
logger = logging.getLogger(__name__)


def _session_hash(session_id):
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()


def _as_utc(value):
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class DatabaseSessionInterface(SessionInterface):
    """Store session payloads in the database and a token in the cookie."""

    def _serializer(self, app):
        secret = app.config["SECRET_KEY"]
        if isinstance(secret, str):
            secret = secret.encode("utf-8")
        return URLSafeSerializer(secret, salt="foodx-server-session")

    def _ttl(self, app):
        return int(app.config.get("SESSION_TTL_SECONDS", 3600))

    def _cookie_options(self, app):
        return {
            "path": app.config.get("SESSION_COOKIE_PATH") or "/",
            "secure": bool(app.config.get("SESSION_COOKIE_SECURE", False)),
            "httponly": bool(app.config.get("SESSION_COOKIE_HTTPONLY", True)),
            "samesite": app.config.get("SESSION_COOKIE_SAMESITE", "Lax"),
        }

    def open_session(self, app, request):
        session = SecureCookieSession()
        session.sid = None
        session.dirty = False
        cookie_name = app.config.get("SESSION_COOKIE_NAME", "foodx_session")
        raw = request.cookies.get(cookie_name)
        if not raw:
            return session
        try:
            session_id = self._serializer(app).loads(
                raw, max_age=self._ttl(app)
            )
        except (BadSignature, SignatureExpired):
            return session
        if not isinstance(session_id, str) or len(session_id) < 32:
            return session
        session_hash = _session_hash(session_id)
        try:
            row = db.session.get(ServerSession, session_hash)
        except SQLAlchemyError:
            logger.exception("Unable to load server-side session")
            db.session.rollback()
            return session
        if row is None:
            return session
        expires_at = _as_utc(row.expires_at)
        if expires_at is not None and expires_at <= datetime.now(timezone.utc):
            try:
                db.session.delete(row)
                db.session.commit()
            except SQLAlchemyError:
                db.session.rollback()
            return session
        try:
            data = _SERIALIZER.loads(row.data)
        except (TypeError, ValueError, json.JSONDecodeError):
            data = None
        if not isinstance(data, dict):
            try:
                db.session.delete(row)
                db.session.commit()
            except SQLAlchemyError:
                db.session.rollback()
            return session
        session.update(data)
        session.sid = session_id
        session.modified = False
        return session

    def save_session(self, app, session, response):
        cookie_name = app.config.get("SESSION_COOKIE_NAME", "foodx_session")
        session_id = getattr(session, "sid", None)
        cookie_options = self._cookie_options(app)
        had_cookie = cookie_name in request.cookies
        now = datetime.now(timezone.utc)
        ttl = self._ttl(app)

        # Avoid database writes and cookie re-issuance on ordinary requests
        # that did not change server-side session state.
        if session and session_id and not session.modified and not getattr(session, "sid_reset", False):
            if had_cookie:
                return

        if not session:
            if session_id:
                try:
                    db.session.execute(
                        delete(ServerSession).where(
                            ServerSession.session_hash
                            == _session_hash(session_id)
                        )
                    )
                    db.session.commit()
                except SQLAlchemyError:
                    logger.exception("Unable to delete server-side session")
                    db.session.rollback()
            if session_id or had_cookie:
                response.delete_cookie(cookie_name, **cookie_options)
            return

        if not session_id or getattr(session, "sid_reset", False):
            old_sid = session_id if getattr(session, "sid_reset", False) else None
            session_id = secrets.token_urlsafe(32)
            session.sid = session_id
            session.sid_reset = False
            if old_sid:
                try:
                    db.session.execute(
                        delete(ServerSession).where(
                            ServerSession.session_hash == _session_hash(old_sid)
                        )
                    )
                except SQLAlchemyError:
                    db.session.rollback()
        session_hash = _session_hash(session_id)
        try:
            payload = _SERIALIZER.dumps(dict(session))
            row = db.session.get(ServerSession, session_hash)
            expires_at = now + timedelta(seconds=ttl)
            if row is None:
                db.session.add(
                    ServerSession(
                        session_hash=session_hash,
                        data=payload,
                        expires_at=expires_at,
                        created_at=now,
                        updated_at=now,
                    )
                )
            else:
                row.data = payload
                row.expires_at = expires_at
                row.updated_at = now
            # Opportunistic cleanup keeps the table bounded.
            db.session.execute(
                delete(ServerSession).where(ServerSession.expires_at < now)
            )
            db.session.commit()
        except SQLAlchemyError:
            logger.exception("Unable to save server-side session")
            db.session.rollback()
            return

        value = self._serializer(app).dumps(session_id)
        response.set_cookie(
            cookie_name,
            value,
            max_age=ttl,
            **cookie_options,
        )
