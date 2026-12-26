"""Unit tests for shared API helpers, validation and upload handling."""
from datetime import datetime, timezone
from decimal import Decimal
from io import BytesIO

import pytest
from sqlalchemy import text
from werkzeug.datastructures import FileStorage

from app.extensions import db
from app.routes import api_common
from app.routes.api_common import (
    IMAGE_TYPES,
    MAX_MONEY,
    MAX_UPLOAD_BYTES,
    RECEIPT_TYPES,
    _sniff_mime,
    credit_wallet,
    ensure_wallet,
    error,
    fetch_product,
    insert_transaction,
    iso,
    lock_clause,
    parse_bool,
    parse_money,
    parse_positive_int,
    read_upload,
    serialize_product,
    to_number,
)


def _file(data, filename="file.bin", content_type=None):
    return FileStorage(BytesIO(data), filename=filename, content_type=content_type)


class TestNumberHelpers:
    def test_to_number(self):
        assert to_number(None) is None
        assert to_number(Decimal("12.50")) == 12.5
        assert isinstance(to_number(Decimal("1")), float)
        assert to_number(7) == 7

    def test_iso(self):
        assert iso(None) is None
        assert iso("2024-01-01") == "2024-01-01"
        naive = datetime(2024, 1, 2, 3, 4, 5)
        assert iso(naive) == "2024-01-02T03:04:05+00:00"
        aware = datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
        assert iso(aware) == "2024-01-02T03:04:05+00:00"

    def test_error_payload(self, app):
        with app.app_context():
            response, status = error("boom", 409, "CONFLICT")
            assert status == 409
            assert response.get_json() == {
                "ok": False,
                "message": "boom",
                "code": "CONFLICT",
            }
            response, status = error("plain", 400)
            assert status == 400
            assert response.get_json() == {"ok": False, "message": "plain"}


class TestParsePositiveInt:
    @pytest.mark.parametrize("value,expected", [
        (1, 1),
        ("1", 1),
        (" 42 ", 42),
        ("0", None),
        ("-3", None),
        ("1.5", None),
        ("abc", None),
        ("", None),
        (0, None),
        (-1, None),
        (5.0, 5),
        (5.5, None),
        (True, None),
        (False, None),
        (None, None),
        ([], None),
        ({"a": 1}, None),
    ])
    def test_values(self, value, expected):
        assert parse_positive_int(value) == expected

    def test_unicode_digits_accepted(self):
        # Python's \d matches Unicode decimal digits, so Arabic-Indic digits parse.
        assert parse_positive_int("١٢") == 12


class TestParseMoney:
    @pytest.mark.parametrize("value,expected", [
        ("100", Decimal("100.00")),
        ("0.01", Decimal("0.01")),
        ("0.015", Decimal("0.02")),
        ("0.004", None),
        ("0", None),
        ("0.00", None),
        ("-5", None),
        ("  12.3  ", Decimal("12.30")),
        (10, Decimal("10.00")),
        (10.5, Decimal("10.50")),
        ("NaN", None),
        ("Infinity", None),
        ("-Infinity", None),
        ("abc", None),
        ("", None),
        (None, None),
        (True, None),
        (False, None),
        ("9999999999.99", Decimal("9999999999.99")),
        ("10000000000.00", None),
    ])
    def test_values(self, value, expected):
        assert parse_money(value) == expected

    def test_max_money_constant(self):
        assert MAX_MONEY == Decimal("9999999999.99")


class TestParseBool:
    @pytest.mark.parametrize("value,expected", [
        (True, True),
        (False, False),
        (1, True),
        (0, False),
        (2, None),
        (-1, None),
        ("true", True),
        ("TRUE", True),
        (" on ", True),
        ("yes", True),
        ("1", True),
        ("false", False),
        ("False", False),
        ("off", False),
        ("no", False),
        ("0", False),
        ("maybe", None),
        ("", None),
        (None, None),
        ([], None),
        (1.0, None),
    ])
    def test_values(self, value, expected):
        assert parse_bool(value) == expected


