"""Public catalog and factory product management API."""
from io import BytesIO

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from flask import Blueprint, jsonify, redirect, request, send_file
from flask_jwt_extended import jwt_required

from ..extensions import db
from ..security import safe_download_name, safe_external_url, safe_media_mime
from .api_common import (
    IMAGE_TYPES,
    PRODUCT_SELECT,
    error,
    fetch_product,
    parse_bool,
    parse_money,
    parse_positive_int,
    read_upload,
    require_role,
    serialize_product,
)

bp = Blueprint("catalog", __name__)


@bp.route("/api/categories", methods=["GET"])
def api_categories():
    rows = db.session.execute(
        text("SELECT id, name FROM categories ORDER BY id")
    ).mappings().all()
    return jsonify([{"id": row["id"], "name": row["name"]} for row in rows])


@bp.route("/api/catalog", methods=["GET"])
def api_catalog():
    rows = db.session.execute(
        text(
            PRODUCT_SELECT
            + " WHERE p.status = 'active' ORDER BY p.category_id, p.price, p.id"
        )
    ).mappings().all()
    return jsonify([serialize_product(row) for row in rows])


@bp.route("/api/site-assets/<asset_key>", methods=["GET"])
def api_site_asset(asset_key):
    row = db.session.execute(
        text(
            "SELECT data, mime_type, file_name, updated_at "
            "FROM site_assets WHERE asset_key = :key"
        ),
        {"key": asset_key},
    ).mappings().first()
    if not row:
        return error("المورد غير موجود.", 404, "NOT_FOUND")
    data = row["data"]
    if not isinstance(data, bytes):
        data = bytes(data)
    response = send_file(
        BytesIO(data),
        mimetype=safe_media_mime(row["mime_type"]),
        download_name=safe_download_name(row["file_name"], asset_key),
        as_attachment=False,
        max_age=300,
    )
    response.headers["Cache-Control"] = "public, max-age=300"
    return response


@bp.route("/api/product-images/<int:image_id>", methods=["GET"])
def api_product_image(image_id):
    row = db.session.execute(
        text(
            "SELECT image_data, mime_type, file_name, image_url "
            "FROM product_images WHERE id = :id"
        ),
        {"id": image_id},
    ).mappings().first()
    if not row:
        return error("الصورة غير موجودة.", 404, "NOT_FOUND")
    data = row["image_data"]
    if data is None:
        legacy_url = safe_external_url(row["image_url"])
        if legacy_url:
            return redirect(legacy_url)
        return error("الصورة غير موجودة.", 404, "NOT_FOUND")
    if not isinstance(data, bytes):
        data = bytes(data)
    response = send_file(
        BytesIO(data),
        mimetype=safe_media_mime(row["mime_type"]),
        download_name=safe_download_name(row["file_name"], f"product-{image_id}"),
        as_attachment=False,
        max_age=31536000,
    )
    response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return response


def _manufacturer_profile(user_id):
    return db.session.execute(
        text("SELECT id, factory_name FROM manufacturers WHERE id = :id"),
        {"id": user_id},
    ).mappings().first()


def _validate_product_form(form, *, partial=False):
    """Validate product form fields. Returns ``(values, error_response)``."""
    values = {}

    if "name" in form or not partial:
        name = str(form.get("name") or "").strip()
        if not name or len(name) > 100:
            return None, error("اسم المنتج مطلوب (حتى 100 حرف).", 400, "INVALID_NAME")
        values["name"] = name

    if "category_id" in form or not partial:
        category_id = parse_positive_int(form.get("category_id"))
        exists = category_id and db.session.execute(
            text("SELECT 1 FROM categories WHERE id = :id"), {"id": category_id}
        ).fetchone()
        if not exists:
            return None, error("يرجى اختيار تصنيف صحيح.", 400, "INVALID_CATEGORY")
        values["category_id"] = category_id

    if "price" in form or not partial:
        price = parse_money(form.get("price"))
        if price is None:
            return None, error("أدخل سعراً صحيحاً أكبر من صفر.", 400, "INVALID_PRICE")
        values["price"] = price

    if "units_per_box" in form or not partial:
        units = parse_positive_int(form.get("units_per_box"))
        if units is None or units > 1000000:
            return None, error(
                "عدد الوحدات في الصندوق يجب أن يكون رقماً صحيحاً أكبر من صفر.",
                400,
                "INVALID_UNITS",
            )
        values["units_per_box"] = units

    if "is_available" in form:
        available = parse_bool(form.get("is_available"))
        if available is None:
            return None, error("قيمة التوفر غير صحيحة.", 400, "INVALID_AVAILABILITY")
        values["is_available"] = available
    elif not partial:
        values["is_available"] = True

    return values, None


def _replace_product_image(product_id, upload, alt_text):
    db.session.execute(
        text("DELETE FROM product_images WHERE product_id = :id"),
        {"id": product_id},
    )
    db.session.execute(
        text(
            "INSERT INTO product_images "
            "(product_id, image_url, alt_text, sort_order, is_primary, "
            " image_data, mime_type, file_name, size_bytes, updated_at) "
            "VALUES (:product_id, NULL, :alt_text, 0, true, "
            "        :image_data, :mime_type, :file_name, :size_bytes, "
            "        CURRENT_TIMESTAMP)"
        ),
        {
            "product_id": product_id,
            "alt_text": alt_text,
            "image_data": upload["data"],
            "mime_type": upload["mime_type"],
            "file_name": upload["file_name"],
            "size_bytes": upload["size_bytes"],
        },
    )


