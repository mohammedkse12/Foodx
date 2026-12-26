"""Admin APIs: review merchant top-ups and factory withdrawals."""
from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required

from ..security import safe_external_url
from ..services.errors import ServiceError
from ..services.wallet_service import wallet_service
from .api_common import error, iso, require_role, to_number

bp = Blueprint("admin", __name__)


def _serialize_withdrawal(row):
    return {
        "id": row["id"],
        "manufacturer_id": row["manufacturer_id"],
        "factory_name": row["factory_name"],
        "username": row["username"],
        "amount": to_number(row["amount"]),
        "note": row["note"] or "",
        "status": row["status"],
        "reason": row["reason"] or "",
        "created_at": iso(row["created_at"]),
        "reviewed_at": iso(row["reviewed_at"]),
        "wallet_balance": (
            to_number(row["wallet_balance"])
            if row["wallet_balance"] is not None
            else 0
        ),
        "bank": {
            "account_name": row["bank_account_name"] or "",
            "bank_name": row["bank_name"] or "",
            "account_number": row["account_number"] or "",
        },
    }


def _serialize_topup(row):
    return {
        "id": row["id"],
        "user_id": row["user_id"],
        "username": row["username"] or "",
        "amount": to_number(row["amount"]),
        "reference": row["reference"],
        "receipt_name": row["receipt_name"],
        "receipt_url": safe_external_url(row["receipt_url"]),
        "status": row["status"],
        "reason": row["reason"] or "",
        "wallet_balance": (
            to_number(row["wallet_balance"])
            if row["wallet_balance"] is not None
            else 0
        ),
        "created_at": iso(row["created_at"]),
        "reviewed_at": iso(row["reviewed_at"]),
    }


@bp.route("/api/admin/topups", methods=["GET"])
@jwt_required()
def api_admin_topups():
    _admin, auth_error = require_role({"Admin"})
    if auth_error:
        return auth_error

    try:
        rows = wallet_service.list_admin_topups(request.args.get("status"))
    except ServiceError as exc:
        return error(exc.message, exc.status, exc.code)
    return jsonify([_serialize_topup(row) for row in rows])


@bp.route("/api/admin/topups/<int:topup_id>/review", methods=["POST"])
@jwt_required()
def api_review_topup(topup_id):
    admin, auth_error = require_role({"Admin"})
    if auth_error:
        return auth_error

    data = request.get_json(silent=True) or {}
    try:
        row = wallet_service.review_topup(
            admin,
            topup_id,
            str(data.get("decision") or ""),
            str(data.get("reason") or ""),
        )
    except ServiceError as exc:
        return error(exc.message, exc.status, exc.code)
    return jsonify(_serialize_topup(row))


@bp.route("/api/admin/withdrawals", methods=["GET"])
@jwt_required()
def api_admin_withdrawals():
    _admin, auth_error = require_role({"Admin"})
    if auth_error:
        return auth_error

    try:
        rows = wallet_service.list_admin_withdrawals(request.args.get("status"))
    except ServiceError as exc:
        return error(exc.message, exc.status, exc.code)
    return jsonify([_serialize_withdrawal(row) for row in rows])


@bp.route("/api/admin/withdrawals/<int:withdrawal_id>/review", methods=["POST"])
@jwt_required()
def api_review_withdrawal(withdrawal_id):
    admin, auth_error = require_role({"Admin"})
    if auth_error:
        return auth_error

    data = request.get_json(silent=True) or {}
    try:
        row = wallet_service.review_withdrawal(
            admin,
            withdrawal_id,
            str(data.get("decision") or ""),
            str(data.get("reason") or ""),
        )
    except ServiceError as exc:
        return error(exc.message, exc.status, exc.code)
    return jsonify(_serialize_withdrawal(row))
