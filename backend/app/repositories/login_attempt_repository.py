"""Persistence for login-attempt counters and lockout expiry."""
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from ..extensions import db


class LoginAttemptRepository:
    """Store lockout counters in a shared table rather than process memory."""

    def get(self, account_hash, ip_hash):
        row = db.session.execute(
            text(
                "SELECT failed_count, locked_until, updated_at "
                "FROM login_attempts "
                "WHERE account_hash = :account_hash AND ip_hash = :ip_hash"
            ),
            {"account_hash": account_hash, "ip_hash": ip_hash},
        ).mappings().first()
        if row is None:
            return None
        return {
            "failed_count": int(row["failed_count"]),
            "locked_until": row["locked_until"],
            "updated_at": row["updated_at"],
        }

    def record_failure(
        self,
        account_hash,
        ip_hash,
        *,
        now,
        window_start,
        max_attempts,
        lockout_until,
        prune_before,
    ):
        """Atomically increment the counter and start/extend the lockout.

        The PostgreSQL/SQLite ``ON CONFLICT DO UPDATE`` statement makes the
        read-modify-write atomic across workers. Stale rows and expired locks
        restart the counter at one instead of immediately re-locking.
        """
        initial_locked_until = lockout_until if max_attempts <= 1 else None
        try:
            db.session.execute(
                text(
                    "DELETE FROM login_attempts WHERE updated_at < :prune_before"
                ),
                {"prune_before": prune_before},
            )
            row = db.session.execute(
                text(
                    "INSERT INTO login_attempts AS la "
                    "(account_hash, ip_hash, failed_count, locked_until, updated_at) "
                    "VALUES (:account_hash, :ip_hash, 1, :initial_locked_until, :now) "
                    "ON CONFLICT (account_hash, ip_hash) DO UPDATE SET "
                    "failed_count = CASE "
                    "  WHEN la.locked_until IS NOT NULL "
                    "       AND la.locked_until > :now "
                    "    THEN la.failed_count + 1 "
                    "  WHEN la.updated_at <= :window_start "
                    "       OR (la.locked_until IS NOT NULL "
                    "           AND la.locked_until <= :now) "
                    "    THEN 1 "
                    "  ELSE la.failed_count + 1 "
                    "END, "
                    "locked_until = CASE "
                    "  WHEN la.locked_until IS NOT NULL "
                    "       AND la.locked_until > :now "
                    "    THEN :lockout_until "
                    "  WHEN la.updated_at <= :window_start "
                    "       OR (la.locked_until IS NOT NULL "
                    "           AND la.locked_until <= :now) "
                    "    THEN :initial_locked_until "
                    "  WHEN la.failed_count + 1 >= :max_attempts "
                    "    THEN :lockout_until "
                    "  ELSE la.locked_until "
                    "END, "
                    "updated_at = :now "
                    "RETURNING failed_count, locked_until"
                ),
                {
                    "account_hash": account_hash,
                    "ip_hash": ip_hash,
                    "initial_locked_until": initial_locked_until,
                    "now": now,
                    "window_start": window_start,
                    "max_attempts": max_attempts,
                    "lockout_until": lockout_until,
                    "prune_before": prune_before,
                },
            ).mappings().one()
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            raise
        return {
            "failed_count": int(row["failed_count"]),
            "locked_until": row["locked_until"],
            "updated_at": now,
        }

    def clear(self, account_hash, ip_hash):
        try:
            db.session.execute(
                text(
                    "DELETE FROM login_attempts "
                    "WHERE account_hash = :account_hash AND ip_hash = :ip_hash"
                ),
                {"account_hash": account_hash, "ip_hash": ip_hash},
            )
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            raise
