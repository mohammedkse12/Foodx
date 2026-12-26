"""Integration tests for factory product CRUD, images and availability."""
from io import BytesIO

import pytest
from sqlalchemy import text

from app.extensions import db
from tests.helpers import (
    JPEG_BYTES,
    PNG_BYTES,
    PASSWORD,
    PASSWORD_HASH,
    WEBP_BYTES,
    ApiClient,
)


def valid_form(seed_data, **overrides):
    form = {
        "name": "منتج جديد",
        "category_id": str(seed_data["categories"]["food"]),
        "price": "1500.50",
        "units_per_box": "12",
    }
    form.update(overrides)
    return form


def without(form, *keys):
    result = dict(form)
    for key in keys:
        result.pop(key, None)
    return result


def product_count(app):
    with app.app_context():
        return db.session.execute(
            text("SELECT COUNT(*) FROM products")
        ).scalar_one()


class TestProductRoleGuards:
    def test_anonymous_gets_401_on_all_product_endpoints(self, client, seed_data):
        p1 = seed_data["products"]["p1"]
        calls = [
            ("get", "/api/products", {}),
            ("post", "/api/products", {"data": {}}),
            ("put", f"/api/products/{p1}", {"data": {}}),
            ("patch", f"/api/products/{p1}/availability", {"json": {"is_available": False}}),
            ("delete", f"/api/products/{p1}", {}),
        ]
        for method, path, kwargs in calls:
            response = getattr(client, method)(path, **kwargs)
            assert response.status_code == 401, (method, path, response.get_data())
            assert response.is_json
            assert response.get_json()["ok"] is False

    @pytest.mark.parametrize("role_fixture", ["merchant", "admin"])
    def test_non_manufacturer_gets_403(
        self, request, role_fixture, seed_data
    ):
        actor = request.getfixturevalue(role_fixture)
        p1 = seed_data["products"]["p1"]
        checks = [
            actor.get("/api/products"),
            actor.post("/api/products", data=valid_form(seed_data),
                       content_type="multipart/form-data"),
            actor.put(f"/api/products/{p1}", data={"name": "hack"},
                      content_type="multipart/form-data"),
            actor.patch(
                f"/api/products/{p1}/availability", json={"is_available": False}
            ),
            actor.delete(f"/api/products/{p1}"),
        ]
        for response in checks:
            assert response.status_code == 403
            assert response.get_json()["code"] == "FORBIDDEN"

    def test_missing_manufacturer_profile_blocks_create(
        self, app, seed_data
    ):
        with app.app_context():
            db.session.execute(
                text(
                    "INSERT INTO users (username, email, password, role) "
                    "VALUES ('ghost_factory', 'ghost@test.local', :p, 'Manufacturer')"
                ),
                {"p": PASSWORD_HASH},
            )
            db.session.commit()
        actor = ApiClient(app)
        login = actor.login("ghost_factory", PASSWORD)
        assert login["role"] == "Manufacturer"
        response = actor.post(
            "/api/products",
            data=valid_form(seed_data),
            content_type="multipart/form-data",
        )
        assert response.status_code == 403
        assert response.get_json()["code"] == "MANUFACTURER_PROFILE_MISSING"


class TestProductListing:
    def test_factory_sees_only_own_products(self, factory1, factory2, seed_data):
        response = factory1.get("/api/products")
        assert response.status_code == 200
        products = response.get_json()
        assert [p["id"] for p in products] == [
            seed_data["products"]["p1"],
            seed_data["products"]["p2"],
            seed_data["products"]["p4"],
        ]
        assert products[0]["image_url"].startswith("/api/product-images/")

        other = factory2.get("/api/products")
        assert other.status_code == 200
        assert [p["id"] for p in other.get_json()] == [
            seed_data["products"]["p3"],
            seed_data["products"]["p5"],
        ]


