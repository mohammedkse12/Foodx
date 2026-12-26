"""Wallet, top-up, debt and factory withdrawal APIs."""
from io import BytesIO

from flask import Blueprint, jsonify, redirect, request, send_file
from flask_jwt_extended import jwt_required
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from ..extensions import db
from ..security import safe_download_name, safe_external_url, safe_media_mime
from ..services.errors import ServiceError
from ..services.order_service import order_service
from ..services.wallet_service import wallet_service
from .api_common import (
    RECEIPT_TYPES,
    current_user,
    ensure_wallet,
    error,
    iso,
    MAX_MONEY,
    parse_positive_int,
    read_upload,
    require_role,
    to_number,
)

bp = Blueprint("wallet", __name__)

TOPUP_SELECT = """
SELECT id, amount, reference, receipt_name,
       CASE WHEN receipt_data IS NOT NULL
            THEN '/api/receipts/' || id
            ELSE receipt_url
       END AS receipt_url,
       status, reason, created_at, reviewed_at
FROM topup_requests
"""


def _serialize_topup(row):
    return {
        "id": row["id"],
        "amount": to_number(row["amount"]),
        "reference": row["reference"],
        "receipt_name": row["receipt_name"],
        "receipt_url": safe_external_url(row["receipt_url"]),
        "status": row["status"],
        "reason": row["reason"] or "",
        "created_at": iso(row["created_at"]),
        "reviewed_at": iso(row["reviewed_at"]),
    }


def _serialize_withdrawal(row):
    return {
        "id": row["id"],
        "amount": to_number(row["amount"]),
        "note": row["note"] or "",
        "status": row["status"],
        "reason": row["reason"] or "",
        "created_at": iso(row["created_at"]),
        "reviewed_at": iso(row["reviewed_at"]),
    }


def _serialize_transaction(row):
    method = row["payment_method"] or ""
    if method in ("topup", "order", "debt_payment", "refund"):
        tx_type = method
    elif row["transaction_type"] == "Deposit":
        tx_type = "topup"
    elif row["transaction_type"] == "Refund":
        tx_type = "refund"
    elif row["transaction_type"] == "Withdrawal":
        tx_type = "withdrawal"
    else:
        tx_type = "order"
    sign = -1 if row["transaction_type"] in ("Payment", "Withdrawal") else 1
    amount = to_number(row["amount"])
    return {
        "id": row["id"],
        "type": tx_type,
        "amount": sign * amount,
        "note": row["description"] or "",
        "created_at": iso(row["created_at"]),
    }


def _serialize_debt(row):
    return {
        "id": row["id"],
        "order_id": row["order_id"],
        "factory_name": row["factory_name"],
        "amount": to_number(row["amount"]),
        "due_date": iso(row["due_date"]),
    }


def _merchant_has_debt(merchant_id):
    return db.session.execute(
        text(
            "SELECT 1 FROM debts "
            "WHERE merchant_id = :mid AND paid_at IS NULL LIMIT 1"
        ),
        {"mid": merchant_id},
    ).fetchone() is not None


@bp.route("/api/wallet", methods=["GET"])
@jwt_required()
def api_wallet():
    user, auth_error = require_role({"merchant"})
    if auth_error:
        return auth_error
    try:
        wallet = ensure_wallet(user["id"])
        has_debt = _merchant_has_debt(user["id"])
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        return error("تعذر تحميل المحفظة. حاول مرة أخرى.", 500, "WALLET_FAILED")
    return jsonify({
        "balance": to_number(wallet["balance"]),
        "held": to_number(wallet["frozen_balance"]),
        "has_debt": has_debt,
    })


@bp.route("/api/wallet/bank-info", methods=["GET"])
@jwt_required()
def api_wallet_bank_info():
    _user, auth_error = require_role({"merchant"})
    if auth_error:
        return auth_error
    row = db.session.execute(
        text(
            "SELECT bank_name, account_name, account_number, note "
            "FROM bank_accounts WHERE id = 1 AND is_active = true"
        )
    ).mappings().first()
    if not row:
        return error(
            "بيانات الحساب البنكي غير متاحة حالياً.", 503, "BANK_UNAVAILABLE"
        )
    return jsonify({
        "bank": row["bank_name"],
        "account_name": row["account_name"],
        "account_number": row["account_number"],
        "note": row["note"] or "",
    })