@bp.route("/api/products", methods=["GET"])
@jwt_required()
def api_factory_products():
    user, auth_error = require_role({"Manufacturer"})
    if auth_error:
        return auth_error

    rows = db.session.execute(
        text(PRODUCT_SELECT + " WHERE p.manufacturer_id = :uid ORDER BY p.id"),
        {"uid": user["id"]},
    ).mappings().all()
    return jsonify([serialize_product(row) for row in rows])


@bp.route("/api/products", methods=["POST"])
@jwt_required()
def api_create_product():
    user, auth_error = require_role({"Manufacturer"})
    if auth_error:
        return auth_error
    if not _manufacturer_profile(user["id"]):
        return error("حساب المصنع غير مكتمل.", 403, "MANUFACTURER_PROFILE_MISSING")

    values, validation_error = _validate_product_form(request.form)
    if validation_error:
        return validation_error

    image = request.files.get("image")
    image_upload = None
    if image and image.filename:
        try:
            image_upload = read_upload(image, IMAGE_TYPES)
        except ValueError as exc:
            return error(str(exc), 400, "INVALID_IMAGE")
    try:
        product_id = db.session.execute(
            text(
                "INSERT INTO products "
                "(category_id, manufacturer_id, name, price, status, "
                " units_per_box, is_available) "
                "VALUES (:category_id, :manufacturer_id, :name, :price, 'active', "
                "        :units_per_box, :is_available) "
                "RETURNING id"
            ),
            {
                **values,
                "manufacturer_id": user["id"],
            },
        ).scalar_one()

        if image_upload:
            _replace_product_image(product_id, image_upload, values["name"])

        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        return error("تعذر حفظ المنتج. حاول مرة أخرى.", 500, "SAVE_FAILED")

    return jsonify(fetch_product(product_id)), 201


@bp.route("/api/products/<int:product_id>", methods=["PUT"])
@jwt_required()
def api_update_product(product_id):
    user, auth_error = require_role({"Manufacturer"})
    if auth_error:
        return auth_error

    owned = db.session.execute(
        text(
            "SELECT id, name, manufacturer_id FROM products WHERE id = :id"
        ),
        {"id": product_id},
    ).mappings().first()
    if not owned or owned["manufacturer_id"] != user["id"]:
        return error("المنتج غير موجود.", 404, "NOT_FOUND")

    values, validation_error = _validate_product_form(request.form, partial=True)
    if validation_error:
        return validation_error

    image = request.files.get("image")
    image_upload = None
    if image and image.filename:
        try:
            image_upload = read_upload(image, IMAGE_TYPES)
        except ValueError as exc:
            return error(str(exc), 400, "INVALID_IMAGE")

    if not values and not image_upload:
        return jsonify(fetch_product(product_id))

    try:
        if values:
            assignments = ", ".join(
                f"{column} = :{column}" for column in values
            )
            db.session.execute(
                text(
                    f"UPDATE products SET {assignments}, "
                    "updated_at = CURRENT_TIMESTAMP WHERE id = :product_id"
                ),
                {**values, "product_id": product_id},
            )

        if image_upload:
            alt_text = values.get("name") or owned.get("name") or ""
            _replace_product_image(product_id, image_upload, alt_text)

        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        return error("تعذر تحديث المنتج. حاول مرة أخرى.", 500, "SAVE_FAILED")

    return jsonify(fetch_product(product_id))


@bp.route("/api/products/<int:product_id>/availability", methods=["PATCH"])
@jwt_required()
def api_set_product_availability(product_id):
    user, auth_error = require_role({"Manufacturer"})
    if auth_error:
        return auth_error

    owned = db.session.execute(
        text("SELECT id, manufacturer_id FROM products WHERE id = :id"),
        {"id": product_id},
    ).mappings().first()
    if not owned or owned["manufacturer_id"] != user["id"]:
        return error("المنتج غير موجود.", 404, "NOT_FOUND")

    data = request.get_json(silent=True) or {}
    available = parse_bool(data.get("is_available"))
    if available is None:
        return error("قيمة التوفر غير صحيحة.", 400, "INVALID_AVAILABILITY")

    try:
        db.session.execute(
            text(
                "UPDATE products SET is_available = :available, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = :id"
            ),
            {"available": available, "id": product_id},
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        return error("تعذر تحديث حالة المنتج. حاول مرة أخرى.", 500, "SAVE_FAILED")

    return jsonify(fetch_product(product_id))


@bp.route("/api/products/<int:product_id>", methods=["DELETE"])
@jwt_required()
def api_delete_product(product_id):
    user, auth_error = require_role({"Manufacturer"})
    if auth_error:
        return auth_error

    owned = db.session.execute(
        text("SELECT id, manufacturer_id FROM products WHERE id = :id"),
        {"id": product_id},
    ).mappings().first()
    if not owned or owned["manufacturer_id"] != user["id"]:
        return error("المنتج غير موجود.", 404, "NOT_FOUND")

    try:
        db.session.execute(
            text("DELETE FROM products WHERE id = :id"), {"id": product_id}
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        return error("تعذر حذف المنتج. حاول مرة أخرى.", 500, "DELETE_FAILED")

    return "", 204