class TestCreateProduct:
    def test_validation_errors(self, app, factory1, seed_data):
        base = valid_form(seed_data)
        cases = [
            (without(base, "name"), "INVALID_NAME"),
            ({**base, "name": "   "}, "INVALID_NAME"),
            ({**base, "name": "x" * 101}, "INVALID_NAME"),
            (without(base, "category_id"), "INVALID_CATEGORY"),
            ({**base, "category_id": "abc"}, "INVALID_CATEGORY"),
            ({**base, "category_id": "0"}, "INVALID_CATEGORY"),
            ({**base, "category_id": "99999"}, "INVALID_CATEGORY"),
            (without(base, "price"), "INVALID_PRICE"),
            ({**base, "price": "0"}, "INVALID_PRICE"),
            ({**base, "price": "0.001"}, "INVALID_PRICE"),
            ({**base, "price": "-5"}, "INVALID_PRICE"),
            ({**base, "price": "abc"}, "INVALID_PRICE"),
            (without(base, "units_per_box"), "INVALID_UNITS"),
            ({**base, "units_per_box": "0"}, "INVALID_UNITS"),
            ({**base, "units_per_box": "-1"}, "INVALID_UNITS"),
            ({**base, "units_per_box": "1000001"}, "INVALID_UNITS"),
            ({**base, "units_per_box": "1.5"}, "INVALID_UNITS"),
            ({**base, "is_available": "maybe"}, "INVALID_AVAILABILITY"),
        ]
        before = product_count(app)
        for form, code in cases:
            response = factory1.post(
                "/api/products", data=form, content_type="multipart/form-data"
            )
            assert response.status_code == 400, form
            assert response.get_json()["code"] == code, form
        assert product_count(app) == before

    def test_create_without_image_defaults(self, app, factory1, seed_data):
        response = factory1.post(
            "/api/products",
            data=valid_form(seed_data, name="  منتج بدون صورة  "),
            content_type="multipart/form-data",
        )
        assert response.status_code == 201
        product = response.get_json()
        assert product["name"] == "منتج بدون صورة"
        assert product["category_id"] == seed_data["categories"]["food"]
        assert product["price"] == 1500.5
        assert product["units_per_box"] == 12
        assert product["is_available"] is True
        assert product["image_url"] is None
        assert product["factory_id"] == seed_data["users"]["factory1"]
        assert product["factory_name"] == "مصنع الاختبار الأول"

        with app.app_context():
            row = db.session.execute(
                text("SELECT status, description FROM products WHERE id = :id"),
                {"id": product["id"]},
            ).mappings().one()
            assert row["status"] == "active"
            assert row["description"] is None

    def test_create_with_availability_false(self, factory1, seed_data):
        response = factory1.post(
            "/api/products",
            data=valid_form(seed_data, is_available="false"),
            content_type="multipart/form-data",
        )
        assert response.status_code == 201
        assert response.get_json()["is_available"] is False

    @pytest.mark.parametrize("filename,data,content_type,mime", [
        ("photo.jpg", JPEG_BYTES, "image/jpeg", "image/jpeg"),
        ("PHOTO.JPG", JPEG_BYTES, "image/jpeg", "image/jpeg"),
        ("photo.png", PNG_BYTES, "image/png", "image/png"),
        ("photo.webp", WEBP_BYTES, "image/webp", "image/webp"),
    ])
    def test_create_with_image_formats(
        self, app, factory1, seed_data, filename, data, content_type, mime
    ):
        response = factory1.post(
            "/api/products",
            data={
                **valid_form(seed_data, name="منتج مصور"),
                "image": (BytesIO(data), filename, content_type),
            },
            content_type="multipart/form-data",
        )
        assert response.status_code == 201, response.get_data(as_text=True)
        product = response.get_json()
        assert product["image_url"].startswith("/api/product-images/")
        image_id = int(product["image_url"].rsplit("/", 1)[-1])

        served = factory1.get(product["image_url"])
        assert served.status_code == 200
        assert served.data == data
        assert served.mimetype == mime

        with app.app_context():
            row = db.session.execute(
                text(
                    "SELECT product_id, image_url, alt_text, is_primary, "
                    "       image_data, mime_type, file_name, size_bytes, sort_order "
                    "FROM product_images WHERE id = :id"
                ),
                {"id": image_id},
            ).mappings().one()
            assert row["product_id"] == product["id"]
            assert row["image_url"] is None
            assert row["alt_text"] == "منتج مصور"
            assert bool(row["is_primary"]) is True
            assert bytes(row["image_data"]) == data
            assert row["mime_type"] == mime
            assert row["file_name"] == filename
            assert row["size_bytes"] == len(data)
            assert row["sort_order"] == 0

    def test_invalid_images_rejected(self, app, factory1, seed_data):
        base = valid_form(seed_data)
        cases = [
            ({**base, "image": (BytesIO(b"hello"), "note.txt", "text/plain")}),
            ({**base, "image": (BytesIO(PNG_BYTES), "spoof.jpg", "image/jpeg")}),
            ({**base, "image": (BytesIO(PNG_BYTES), "spoof.jpg", "image/png")}),
            ({**base, "image": (BytesIO(b""), "empty.png", "image/png")}),
            ({**base, "image": (BytesIO(PNG_BYTES + b"x" * (2 * 1024 * 1024)),
                                 "big.png", "image/png")}),
        ]
        before = product_count(app)
        for data in cases:
            response = factory1.post(
                "/api/products", data=data, content_type="multipart/form-data"
            )
            assert response.status_code == 400, response.get_data(as_text=True)
            assert response.get_json()["code"] == "INVALID_IMAGE"
        assert product_count(app) == before


