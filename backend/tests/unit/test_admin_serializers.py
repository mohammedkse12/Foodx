"""Unit tests for Admin withdrawal serialization."""
from datetime import datetime, timezone
from decimal import Decimal

from app.routes.admin import _serialize_topup, _serialize_withdrawal


def test_serialize_with_defaults():
    row = {
        "id": 5,
        "manufacturer_id": 3,
        "factory_name": "مصنع",
        "username": "factory_user",
        "amount": Decimal("1000.00"),
        "note": None,
        "status": "pending",
        "reason": None,
        "created_at": None,
        "reviewed_at": None,
        "wallet_balance": None,
        "bank_account_name": None,
        "bank_name": None,
        "account_number": None,
    }
    assert _serialize_withdrawal(row) == {
        "id": 5,
        "manufacturer_id": 3,
        "factory_name": "مصنع",
        "username": "factory_user",
        "amount": 1000.0,
        "note": "",
        "status": "pending",
        "reason": "",
        "created_at": None,
        "reviewed_at": None,
        "wallet_balance": 0,
        "bank": {"account_name": "", "bank_name": "", "account_number": ""},
    }


def test_serialize_with_all_values():
    created = datetime(2025, 2, 3, 4, 5, 6)
    reviewed = datetime(2025, 2, 4, tzinfo=timezone.utc)
    row = {
        "id": 6,
        "manufacturer_id": 4,
        "factory_name": "مصنع الاختبار",
        "username": "test_factory",
        "amount": Decimal("250.50"),
        "note": "سحب",
        "status": "approved",
        "reason": "تحويل",
        "created_at": created,
        "reviewed_at": reviewed,
        "wallet_balance": Decimal("750.25"),
        "bank_account_name": "صاحب الحساب",
        "bank_name": "بنك الخرطوم",
        "account_number": "1234567",
    }
    result = _serialize_withdrawal(row)
    assert result == {
        "id": 6,
        "manufacturer_id": 4,
        "factory_name": "مصنع الاختبار",
        "username": "test_factory",
        "amount": 250.5,
        "note": "سحب",
        "status": "approved",
        "reason": "تحويل",
        "created_at": "2025-02-03T04:05:06+00:00",
        "reviewed_at": "2025-02-04T00:00:00+00:00",
        "wallet_balance": 750.25,
        "bank": {
            "account_name": "صاحب الحساب",
            "bank_name": "بنك الخرطوم",
            "account_number": "1234567",
        },
    }


def test_serialize_topup_with_defaults():
    row = {
        "id": 9,
        "user_id": 2,
        "username": None,
        "amount": Decimal("15000.00"),
        "reference": "TOPUP-9",
        "receipt_name": None,
        "receipt_url": None,
        "status": "pending",
        "reason": None,
        "wallet_balance": None,
        "created_at": None,
        "reviewed_at": None,
    }
    assert _serialize_topup(row) == {
        "id": 9,
        "user_id": 2,
        "username": "",
        "amount": 15000.0,
        "reference": "TOPUP-9",
        "receipt_name": None,
        "receipt_url": None,
        "status": "pending",
        "reason": "",
        "wallet_balance": 0,
        "created_at": None,
        "reviewed_at": None,
    }


def test_serialize_topup_with_all_values():
    created = datetime(2025, 3, 4, 5, 6, 7, tzinfo=timezone.utc)
    reviewed = datetime(2025, 3, 5, tzinfo=timezone.utc)
    row = {
        "id": 10,
        "user_id": 7,
        "username": "merchant_one",
        "amount": Decimal("1500.25"),
        "reference": "TOPUP-10",
        "receipt_name": "receipt.pdf",
        "receipt_url": "/api/receipts/10",
        "status": "approved",
        "reason": "تم التحقق",
        "wallet_balance": Decimal("21500.25"),
        "created_at": created,
        "reviewed_at": reviewed,
    }
    assert _serialize_topup(row) == {
        "id": 10,
        "user_id": 7,
        "username": "merchant_one",
        "amount": 1500.25,
        "reference": "TOPUP-10",
        "receipt_name": "receipt.pdf",
        "receipt_url": "/api/receipts/10",
        "status": "approved",
        "reason": "تم التحقق",
        "wallet_balance": 21500.25,
        "created_at": "2025-03-04T05:06:07+00:00",
        "reviewed_at": "2025-03-05T00:00:00+00:00",
    }


def test_serialize_topup_rejects_unsafe_receipt_url():
    row = {
        "id": 11,
        "user_id": 7,
        "username": "merchant_one",
        "amount": Decimal("100.00"),
        "reference": "TOPUP-11",
        "receipt_name": "x.pdf",
        "receipt_url": "javascript:alert(1)",
        "status": "pending",
        "reason": None,
        "wallet_balance": Decimal("0.00"),
        "created_at": None,
        "reviewed_at": None,
    }
    assert _serialize_topup(row)["receipt_url"] is None
