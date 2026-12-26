"""Persistence for wallets, top-ups, withdrawals and wallet transactions."""
from sqlalchemy import text

from ..extensions import db


def _lock_clause():
    """PostgreSQL supports row locks; SQLite serialises writes at commit."""
    return " FOR UPDATE" if db.engine.dialect.name == "postgresql" else ""


TOPUP_SELECT = """
SELECT id, amount, reference, receipt_name,
       CASE WHEN receipt_data IS NOT NULL
            THEN '/api/receipts/' || id
            ELSE receipt_url
       END AS receipt_url,
       status, reason, created_at, reviewed_at
FROM topup_requests
"""

TOPUP_ADMIN_SELECT = """
SELECT t.id, t.user_id, t.amount, t.reference, t.receipt_name,
       CASE WHEN t.receipt_data IS NOT NULL
            THEN '/api/receipts/' || t.id
            ELSE t.receipt_url
       END AS receipt_url,
       t.status, t.reason, t.created_at, t.reviewed_at,
       u.username,
       COALESCE(w.balance, 0) AS wallet_balance
FROM topup_requests t
LEFT JOIN users u ON u.id = t.user_id
LEFT JOIN wallets w ON w.user_id = t.user_id
"""

WITHDRAWAL_SELECT = """
SELECT id, amount, note, status, reason, created_at, reviewed_at
FROM withdrawal_requests
"""

WITHDRAWAL_ADMIN_SELECT = """
SELECT wr.id, wr.manufacturer_id, wr.amount, wr.note, wr.status,
       wr.reason, wr.created_at, wr.reviewed_at,
       COALESCE(m.factory_name, u.username, 'مصنع') AS factory_name,
       u.username,
       m.bank_account_name, m.bank_name, m.account_number,
       COALESCE(w.balance, 0) AS wallet_balance
FROM withdrawal_requests wr
JOIN manufacturers m ON m.id = wr.manufacturer_id
LEFT JOIN users u ON u.id = wr.manufacturer_id
LEFT JOIN wallets w ON w.user_id = wr.manufacturer_id
"""


