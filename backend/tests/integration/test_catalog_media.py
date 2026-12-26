"""Integration tests for public catalog, categories and DB-backed media."""
from io import BytesIO

from sqlalchemy import text

from app.extensions import db
from tests.helpers import JPEG_BYTES, PNG_BYTES, WEBP_BYTES


class TestCategoriesAndCatalog:
    def test_categories(self, client, seed_data):
        response = client.get("/api/categories")
        assert response.status_code == 200
        assert response.get_json() == [
            {"id": seed_data["categories"]["food"], "name": "مواد غذائية"},
            {"id": seed_data["categories"]["drinks"], "name": "مشروبات"},
        ]

    def test_catalog_lists_active_products_sorted(self, client, seed_data):
        response = client.get("/api/catalog")
        assert response.status_code == 200
        products = response.get_json()
        # Ordered by category_id, price, id; inactive p5 is excluded, while
        # active-but-unavailable p4 remains visible with is_available=false.
        assert [p["id"] for p in products] == [
            seed_data["products"]["p4"],
            seed_data["products"]["p3"],
            seed_data["products"]["p1"],
            seed_data["products"]["p2"],
        ]
        by_id = {p["id"]: p for p in products}
        p1 = by_id[seed_data["products"]["p1"]]
        assert p1["name"] == "أرز أبيض"
        assert p1["price"] == 30000.0
        assert p1["units_per_box"] == 20
        assert p1["is_available"] is True
        assert p1["image_url"] == f"/api/product-images/{seed_data['image_id']}"
        assert p1["factory_id"] == seed_data["users"]["factory1"]
        assert p1["factory_name"] == "مصنع الاختبار الأول"

        p4 = by_id[seed_data["products"]["p4"]]
        assert p4["is_available"] is False
        assert p4["image_url"] is None

    def test_catalog_json_types(self, client, seed_data):
        products = client.get("/api/catalog").get_json()
        for product in products:
            assert isinstance(product["price"], (int, float))
            assert isinstance(product["units_per_box"], int)
            assert isinstance(product["is_available"], bool)
            assert set(product) == {
                "id",
                "name",
                "description",
                "category_id",
                "price",
                "units_per_box",
                "is_available",
                "image_url",
                "factory_id",
                "factory_name",
            }


class TestMediaEndpoints:
    def test_product_image_from_database(self, client, seed_data):
        response = client.get(f"/api/product-images/{seed_data['image_id']}")
        assert response.status_code == 200
        assert response.data == JPEG_BYTES
        assert response.mimetype == "image/jpeg"
        assert response.headers["Cache-Control"] == (
            "public, max-age=31536000, immutable"
        )

    def test_missing_product_image(self, client, seed_data):
        response = client.get("/api/product-images/999999")
        assert response.status_code == 404
        assert response.get_json()["code"] == "NOT_FOUND"

    def test_product_image_redirects_to_legacy_url(self, app, client, seed_data):
        with app.app_context():
            image_id = db.session.execute(
                text(
                    "INSERT INTO product_images "
                    "(product_id, image_url, is_primary, sort_order) "
                    "VALUES (:pid, 'https://cdn.example/legacy.jpg', false, 1) "
                    "RETURNING id"
                ),
                {"pid": seed_data["products"]["p1"]},
            ).scalar_one()
            db.session.commit()
        response = client.get(f"/api/product-images/{image_id}")
        assert response.status_code == 302
        assert response.headers["Location"] == "https://cdn.example/legacy.jpg"

    def test_logo_site_asset_from_database(self, client, seed_data):
        response = client.get("/api/site-assets/logo")
        assert response.status_code == 200
        assert response.mimetype == "image/jpeg"
        assert len(response.data) > 100
        assert response.headers["Cache-Control"] == "public, max-age=300"

    def test_custom_site_asset_and_missing(self, app, client, seed_data):
        with app.app_context():
            db.session.execute(
                text(
                    "INSERT INTO site_assets "
                    "(asset_key, file_name, mime_type, size_bytes, data) "
                    "VALUES ('banner', 'banner.png', 'image/png', :size, :data)"
                ),
                {"size": len(PNG_BYTES), "data": PNG_BYTES},
            )
            db.session.commit()
        response = client.get("/api/site-assets/banner")
        assert response.status_code == 200
        assert response.data == PNG_BYTES
        assert response.mimetype == "image/png"

        missing = client.get("/api/site-assets/does-not-exist")
        assert missing.status_code == 404
        assert missing.get_json()["code"] == "NOT_FOUND"

    def test_new_uploaded_image_is_served_from_db(
        self, app, factory1, seed_data
    ):
        response = factory1.post(
            "/api/products",
            data={
                "name": "منتج بصورة",
                "category_id": str(seed_data["categories"]["food"]),
                "price": "1000",
                "units_per_box": "4",
                "image": (BytesIO(WEBP_BYTES), "pic.webp", "image/webp"),
            },
            content_type="multipart/form-data",
        )
        assert response.status_code == 201
        image_url = response.get_json()["image_url"]
        assert image_url.startswith("/api/product-images/")
        fetched = factory1.get(image_url)
        assert fetched.status_code == 200
        assert fetched.data == WEBP_BYTES
        assert fetched.mimetype == "image/webp"