class TestUpdateProduct:
    def test_partial_update_and_empty_update(self, factory1, seed_data):
        p1 = seed_data["products"]["p1"]
        response = factory1.put(
            f"/api/products/{p1}",
            data={"price": "32000", "name": "  أرز فاخر  "},
            content_type="multipart/form-data",
        )
        assert response.status_code == 200
        product = response.get_json()
        assert product["name"] == "أرز فاخر"
        assert product["price"] == 32000.0
        # Fields not supplied stay unchanged.
        assert product["category_id"] == seed_data["categories"]["food"]
        assert product["units_per_box"] == 20
        assert product["is_available"] is True

        second = factory1.put(
            f"/api/products/{p1}",
            data={"units_per_box": "25"},
            content_type="multipart/form-data",
        )
        assert second.status_code == 200
        assert second.get_json()["units_per_box"] == 25
        assert second.get_json()["price"] == 32000.0

        empty = factory1.put(
            f"/api/products/{p1}",
            data={},
            content_type="multipart/form-data",
        )
        assert empty.status_code == 200
        assert empty.get_json()["units_per_box"] == 25

    def test_update_validation_and_ownership(self, factory1, factory2, seed_data):
        p1 = seed_data["products"]["p1"]
        invalid = factory1.put(
            f"/api/products/{p1}",
            data={"category_id": "99999"},
            content_type="multipart/form-data",
        )
        assert invalid.status_code == 400
        assert invalid.get_json()["code"] == "INVALID_CATEGORY"

        invalid_price = factory1.put(
            f"/api/products/{p1}",
            data={"price": "abc"},
            content_type="multipart/form-data",
        )
        assert invalid_price.status_code == 400
        assert invalid_price.get_json()["code"] == "INVALID_PRICE"

        unchanged = factory1.get("/api/products").get_json()[0]
        assert unchanged["name"] == "أرز أبيض"
        assert unchanged["price"] == 30000.0

        other = factory2.put(
            f"/api/products/{p1}",
            data={"name": "hack"},
            content_type="multipart/form-data",
        )
        assert other.status_code == 404
        assert other.get_json()["code"] == "NOT_FOUND"
        missing = factory1.put(
            "/api/products/999999",
            data={"name": "x"},
            content_type="multipart/form-data",
        )
        assert missing.status_code == 404

    def test_replace_image_and_remove_old_image(self, app, factory1, seed_data):
        created = factory1.post(
            "/api/products",
            data={
                **valid_form(seed_data, name="منتج للاستبدال"),
                "image": (BytesIO(PNG_BYTES), "first.png", "image/png"),
            },
            content_type="multipart/form-data",
        )
        assert created.status_code == 201
        product_id = created.get_json()["id"]
        old_url = created.get_json()["image_url"]

        # Insert an unrelated image so SQLite does not reuse the deleted id.
        with app.app_context():
            db.session.execute(
                text(
                    "INSERT INTO product_images "
                    "(product_id, image_url, alt_text, is_primary, image_data, "
                    " mime_type, file_name, size_bytes, updated_at) "
                    "VALUES (:pid, NULL, 'dummy', false, :data, 'image/jpeg', "
                    "        'dummy.jpg', :size, CURRENT_TIMESTAMP)"
                ),
                {
                    "pid": seed_data["products"]["p2"],
                    "data": JPEG_BYTES,
                    "size": len(JPEG_BYTES),
                },
            )
            db.session.commit()

        updated = factory1.put(
            f"/api/products/{product_id}",
            data={"image": (BytesIO(JPEG_BYTES), "second.jpg", "image/jpeg")},
            content_type="multipart/form-data",
        )
        assert updated.status_code == 200
        new_url = updated.get_json()["image_url"]
        assert new_url != old_url

        assert factory1.get(old_url).status_code == 404
        served = factory1.get(new_url)
        assert served.status_code == 200
        assert served.data == JPEG_BYTES
        assert served.mimetype == "image/jpeg"

        with app.app_context():
            rows = db.session.execute(
                text(
                    "SELECT alt_text, file_name, mime_type FROM product_images "
                    "WHERE product_id = :pid"
                ),
                {"pid": product_id},
            ).mappings().all()
            assert len(rows) == 1
            assert rows[0]["alt_text"] == "منتج للاستبدال"
            assert rows[0]["file_name"] == "second.jpg"
            assert rows[0]["mime_type"] == "image/jpeg"

    def test_update_with_invalid_image(self, factory1, seed_data):
        p1 = seed_data["products"]["p1"]
        old_url = factory1.get("/api/products").get_json()[0]["image_url"]
        response = factory1.put(
            f"/api/products/{p1}",
            data={"image": (BytesIO(PNG_BYTES), "fake.jpg", "image/jpeg")},
            content_type="multipart/form-data",
        )
        assert response.status_code == 400
        assert response.get_json()["code"] == "INVALID_IMAGE"
        current = factory1.get("/api/products").get_json()[0]
        assert current["image_url"] == old_url