class WalletRepository:
    """SQL data access for wallet balances and money-request records."""

    # Wallets -----------------------------------------------------------------
    def find_wallet(self, user_id, lock=False):
        row = db.session.execute(
            text(
                "SELECT id, user_id, balance, frozen_balance "
                "FROM wallets WHERE user_id = :user_id"
                + (_lock_clause() if lock else "")
            ),
            {"user_id": user_id},
        ).mappings().first()
        return dict(row) if row is not None else None

    def ensure_wallet(self, user_id, lock=False):
        db.session.execute(
            text(
                "INSERT INTO wallets (user_id, balance, frozen_balance) "
                "VALUES (:user_id, 0, 0) ON CONFLICT (user_id) DO NOTHING"
            ),
            {"user_id": user_id},
        )
        return self.find_wallet(user_id, lock=lock)

    def add_available(self, wallet_id, amount):
        db.session.execute(
            text(
                "UPDATE wallets SET balance = balance + :amount, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = :wallet_id"
            ),
            {"amount": amount, "wallet_id": wallet_id},
        )

    def subtract_available(self, wallet_id, amount):
        db.session.execute(
            text(
                "UPDATE wallets SET balance = balance - :amount, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = :wallet_id"
            ),
            {"amount": amount, "wallet_id": wallet_id},
        )

    def add_frozen(self, wallet_id, amount):
        db.session.execute(
            text(
                "UPDATE wallets SET frozen_balance = frozen_balance + :amount, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = :wallet_id"
            ),
            {"amount": amount, "wallet_id": wallet_id},
        )

    def release_frozen(self, wallet_id, amount):
        """Move escrow money from frozen balance into available balance."""
        result = db.session.execute(
            text(
                "UPDATE wallets "
                "SET frozen_balance = frozen_balance - :amount, "
                "    balance = balance + :amount, "
                "    updated_at = CURRENT_TIMESTAMP "
                "WHERE id = :wallet_id AND frozen_balance >= :amount"
            ),
            {"amount": amount, "wallet_id": wallet_id},
        )
        return result.rowcount == 1

    def insert_transaction(
        self,
        wallet_id,
        amount,
        transaction_type,
        *,
        payment_method=None,
        order_id=None,
        return_id=None,
        description=None,
        status="Completed",
    ):
        return db.session.execute(
            text(
                "INSERT INTO transactions "
                "(wallet_id, amount, order_id, return_id, transaction_type, "
                " payment_method, status, description) "
                "VALUES (:wallet_id, :amount, :order_id, :return_id, :transaction_type, "
                "        :payment_method, :status, :description) "
                "RETURNING id"
            ),
            {
                "wallet_id": wallet_id,
                "amount": amount,
                "order_id": order_id,
                "return_id": return_id,
                "transaction_type": transaction_type,
                "payment_method": payment_method,
                "status": status,
                "description": description,
            },
        ).scalar_one()

    # Top-ups -----------------------------------------------------------------
    def reference_exists(self, reference):
        return db.session.execute(
            text("SELECT 1 FROM topup_requests WHERE reference = :reference"),
            {"reference": reference},
        ).fetchone() is not None

    def create_topup(self, user_id, amount, reference, upload):
        return db.session.execute(
            text(
                "INSERT INTO topup_requests "
                "(user_id, amount, reference, receipt_name, receipt_data, "
                " receipt_mime, receipt_size, status) "
                "VALUES (:user_id, :amount, :reference, :receipt_name, :receipt_data, "
                "        :receipt_mime, :receipt_size, 'pending') "
                "RETURNING id"
            ),
            {
                "user_id": user_id,
                "amount": amount,
                "reference": reference,
                "receipt_name": upload["file_name"],
                "receipt_data": upload["data"],
                "receipt_mime": upload["mime_type"],
                "receipt_size": upload["size_bytes"],
            },
        ).scalar_one()

    def get_topup(self, topup_id):
        row = db.session.execute(
            text(TOPUP_SELECT + " WHERE id = :id"), {"id": topup_id}
        ).mappings().first()
        return dict(row) if row is not None else None

    def list_topups_for_user(self, user_id):
        rows = db.session.execute(
            text(
                TOPUP_SELECT
                + " WHERE user_id = :user_id ORDER BY created_at DESC, id DESC"
            ),
            {"user_id": user_id},
        ).mappings().all()
        return [dict(row) for row in rows]

    def get_topup_for_review(self, topup_id, lock=False):
        row = db.session.execute(
            text(
                "SELECT id, user_id, amount, status FROM topup_requests "
                "WHERE id = :id"
                + (_lock_clause() if lock else "")
            ),
            {"id": topup_id},
        ).mappings().first()
        return dict(row) if row is not None else None

    def get_admin_topup(self, topup_id):
        row = db.session.execute(
            text(TOPUP_ADMIN_SELECT + " WHERE t.id = :id"), {"id": topup_id}
        ).mappings().first()
        return dict(row) if row is not None else None

    def list_admin_topups(self, status=None):
        sql = TOPUP_ADMIN_SELECT
        params = {}
        if status:
            sql += " WHERE t.status = :status"
            params["status"] = status
        sql += (
            " ORDER BY CASE t.status WHEN 'pending' THEN 0 ELSE 1 END, "
            "t.created_at DESC, t.id DESC"
        )
        rows = db.session.execute(text(sql), params).mappings().all()
        return [dict(row) for row in rows]

    def mark_topup_reviewed(self, topup_id, status, reason):
        db.session.execute(
            text(
                "UPDATE topup_requests SET status = :status, reason = :reason, "
                "reviewed_at = CURRENT_TIMESTAMP WHERE id = :id"
            ),
            {"status": status, "reason": reason, "id": topup_id},
        )

    # Withdrawals -------------------------------------------------------------
    def get_manufacturer_bank_profile(self, manufacturer_id):
        row = db.session.execute(
            text(
                "SELECT factory_name, bank_account_name, bank_name, account_number "
                "FROM manufacturers WHERE id = :id"
            ),
            {"id": manufacturer_id},
        ).mappings().first()
        return dict(row) if row is not None else None

    def pending_withdrawal_total(self, manufacturer_id):
        return db.session.execute(
            text(
                "SELECT COALESCE(SUM(amount), 0) FROM withdrawal_requests "
                "WHERE manufacturer_id = :manufacturer_id AND status = 'pending'"
            ),
            {"manufacturer_id": manufacturer_id},
        ).scalar_one()

    def create_withdrawal(self, manufacturer_id, amount, note):
        return db.session.execute(
            text(
                "INSERT INTO withdrawal_requests "
                "(manufacturer_id, amount, note, status) "
                "VALUES (:manufacturer_id, :amount, :note, 'pending') "
                "RETURNING id"
            ),
            {"manufacturer_id": manufacturer_id, "amount": amount, "note": note},
        ).scalar_one()

    def get_withdrawal(self, withdrawal_id, manufacturer_id=None):
        sql = WITHDRAWAL_SELECT + " WHERE id = :id"
        params = {"id": withdrawal_id}
        if manufacturer_id is not None:
            sql += " AND manufacturer_id = :manufacturer_id"
            params["manufacturer_id"] = manufacturer_id
        row = db.session.execute(text(sql), params).mappings().first()
        return dict(row) if row is not None else None

    def list_withdrawals_for_manufacturer(self, manufacturer_id):
        rows = db.session.execute(
            text(
                WITHDRAWAL_SELECT
                + " WHERE manufacturer_id = :manufacturer_id "
                "ORDER BY created_at DESC, id DESC"
            ),
            {"manufacturer_id": manufacturer_id},
        ).mappings().all()
        return [dict(row) for row in rows]

    def get_withdrawal_for_review(self, withdrawal_id, lock=False):
        row = db.session.execute(
            text(
                "SELECT id, manufacturer_id, amount, status "
                "FROM withdrawal_requests WHERE id = :id"
                + (_lock_clause() if lock else "")
            ),
            {"id": withdrawal_id},
        ).mappings().first()
        return dict(row) if row is not None else None

    def get_admin_withdrawal(self, withdrawal_id):
        row = db.session.execute(
            text(WITHDRAWAL_ADMIN_SELECT + " WHERE wr.id = :id"),
            {"id": withdrawal_id},
        ).mappings().first()
        return dict(row) if row is not None else None

    def list_admin_withdrawals(self, status=None):
        sql = WITHDRAWAL_ADMIN_SELECT
        params = {}
        if status:
            sql += " WHERE wr.status = :status"
            params["status"] = status
        sql += (
            " ORDER BY CASE wr.status WHEN 'pending' THEN 0 ELSE 1 END, "
            "wr.created_at DESC, wr.id DESC"
        )
        rows = db.session.execute(text(sql), params).mappings().all()
        return [dict(row) for row in rows]

    def mark_withdrawal_reviewed(self, withdrawal_id, status, reason):
        db.session.execute(
            text(
                "UPDATE withdrawal_requests SET status = :status, reason = :reason, "
                "reviewed_at = CURRENT_TIMESTAMP WHERE id = :id"
            ),
            {"status": status, "reason": reason, "id": withdrawal_id},
        )