class TestProductHelpers:
    def test_serialize_product(self):
        row = {
            "id": 3,
            "name": "أرز",
            "description": None,
            "category_id": 1,
            "price": Decimal("1250.50"),
            "units_per_box": None,
            "is_available": 1,
            "image_url": "/api/product-images/9",
            "manufacturer_id": 7,
            "factory_name": "مصنع",
        }
        result = serialize_product(row)
        assert result == {
            "id": 3,
            "name": "أرز",
            "description": None,
            "category_id": 1,
            "price": 1250.5,
            "units_per_box": 1,
            "is_available": True,
            "image_url": "/api/product-images/9",
            "factory_id": 7,
            "factory_name": "مصنع",
        }

    def test_fetch_product_missing(self, app):
        with app.app_context():
            assert fetch_product(999999) is None

    def test_fetch_product_seeded(self, app, seed_data):
        with app.app_context():
            product = fetch_product(seed_data["products"]["p1"])
            assert product is not None
            assert product["image_url"].startswith("/api/product-images/")
            assert product["factory_name"] == "مصنع الاختبار الأول"

    def test_lock_clause_sqlite(self, app):
        with app.app_context():
            assert db.engine.dialect.name == "sqlite"
            assert lock_clause() == ""


class TestWalletHelpers:
    def test_ensure_wallet_creates_once(self, app, seed_data):
        with app.app_context():
            first = ensure_wallet(seed_data["users"]["merchant2"])
            second = ensure_wallet(seed_data["users"]["merchant2"])
            assert first["id"] == second["id"]
            assert first["user_id"] == seed_data["users"]["merchant2"]
            assert Decimal(str(first["balance"])) == Decimal("0")

    def test_ensure_wallet_creates_missing_for_non_admin(self, app):
        with app.app_context():
            user_id = db.session.execute(
                text(
                    "INSERT INTO users (username, email, password, role) "
                    "VALUES ('nowallet', 'nowallet@test.local', 'x', 'merchant') "
                    "RETURNING id"
                )
            ).scalar_one()
            # The SQLite schema trigger already created a wallet; remove it to
            # exercise the on-demand helper path.
            db.session.execute(
                text("DELETE FROM wallets WHERE user_id = :uid"), {"uid": user_id}
            )
            assert db.session.execute(
                text("SELECT 1 FROM wallets WHERE user_id = :uid"), {"uid": user_id}
            ).fetchone() is None
            wallet = ensure_wallet(user_id)
            assert wallet["user_id"] == user_id
            assert Decimal(str(wallet["balance"])) == Decimal("0")

    def test_ensure_wallet_rejects_admin(self, app, seed_data):
        with app.app_context():
            with pytest.raises(ValueError, match="admins do not have wallets"):
                ensure_wallet(seed_data["users"]["admin"])

    def test_ensure_wallet_rejects_missing_user(self, app):
        with app.app_context():
            with pytest.raises(ValueError, match="user not found"):
                ensure_wallet(987654)

    def test_credit_wallet(self, app, seed_data):
        with app.app_context():
            factory_id = seed_data["users"]["factory1"]
            before = Decimal(str(ensure_wallet(factory_id)["balance"]))
            credit_wallet(factory_id, Decimal("250.75"))
            after = Decimal(str(ensure_wallet(factory_id)["balance"]))
            assert after == before + Decimal("250.75")

    def test_insert_transaction(self, app, seed_data):
        with app.app_context():
            wallet = ensure_wallet(seed_data["users"]["merchant"])
            tx_id = insert_transaction(
                wallet["id"],
                Decimal("100.00"),
                "Deposit",
                payment_method="topup",
                description="test tx",
            )
            row = db.session.execute(
                text(
                    "SELECT amount, transaction_type, payment_method, status, description "
                    "FROM transactions WHERE id = :id"
                ),
                {"id": tx_id},
            ).mappings().one()
            assert Decimal(str(row["amount"])) == Decimal("100.00")
            assert row["transaction_type"] == "Deposit"
            assert row["payment_method"] == "topup"
            assert row["status"] == "Completed"
            assert row["description"] == "test tx"


