"""User lookup data access for authentication."""
from sqlalchemy import text

from ..extensions import db


class UserRepository:
    """Read the account fields required by the authentication service."""

    def find_login_account(self, identifier):
        row = db.session.execute(
            text(
                "SELECT id, username, email, password, role "
                "FROM users WHERE username = :uid OR email = :uid"
            ),
            {"uid": identifier},
        ).mappings().first()
        return dict(row) if row is not None else None
