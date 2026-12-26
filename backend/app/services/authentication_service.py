"""Authentication business logic, independent of HTTP and SQL."""
import hashlib
import secrets
import time
from dataclasses import dataclass

from werkzeug.security import check_password_hash, generate_password_hash

from ..repositories.login_attempt_repository import LoginAttemptRepository
from ..repositories.user_repository import UserRepository

MAX_FAILED_ATTEMPTS = 5
LOCKOUT_SECONDS = 2 * 60 * 60  # 2 hours
_DUMMY_PASSWORD_HASH = generate_password_hash(secrets.token_urlsafe(24))


@dataclass(frozen=True)
class LockoutState:
    failed_attempts: int
    remaining_attempts: int
    locked_until: float | None

    @property
    def is_locked(self):
        return self.locked_until is not None


@dataclass(frozen=True)
class LoginResult:
    status: str  # success | invalid | locked
    account: dict | None
    lockout: LockoutState


class AuthenticationService:
    """Verify credentials while enforcing a shared account+IP lockout."""

    def __init__(
        self,
        *,
        max_attempts=MAX_FAILED_ATTEMPTS,
        lockout_seconds=LOCKOUT_SECONDS,
        clock=None,
        user_repository=None,
        attempt_repository=None,
    ):
        self.max_attempts = max_attempts
        self.lockout_seconds = lockout_seconds
        self.clock = clock
        self.users = user_repository or UserRepository()
        self.attempts = attempt_repository or LoginAttemptRepository()

    def _now(self):
        return self.clock() if self.clock else time.time()

    @staticmethod
    def _digest(value):
        return hashlib.sha256(str(value).encode("utf-8")).hexdigest()

    @staticmethod
    def _account_identity(account, identifier):
        """Use the immutable user id when it exists, else the normalized login."""
        if account is not None:
            return f"user:{account['id']}"
        return f"identifier:{identifier.strip().casefold()}"

    def _keys(self, account_identity, ip):
        return self._digest(account_identity), self._digest(ip)

    def check_lockout(self, account_identity, ip):
        now = self._now()
        account_hash, ip_hash = self._keys(account_identity, ip)
        row = self.attempts.get(account_hash, ip_hash)
        if row is None:
            return LockoutState(0, self.max_attempts, None)

        locked_until = row["locked_until"]
        if locked_until is not None and locked_until > now:
            return LockoutState(
                row["failed_count"], 0, float(locked_until)
            )

        stale = row["updated_at"] <= now - self.lockout_seconds
        expired_lock = locked_until is not None and locked_until <= now
        if stale or expired_lock:
            self.attempts.clear(account_hash, ip_hash)
            return LockoutState(0, self.max_attempts, None)

        failed = row["failed_count"]
        return LockoutState(
            failed, max(0, self.max_attempts - failed), None
        )

    def record_failure(self, account_identity, ip):
        now = self._now()
        account_hash, ip_hash = self._keys(account_identity, ip)
        row = self.attempts.record_failure(
            account_hash,
            ip_hash,
            now=now,
            window_start=now - self.lockout_seconds,
            max_attempts=self.max_attempts,
            lockout_until=now + self.lockout_seconds,
            prune_before=now - self.lockout_seconds,
        )
        failed = row["failed_count"]
        locked_until = row["locked_until"]
        is_locked = locked_until is not None and locked_until > now
        return LockoutState(
            failed,
            0 if is_locked else max(0, self.max_attempts - failed),
            float(locked_until) if is_locked else None,
        )

    def clear_failures(self, account_identity, ip):
        account_hash, ip_hash = self._keys(account_identity, ip)
        self.attempts.clear(account_hash, ip_hash)

    def authenticate(self, identifier, password, ip):
        account = self.users.find_login_account(identifier)
        identity = self._account_identity(account, identifier)

        lockout = self.check_lockout(identity, ip)
        if lockout.is_locked:
            return LoginResult("locked", None, lockout)

        valid = False
        if account is not None:
            try:
                valid = check_password_hash(account["password"], password)
            except (TypeError, ValueError):
                valid = False
        else:
            # Keep timing similar whether or not the account exists.
            check_password_hash(_DUMMY_PASSWORD_HASH, password)

        if valid:
            self.clear_failures(identity, ip)
            return LoginResult(
                "success", account,
                LockoutState(0, self.max_attempts, None),
            )

        lockout = self.record_failure(identity, ip)
        return LoginResult("invalid", None, lockout)


authentication_service = AuthenticationService()