class TestUploadValidation:
    JPEG = b"\xff\xd8\xff\xe0" + b"jpeg-body"
    PNG = b"\x89PNG\r\n\x1a\n" + b"png-body"
    WEBP = b"RIFF\x00\x00\x00\x00WEBP" + b"webp-body"
    PDF = b"%PDF-1.4\nreceipt-body"

    @pytest.mark.parametrize("data,expected", [
        (JPEG, "image/jpeg"),
        (PNG, "image/png"),
        (WEBP, "image/webp"),
        (PDF, "application/pdf"),
        (b"GIF89a", None),
        (b"", None),
        (b"RIFF\x00\x00\x00\x00AVI ", None),
        (b"RIFF\x00\x00", None),
    ])
    def test_sniff_mime(self, data, expected):
        assert _sniff_mime(data) == expected

    @pytest.mark.parametrize("ext,data,mime,expected_mime", [
        ("jpg", JPEG, "image/jpeg", "image/jpeg"),
        ("jpeg", JPEG, "image/jpeg", "image/jpeg"),
        ("png", PNG, "image/png", "image/png"),
        ("webp", WEBP, "image/webp", "image/webp"),
    ])
    def test_valid_images(self, ext, data, mime, expected_mime):
        result = read_upload(_file(data, f"photo.{ext}", mime), IMAGE_TYPES)
        assert result["data"] == data
        assert result["mime_type"] == expected_mime
        assert result["size_bytes"] == len(data)
        assert result["file_name"] == f"photo.{ext}"

    def test_valid_pdf_receipt(self):
        result = read_upload(_file(self.PDF, "receipt.PDF", "application/pdf"), RECEIPT_TYPES)
        assert result["mime_type"] == "application/pdf"
        assert result["file_name"] == "receipt.PDF"

    @pytest.mark.parametrize("mime", ["application/octet-stream", "image/jpg", ""])
    def test_accepts_generic_supplied_mime(self, mime):
        result = read_upload(_file(self.JPEG, "p.jpg", mime), IMAGE_TYPES)
        assert result["mime_type"] == "image/jpeg"

    def test_uses_basename_for_windows_and_posix_paths(self):
        result = read_upload(
            _file(self.PNG, r"C:\Users\me\Pictures\pic.png", "image/png"), IMAGE_TYPES
        )
        assert result["file_name"] == "pic.png"

    def test_unsupported_extension(self):
        with pytest.raises(ValueError, match="غير مدعوم"):
            read_upload(_file(b"hello", "script.exe", "application/octet-stream"), IMAGE_TYPES)

    def test_pdf_not_allowed_as_product_image(self):
        with pytest.raises(ValueError, match="غير مدعوم"):
            read_upload(_file(self.PDF, "receipt.pdf", "application/pdf"), IMAGE_TYPES)

    def test_missing_file_or_filename(self):
        with pytest.raises(ValueError, match="إرفاق"):
            read_upload(None, IMAGE_TYPES)
        with pytest.raises(ValueError, match="إرفاق"):
            read_upload(_file(self.JPEG, "", "image/jpeg"), IMAGE_TYPES)

    def test_empty_file(self):
        with pytest.raises(ValueError, match="فارغ"):
            read_upload(_file(b"", "empty.png", "image/png"), IMAGE_TYPES)

    def test_oversized_file(self):
        data = b"\x89PNG\r\n\x1a\n" + b"x" * MAX_UPLOAD_BYTES
        with pytest.raises(ValueError, match="2MB"):
            read_upload(_file(data, "big.png", "image/png"), IMAGE_TYPES)

    def test_max_size_boundary_is_allowed(self):
        data = b"\x89PNG\r\n\x1a\n" + b"x" * (MAX_UPLOAD_BYTES - 8)
        assert len(data) == MAX_UPLOAD_BYTES
        result = read_upload(_file(data, "max.png", "image/png"), IMAGE_TYPES)
        assert result["size_bytes"] == MAX_UPLOAD_BYTES

    def test_custom_max_bytes(self):
        with pytest.raises(ValueError, match="2MB"):
            read_upload(_file(self.PNG + b"x", "a.png", "image/png"), IMAGE_TYPES, max_bytes=10)

    def test_mime_mismatch_with_supplied_content_type(self):
        with pytest.raises(ValueError, match="غير مدعوم"):
            read_upload(_file(self.PNG, "photo.png", "image/jpeg"), IMAGE_TYPES)

    def test_magic_bytes_must_match_extension(self):
        with pytest.raises(ValueError, match="غير مدعوم"):
            read_upload(_file(self.PNG, "spoof.jpg", "image/jpeg"), IMAGE_TYPES)
        with pytest.raises(ValueError, match="غير مدعوم"):
            read_upload(_file(self.JPEG, "spoof.pdf", "application/pdf"), RECEIPT_TYPES)

    def test_receipt_types_accept_images_and_pdf(self):
        for ext, data, mime in [
            ("jpg", self.JPEG, "image/jpeg"),
            ("png", self.PNG, "image/png"),
            ("webp", self.WEBP, "image/webp"),
            ("pdf", self.PDF, "application/pdf"),
        ]:
            result = read_upload(_file(data, f"r.{ext}", mime), RECEIPT_TYPES)
            assert result["mime_type"] == mime