@bp.route("/api/wallet/topups", methods=["GET"])
@jwt_required()
def api_topups():
    user, auth_error = require_role({"merchant"})
    if auth_error:
        return auth_error
    rows = db.session.execute(
        text(
            TOPUP_SELECT
            + " WHERE user_id = :uid ORDER BY created_at DESC, id DESC"
        ),
        {"uid": user["id"]},
    ).mappings().all()
    return jsonify([_serialize_topup(row) for row in rows])


@bp.route("/api/wallet/topups", methods=["POST"])
@jwt_required()
def api_create_topup():
    user, auth_error = require_role({"merchant"})
    if auth_error:
        return auth_error

    amount = parse_positive_int(request.form.get("amount"))
    if amount is None or amount > MAX_MONEY:
        return error("أدخل مبلغاً صحيحاً أكبر من صفر.", 400, "INVALID_AMOUNT")

    reference = str(request.form.get("reference") or "").strip()
    if not reference:
        return error("أدخل رقم العملية المرجعي.", 400, "INVALID_REFERENCE")
    if len(reference) > 80:
        return error("رقم العملية المرجعي طويل جداً.", 400, "INVALID_REFERENCE")

    receipt = request.files.get("receipt")
    if not receipt or not receipt.filename:
        return error("أرفق صورة أو ملف إيصال التحويل.", 400, "INVALID_RECEIPT")

    try:
        upload = read_upload(receipt, RECEIPT_TYPES)
    except ValueError as exc:
        message = str(exc)
        if "2MB" in message:
            message = "حجم الإيصال أكبر من 2MB."
        elif "غير مدعوم" in message:
            message = "نوع الإيصال غير مدعوم (JPG أو PNG أو WEBP أو PDF)."
        elif "فارغ" in message:
            message = "الإيصال فارغ."
        else:
            message = "تعذر قراءة الإيصال."
        return error(message, 400, "INVALID_RECEIPT")

    try:
        row = wallet_service.create_topup(
            user["id"], amount, reference, upload
        )
    except ServiceError as exc:
        return error(exc.message, exc.status, exc.code)

    return jsonify(_serialize_topup(row)), 201


@bp.route("/api/receipts/<int:topup_id>", methods=["GET"])
@jwt_required()
def api_receipt(topup_id):
    user = current_user()
    if not user:
        return error("انتهت الجلسة. سجّل الدخول مرة أخرى.", 401, "UNAUTHORIZED")

    row = db.session.execute(
        text(
            "SELECT user_id, receipt_data, receipt_mime, receipt_name, "
            "       receipt_url, reference, created_at "
            "FROM topup_requests WHERE id = :id"
        ),
        {"id": topup_id},
    ).mappings().first()
    if not row:
        return error("الإيصال غير موجود.", 404, "NOT_FOUND")
    if user["id"] != row["user_id"] and user["role"] != "Admin":
        return error("غير مصرح بعرض هذا الإيصال.", 403, "FORBIDDEN")

    data = row["receipt_data"]
    if data is None:
        legacy_url = safe_external_url(row["receipt_url"])
        if legacy_url:
            return redirect(legacy_url)
        return error("الإيصال غير موجود.", 404, "NOT_FOUND")
    if not isinstance(data, bytes):
        data = bytes(data)
    response = send_file(
        BytesIO(data),
        mimetype=safe_media_mime(row["receipt_mime"]),
        download_name=safe_download_name(row["receipt_name"], f"receipt-{topup_id}"),
        as_attachment=False,
        max_age=0,
    )
    response.headers["Cache-Control"] = "private, no-store"
    return response


@bp.route("/api/wallet/transactions", methods=["GET"])
@jwt_required()
def api_transactions():
    user, auth_error = require_role({"merchant"})
    if auth_error:
        return auth_error
    rows = db.session.execute(
        text(
            "SELECT t.id, t.amount, t.transaction_type, t.payment_method, "
            "       t.description, t.created_at "
            "FROM transactions t "
            "JOIN wallets w ON w.id = t.wallet_id "
            "WHERE w.user_id = :uid "
            "ORDER BY t.created_at DESC, t.id DESC"
        ),
        {"uid": user["id"]},
    ).mappings().all()
    return jsonify([_serialize_transaction(row) for row in rows])


