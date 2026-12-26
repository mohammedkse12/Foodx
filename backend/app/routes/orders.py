"""Merchant order APIs: checkout, escrow and delivery acceptance."""
from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required

from ..services.errors import ServiceError
from ..services.order_service import (
    allocate_proportionally as _allocate_proportionally,
    cents as _cents,
    order_service,
)
from .api_common import (
    error,
    iso,
    parse_positive_int,
    require_role,
    to_number,
)

bp = Blueprint("orders", __name__)


def _serialize_order(row):
    return {
        "id": row["id"],
        "merchant_id": row["merchant_id"],
        "manufacturer_id": row["manufacturer_id"],
        "factory_name": row["factory_name"],
        "merchant_username": row["merchant_username"] or "",
        "total": to_number(row["total_amount"]),
        "status": row["status"],
        "payment_status": row["payment_status"],
        "held_amount": to_number(row["held_amount"]),
        "order_date": iso(row["order_date"]),
        "updated_at": iso(row["updated_at"]),
        "delivered_at": iso(row["delivered_at"]),
    }


@bp.route("/api/orders", methods=["POST"])
@jwt_required()
def api_create_order():
    user, auth_error = require_role({"merchant"})
    if auth_error:
        return auth_error

    data = request.get_json(silent=True) or {}
    payment = data.get("payment")
    if payment not in ("full", "deferred"):
        return error("طريقة الدفع غير صحيحة.", 400, "INVALID_PAYMENT")

    items = data.get("items")
    if not isinstance(items, list) or not items:
        return error("السلة فارغة.", 400, "EMPTY_ORDER")
    if len(items) > 100:
        return error("عدد عناصر الطلب كبير جداً.", 400, "INVALID_ITEMS")

    quantities = {}
    for item in items:
        if not isinstance(item, dict):
            return error("بيانات الطلب غير صحيحة.", 400, "INVALID_ITEMS")
        product_id = parse_positive_int(item.get("product_id"))
        quantity = parse_positive_int(item.get("quantity"))
        if not product_id or not quantity or quantity > 999:
            return error("بيانات الطلب غير صحيحة.", 400, "INVALID_ITEMS")
        quantities[product_id] = quantities.get(product_id, 0) + quantity
        if quantities[product_id] > 999:
            return error("بيانات الطلب غير صحيحة.", 400, "INVALID_ITEMS")

    try:
        result = order_service.create_order(user, payment, quantities)
    except ServiceError as exc:
        return error(exc.message, exc.status, exc.code)

    return jsonify({
        "orders": [
            {
                "id": order["id"],
                "factory_name": order["factory_name"],
                "total": to_number(order["total"]),
            }
            for order in result["orders"]
        ],
        "paid": to_number(result["paid"]),
        "remaining": to_number(result["remaining"]),
    }), 201


@bp.route("/api/orders/<int:order_id>/accept-delivery", methods=["POST"])
@bp.route("/api/orders/<int:order_id>/accept", methods=["POST"])
@jwt_required()
def api_accept_order_delivery(order_id):
    user, auth_error = require_role({"merchant"})
    if auth_error:
        return auth_error

    try:
        row = order_service.accept_delivery(user, order_id)
    except ServiceError as exc:
        return error(exc.message, exc.status, exc.code)

    return jsonify(_serialize_order(row))