class TestProductAvailability:
    def test_toggle_availability(self, app, factory1, factory2, seed_data):
        p1 = seed_data["products"]["p1"]

        response = factory1.patch(
            f"/api/products/{p1}/availability", json={"is_available": False}
        )
        assert response.status_code == 200
        assert response.get_json()["is_available"] is False

        response = factory1.patch(
            f"/api/products/{p1}/availability", json={"is_available": "true"}
        )
        assert response.status_code == 200
        assert response.get_json()["is_available"] is True

        response = factory1.patch(
            f"/api/products/{p1}/availability", json={"is_available": 0}
        )
        assert response.status_code == 200
        assert response.get_json()["is_available"] is False

        with app.app_context():
            stored = db.session.execute(
                text("SELECT is_available FROM products WHERE id = :id"),
                {"id": p1},
            ).scalar_one()
            assert not bool(stored)

        for payload in ({}, {"is_available": "maybe"}, {"is_available": []}):
            invalid = factory1.patch(
                f"/api/products/{p1}/availability", json=payload
            )
            assert invalid.status_code == 400
            assert invalid.get_json()["code"] == "INVALID_AVAILABILITY"

        assert factory2.patch(
            f"/api/products/{p1}/availability", json={"is_available": True}
        ).status_code == 404
        assert factory1.patch(
            "/api/products/999999/availability", json={"is_available": True}
        ).status_code == 404


class TestDeleteProduct:
    def test_delete_own_product_cascades_image(
        self, app, factory1, factory2, seed_data
    ):
        p1 = seed_data["products"]["p1"]
        image_id = seed_data["image_id"]
        assert factory2.delete(f"/api/products/{p1}").status_code == 404

        response = factory1.delete(f"/api/products/{p1}")
        assert response.status_code == 204
        assert response.data == b""

        with app.app_context():
            assert db.session.execute(
                text("SELECT 1 FROM products WHERE id = :id"), {"id": p1}
            ).fetchone() is None
            assert db.session.execute(
                text("SELECT 1 FROM product_images WHERE id = :id"), {"id": image_id}
            ).fetchone() is None

        assert factory1.get(f"/api/product-images/{image_id}").status_code == 404
        assert p1 not in [p["id"] for p in factory1.get("/api/catalog").get_json()]
        assert p1 not in [
            p["id"] for p in factory1.get("/api/products").get_json()
        ]

    def test_delete_missing_product(self, factory1):
        response = factory1.delete("/api/products/999999")
        assert response.status_code == 404
        assert response.get_json()["code"] == "NOT_FOUND"
