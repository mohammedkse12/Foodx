"""Unit tests for wallet, top-up, debt and transaction serializers."""
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import text

from app.extensions import db
from app.routes.wallet import (
    _merchant_has_debt,
    _serialize_debt,
    _serialize_topup,
    _serialize_transaction,
    _serialize_withdrawal,
)


class TestTopupSerializer:
    def test_full_row(self):
        created = datetime(2025, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
        reviewed = datetime(2025, 1, 3, tzinfo=timezone.utc)
        row = {
            "id": 7,
            "amount": Decimal("15000.50"),
            "reference": "REF-1",
            "receipt_name": "receipt.png",
            "receipt_url": "/api/receipts/7",
            "status": "approved",
            "reason": "verified",
            "created_at": created,
            "reviewed_at": reviewed,
        }
        assert _serialize_topup(row) == {
            "id": 7,
            "amount": 15000.5,
            "reference": "REF-1",
            "receipt_name": "receipt.png",
            "receipt_url": "/api/receipts/7",
            "status": "approved",
            "reason": "verified",
            "created_at": "2025-01-02T03:04:05+00:00",
            "reviewed_at": "2025-01-03T00:00:00+00:00",
        }

    def test_defaults_for_missing_reason_and_timestamps(self):
        row = {
            "id": 8,
            "amount": Decimal("100.00"),
            "reference": "REF-2",
            "receipt_name": None,
            "receipt_url": None,
            "status": "pending",
            "reason": None,
            "created_at": None,
            "reviewed_at": None,
        }
        result = _serialize_topup(row)
        assert result["reason"] == ""
        assert result["created_at"] is None
        assert result["reviewed_at"] is None


class TestWithdrawalSerializer:
    def test_full_row_and_defaults(self):
        row = {
            "id": 3,
            "amount": Decimal("5000.00"),
            "note": None,
            "status": "pending",
            "reason": None,
            "created_at": None,
            "reviewed_at": None,
        }
        assert _serialize_withdrawal(row) == {
            "id": 3,
            "amount": 5000.0,
            "note": "",
            "status": "pending",
            "reason": "",
            "created_at": None,
            "reviewed_at": None,
        }

    def test_with_values(self):
        created = datetime(2025, 5, 6, 7, 8, 9)
        row = {
            "id": 4,
            "amount": Decimal("123.45"),
            "note": "payout",
            "status": "rejected",
            "reason": "bad bank",
            "created_at": created,
            "reviewed_at": created,
        }
        result = _serialize_withdrawal(row)
        assert result["amount"] == 123.45
        assert result["note"] == "payout"
        assert result["reason"] == "bad bank"
        assert result["created_at"] == "2025-05-06T07:08:09+00:00"
        assert result["reviewed_at"] == "2025-05-06T07:08:09+00:00"


class TestTransactionSerializer:
    def _row(self, **overrides):
        base = {
            "id": 1,
            "amount": Decimal("100.00"),
            "transaction_type": "Deposit",
            "payment_method": None,
            "description": "note",
            "created_at": None,
        }
        base.update(overrides)
        return base

    def test_payment_methods_set_type(self):
        assert _serialize_transaction(self._row(payment_method="topup"))["type"] == "topup"
        assert _serialize_transaction(self._row(payment_method="order"))["type"] == "order"
        assert _serialize_transaction(
            self._row(payment_method="debt_payment")
        )["type"] == "debt_payment"
        assert _serialize_transaction(self._row(payment_method="refund"))["type"] == "refund"

    def test_transaction_type_fallback(self):
        assert _serialize_transaction(
            self._row(payment_method="order_earning", transaction_type="Deposit")
        )["type"] == "topup"
        assert _serialize_transaction(
            self._row(payment_method=None, transaction_type="Refund")
        )["type"] == "refund"
        assert _serialize_transaction(
            self._row(payment_method="bank_withdrawal", transaction_type="Withdrawal")
        )["type"] == "withdrawal"
        assert _serialize_transaction(
            self._row(payment_method=None, transaction_type="Other")
        )["type"] == "order"

    def test_signs(self):
        assert _serialize_transaction(
            self._row(transaction_type="Deposit", amount=Decimal("50.00"))
        )["amount"] == 50.0
        assert _serialize_transaction(
            self._row(transaction_type="Refund", amount=Decimal("50.00"))
        )["amount"] == 50.0
        assert _serialize_transaction(
            self._row(transaction_type="Payment", amount=Decimal("50.00"))
        )["amount"] == -50.0
        assert _serialize_transaction(
            self._row(transaction_type="Withdrawal", amount=Decimal("50.00"))
        )["amount"] == -50.0

    def test_description_default_empty(self):
        result = _serialize_transaction(self._row(description=None))
        assert result["note"] == ""
        assert result["created_at"] is None


class TestDebtSerializer:
    def test_serialize_debt(self):
        row = {
            "id": 2,
            "order_id": 10,
            "factory_name": "مصنع",
            "amount": Decimal("25.50"),
            "due_date": None,
        }
        assert _serialize_debt(row) == {
            "id": 2,
            "order_id": 10,
            "factory_name": "مصنع",
            "amount": 25.5,
            "due_date": None,
        }

    def test_merchant_has_debt(self, app, seed_data):
        merchant = seed_data["users"]["merchant"]
        with app.app_context():
            assert _merchant_has_debt(merchant) is False
            order_id = db.session.execute(
                text(
                    "INSERT INTO orders (merchant_id, manufacturer_id, total_amount) "
                    "VALUES (:m, :f, 100) RETURNING id"
                ),
                {"m": merchant, "f": seed_data["users"]["factory1"]},
            ).scalar_one()
            debt_id = db.session.execute(
                text(
                    "INSERT INTO debts (order_id, merchant_id, manufacturer_id, amount) "
                    "VALUES (:o, :m, :f, 50) RETURNING id"
                ),
                {"o": order_id, "m": merchant, "f": seed_data["users"]["factory1"]},
            ).scalar_one()
            assert _merchant_has_debt(merchant) is True
            assert _merchant_has_debt(seed_data["users"]["merchant2"]) is False
            db.session.execute(
                text("UPDATE debts SET paid_at = CURRENT_TIMESTAMP WHERE id = :id"),
                {"id": debt_id},
            )
            assert _merchant_has_debt(merchant) is False
