"""Shared helpers for FoodX unit and integration tests."""
from sqlalchemy import text
from werkzeug.security import generate_password_hash

from app.extensions import db

PASSWORD = "Password123"
PASSWORD_HASH = generate_password_hash(PASSWORD)

JPEG_BYTES = b"\xff\xd8\xff\xe0seed-product-image"
PNG_BYTES = b"\x89PNG\r\n\x1a\nseed-png-image"
WEBP_BYTES = b"RIFF\x00\x00\x00\x00WEBPseed-webp"
PDF_BYTES = b"%PDF-1.4 seed-receipt"


class ApiClient:
    """Flask test-client wrapper that adds JWT CSRF headers automatically."""

    def __init__(self, app):
        self.app = app
        self.client = app.test_client()

    def _headers(self, headers=None):
        merged = dict(headers or {})
        cookie = self.client.get_cookie("csrf_access_token")
        if cookie and "X-CSRF-TOKEN" not in merged:
            merged["X-CSRF-TOKEN"] = cookie.value
        return merged

    def request(self, method, path, **kwargs):
        headers = self._headers(kwargs.pop("headers", None))
        return self.client.open(path, method=method, headers=headers, **kwargs)

    def get(self, path, **kwargs):
        return self.request("GET", path, **kwargs)

    def post(self, path, **kwargs):
        return self.request("POST", path, **kwargs)

    def put(self, path, **kwargs):
        return self.request("PUT", path, **kwargs)

    def patch(self, path, **kwargs):
        return self.request("PATCH", path, **kwargs)

    def delete(self, path, **kwargs):
        return self.request("DELETE", path, **kwargs)

    def pending(self):
        with self.client.session_transaction() as sess:
            return {
                "signup": sess.get("pending_signup"),
                "login": sess.get("pending_login"),
            }

    def set_pending(self, key, value):
        with self.client.session_transaction() as sess:
            sess[key] = value

    def login(self, identifier, password=PASSWORD):
        response = self.client.post(
            "/api/auth/login",
            json={"user_id": identifier, "password": password},
        )
        assert response.status_code == 200, response.get_data(as_text=True)
        pending = self.pending()["login"]
        assert pending is not None
        response = self.client.post(
            "/api/auth/verify-otp", json={"otp": pending["otp_code"]}
        )
        assert response.status_code == 200, response.get_data(as_text=True)
        return response.json["user"]

    def login_pending(self, identifier, password=PASSWORD):
        response = self.client.post(
            "/api/auth/login",
            json={"user_id": identifier, "password": password},
        )
        assert response.status_code == 200, response.get_data(as_text=True)
        return response

    def signup_pending(self, path, payload):
        response = self.client.post(path, json=payload)
        assert response.status_code == 200, response.get_data(as_text=True)
        return response