@bp.route("/api/debts", methods=["GET"])
@jwt_required()
def api_debts():
    user, auth_error = require_role({"merchant"})
    if auth_error:
        return auth_error
    rows = db.session.execute(
        text(
            "SELECT d.id, d.order_id, d.amount, d.due_date, "
            "       COALESCE(m.factory_name, u.username, 'مصنع') AS factory_name "
            "FROM debts d "
            "LEFT JOIN manufacturers m ON m.id = d.manufacturer_id "
            "LEFT JOIN users u ON u.id = d.manufacturer_id "
            "WHERE d.merchant_id = :mid AND d.paid_at IS NULL "
            "ORDER BY d.created_at ASC, d.id ASC"
        ),
        {"mid": user["id"]},
    ).mappings().all()
    return jsonify([_serialize_debt(row) for row in rows])


@bp.route("/api/debts/<int:debt_id>/pay", methods=["POST"])
@jwt_required()
def api_pay_debt(debt_id):
    user, auth_error = require_role({"merchant"})
    if auth_error:
        return auth_error

    try:
        result = order_service.pay_debt(user, debt_id)
    except ServiceError as exc:
        return error(exc.message, exc.status, exc.code)

    return jsonify(result)


@bp.route("/api/factory/wallet", methods=["GET"])
@jwt_required()
def api_factory_wallet():
    user, auth_error = require_role({"Manufacturer"})
    if auth_error:
        return auth_error
    try:
        wallet = ensure_wallet(user["id"])
        pending_total = db.session.execute(
            text(
                "SELECT COALESCE(SUM(amount), 0) FROM withdrawal_requests "
                "WHERE manufacturer_id = :mid AND status = 'pending'"
            ),
            {"mid": user["id"]},
        ).scalar_one()
        profile = db.session.execute(
            text(
                "SELECT factory_name, bank_account_name, bank_name, account_number "
                "FROM manufacturers WHERE id = :id"
            ),
            {"id": user["id"]},
        ).mappings().first()
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        return error("تعذر تحميل محفظة المصنع. حاول مرة أخرى.", 500, "WALLET_FAILED")

    bank = {
        "factory_name": profile["factory_name"] if profile else "",
        "account_name": (profile["bank_account_name"] or "") if profile else "",
        "bank_name": (profile["bank_name"] or "") if profile else "",
        "account_number": (profile["account_number"] or "") if profile else "",
    }
    available_balance = (
        wallet["balance"] - pending_total if wallet else 0
    )
    return jsonify({
        "balance": to_number(wallet["balance"]),
        "frozen_balance": to_number(wallet["frozen_balance"]),
        "available": to_number(available_balance),
        "pending_total": to_number(pending_total),
        "bank": bank,
    })


@bp.route("/api/factory/withdrawals", methods=["GET"])
@jwt_required()
def api_withdrawals():
    user, auth_error = require_role({"Manufacturer"})
    if auth_error:
        return auth_error
    rows = wallet_service.list_withdrawals_for_manufacturer(user["id"])
    return jsonify([_serialize_withdrawal(row) for row in rows])


@bp.route("/api/factory/withdrawals", methods=["POST"])
@jwt_required()
def api_create_withdrawal():
    user, auth_error = require_role({"Manufacturer"})
    if auth_error:
        return auth_error

    data = request.get_json(silent=True) or {}
    amount = parse_positive_int(data.get("amount"))
    if amount is None or amount > MAX_MONEY:
        return error("أدخل مبلغاً صحيحاً أكبر من صفر.", 400, "INVALID_AMOUNT")
    note = str(data.get("note") or "").strip()
    if len(note) > 300:
        return error("الملاحظة طويلة جداً.", 400, "INVALID_INPUT")

    try:
        row = wallet_service.create_withdrawal(user["id"], amount, note)
    except ServiceError as exc:
        return error(exc.message, exc.status, exc.code)

    return jsonify(_serialize_withdrawal(row)), 201