def seed_base(app):
    """Insert a small but complete dataset for integration tests."""
    with app.app_context():
        def insert(sql, params=None):
            return db.session.execute(text(sql), params or {}).scalar_one()

        cat_food = insert(
            "INSERT INTO categories (name, description) VALUES (:n, :d) RETURNING id",
            {"n": "مواد غذائية", "d": "مواد غذائية أساسية"},
        )
        cat_drinks = insert(
            "INSERT INTO categories (name, description) VALUES (:n, :d) RETURNING id",
            {"n": "مشروبات", "d": "مشروبات ومياه"},
        )

        def insert_user(username, role, email=None, phone="0912345678"):
            return insert(
                "INSERT INTO users (username, email, password, role, phone) "
                "VALUES (:u, :e, :p, :r, :ph) RETURNING id",
                {
                    "u": username,
                    "e": email or f"{username}@test.local",
                    "p": PASSWORD_HASH,
                    "r": role,
                    "ph": phone,
                },
            )

        merchant = insert_user("test_merchant", "merchant", phone="0912345678")
        db.session.execute(
            text(
                "INSERT INTO merchants (id, shipping_address, nationa_num) "
                "VALUES (:id, 'عنوان التاجر', 123456789)"
            ),
            {"id": merchant},
        )

        merchant2 = insert_user("test_merchant2", "merchant", phone="0912345679")
        db.session.execute(
            text(
                "INSERT INTO merchants (id, shipping_address, nationa_num) "
                "VALUES (:id, 'عنوان التاجر الثاني', 123456788)"
            ),
            {"id": merchant2},
        )

        def insert_factory(username, factory_name, bank_name, account_name, account_number):
            uid = insert_user(username, "Manufacturer", phone="0912345680")
            db.session.execute(
                text(
                    "INSERT INTO manufacturers "
                    "(id, commercial_register, address, have_cars, factory_name, "
                    " bank_account_name, bank_name, account_number) "
                    "VALUES (:id, :cr, :addr, true, :fn, :an, :bn, :acct)"
                ),
                {
                    "id": uid,
                    "cr": account_number or "0000000",
                    "addr": "عنوان المصنع",
                    "fn": factory_name,
                    "an": account_name,
                    "bn": bank_name,
                    "acct": account_number,
                },
            )
            return uid

        factory1 = insert_factory(
            "test_factory_one",
            "مصنع الاختبار الأول",
            "بنك الاختبار",
            "اسم حساب المصنع الأول",
            "1234567",
        )
        factory2 = insert_factory(
            "test_factory_two",
            "مصنع الاختبار الثاني",
            None,
            None,
            None,
        )
        factory3 = insert_factory(
            "test_factory_three",
            "مصنع الاختبار الثالث",
            "بنك آخر",
            "اسم حساب المصنع الثالث",
            "3333333",
        )

        admin = insert_user("test_admin", "Admin", phone="0912345682")
        db.session.execute(
            text("INSERT INTO admins (id) VALUES (:id) ON CONFLICT (id) DO NOTHING"),
            {"id": admin},
        )

        db.session.execute(
            text("UPDATE wallets SET balance = 200000 WHERE user_id = :id"),
            {"id": merchant},
        )
        db.session.execute(
            text("UPDATE wallets SET balance = 0 WHERE user_id = :id"),
            {"id": merchant2},
        )

        def insert_product(
            manufacturer_id,
            category_id,
            name,
            price,
            units=10,
            available=True,
            status="active",
        ):
            return insert(
                "INSERT INTO products "
                "(category_id, manufacturer_id, name, price, status, units_per_box, is_available) "
                "VALUES (:cid, :mid, :name, :price, :status, :units, :available) "
                "RETURNING id",
                {
                    "cid": category_id,
                    "mid": manufacturer_id,
                    "name": name,
                    "price": price,
                    "status": status,
                    "units": units,
                    "available": available,
                },
            )

        p1 = insert_product(factory1, cat_food, "أرز أبيض", 30000, 20, True)
        p2 = insert_product(factory1, cat_drinks, "عصير مانجو", 45000, 10, True)
        p3 = insert_product(factory2, cat_food, "سكر ناعم", 10000, 5, True)
        p4 = insert_product(factory1, cat_food, "منتج غير متاح", 5000, 1, False)
        p5 = insert_product(factory2, cat_drinks, "منتج غير نشط", 20000, 1, True, "inactive")

        image_id = insert(
            "INSERT INTO product_images "
            "(product_id, image_url, alt_text, sort_order, is_primary, "
            " image_data, mime_type, file_name, size_bytes, updated_at) "
            "VALUES (:pid, NULL, :alt, 0, true, :data, 'image/jpeg', "
            "        'seed.jpg', :size, CURRENT_TIMESTAMP) RETURNING id",
            {
                "pid": p1,
                "alt": "أرز أبيض",
                "data": JPEG_BYTES,
                "size": len(JPEG_BYTES),
            },
        )

        db.session.commit()
        return {
            "categories": {"food": cat_food, "drinks": cat_drinks},
            "users": {
                "merchant": merchant,
                "merchant2": merchant2,
                "factory1": factory1,
                "factory2": factory2,
                "factory3": factory3,
                "admin": admin,
            },
            "products": {
                "p1": p1,
                "p2": p2,
                "p3": p3,
                "p4": p4,
                "p5": p5,
            },
            "image_id": image_id,
        }
