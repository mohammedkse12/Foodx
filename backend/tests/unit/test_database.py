"""Unit tests for database bootstrap, media backfill, file helpers and triggers."""
from pathlib import Path

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app import database
from app.extensions import db

SEED_IMAGES = Path(database.__file__).resolve().parent.parent / "database" / "seed" / "images"


class TestSchemaBootstrap:
    def test_all_tables_created(self, app):
        with app.app_context():
            tables = set(inspect(db.engine).get_table_names())
        expected = {
            "users",
            "admins",
            "manufacturers",
            "merchants",
            "categories",
            "products",
            "product_images",
            "orders",
            "order_items",
            "debts",
            "wallets",
            "transactions",
            "topup_requests",
            "withdrawal_requests",
            "bank_accounts",
            "site_assets",
            "notifications",
            "product_reviews",
            "returns",
            "return_items",
            "login_attempts",
        }
        assert expected.issubset(tables)

    def test_bank_account_bootstrapped_once(self, app):
        with app.app_context():
            row = db.session.execute(
                text(
                    "SELECT id, bank_name, account_name, account_number, note, is_active "
                    "FROM bank_accounts WHERE id = 1"
                )
            ).mappings().one()
            assert row["bank_name"]
            assert row["account_name"]
            assert row["account_number"]
            assert row["is_active"]

            db.session.execute(
                text("UPDATE bank_accounts SET bank_name = 'Custom Bank' WHERE id = 1")
            )
            database._ensure_bank_account()
            again = db.session.execute(
                text("SELECT bank_name FROM bank_accounts WHERE id = 1")
            ).scalar_one()
            assert again == "Custom Bank"
            db.session.rollback()

    def test_logo_asset_seeded_from_seed_file(self, app):
        logo_file = SEED_IMAGES / "foodx-logo.jpg"
        if not logo_file.is_file():
            pytest.skip("foodx-logo.jpg seed asset not present")
        with app.app_context():
            row = db.session.execute(
                text("SELECT data, mime_type, file_name, size_bytes FROM site_assets "
                     "WHERE asset_key = 'logo'")
            ).mappings().one()
            raw = bytes(row["data"])
            assert raw == logo_file.read_bytes()
            assert row["size_bytes"] == len(raw)
            assert row["mime_type"] == "image/jpeg"

    def test_sqlite_migration_is_idempotent(self, app):
        with app.app_context():
            database._migrate_sqlite_schema()
            count = db.session.execute(
                text("SELECT COUNT(*) FROM bank_accounts WHERE id = 1")
            ).scalar_one()
            assert count == 1


class TestWalletInvariantTriggers:
    def test_non_admin_insert_creates_wallet(self, app):
        with app.app_context():
            uid = db.session.execute(
                text(
                    "INSERT INTO users (username, email, password, role) "
                    "VALUES ('auto_merchant', 'auto@test.local', 'x', 'merchant') "
                    "RETURNING id"
                )
            ).scalar_one()
            row = db.session.execute(
                text("SELECT balance, frozen_balance FROM wallets WHERE user_id = :uid"),
                {"uid": uid},
            ).mappings().one()
            assert float(row["balance"]) == 0.0
            assert float(row["frozen_balance"]) == 0.0

    def test_admin_insert_creates_no_wallet(self, app):
        with app.app_context():
            uid = db.session.execute(
                text(
                    "INSERT INTO users (username, email, password, role) "
                    "VALUES ('auto_admin', 'autoadmin@test.local', 'x', 'Admin') "
                    "RETURNING id"
                )
            ).scalar_one()
            assert db.session.execute(
                text("SELECT 1 FROM wallets WHERE user_id = :uid"), {"uid": uid}
            ).fetchone() is None

    def test_direct_wallet_insert_for_admin_is_blocked(self, app):
        with app.app_context():
            uid = db.session.execute(
                text(
                    "INSERT INTO users (username, email, password, role) "
                    "VALUES ('blocked_admin', 'blocked@test.local', 'x', 'Admin') "
                    "RETURNING id"
                )
            ).scalar_one()
            with pytest.raises((IntegrityError, SQLAlchemyError)):
                db.session.execute(
                    text(
                        "INSERT INTO wallets (user_id, balance, frozen_balance) "
                        "VALUES (:uid, 0, 0)"
                    ),
                    {"uid": uid},
                )
                db.session.commit()
            db.session.rollback()
            assert db.session.execute(
                text("SELECT 1 FROM wallets WHERE user_id = :uid"), {"uid": uid}
            ).fetchone() is None

    def test_role_change_removes_or_creates_wallet(self, app):
        with app.app_context():
            uid = db.session.execute(
                text(
                    "INSERT INTO users (username, email, password, role) "
                    "VALUES ('role_change', 'role@test.local', 'x', 'merchant') "
                    "RETURNING id"
                )
            ).scalar_one()
            assert db.session.execute(
                text("SELECT 1 FROM wallets WHERE user_id = :uid"), {"uid": uid}
            ).fetchone() is not None

            db.session.execute(
                text("UPDATE users SET role = 'Admin' WHERE id = :uid"), {"uid": uid}
            )
            assert db.session.execute(
                text("SELECT 1 FROM wallets WHERE user_id = :uid"), {"uid": uid}
            ).fetchone() is None

            db.session.execute(
                text("UPDATE users SET role = 'Manufacturer' WHERE id = :uid"),
                {"uid": uid},
            )
            assert db.session.execute(
                text("SELECT 1 FROM wallets WHERE user_id = :uid"), {"uid": uid}
            ).fetchone() is not None

    def test_reassigning_wallet_to_admin_is_blocked(self, app):
        with app.app_context():
            merchant_id = db.session.execute(
                text(
                    "INSERT INTO users (username, email, password, role) "
                    "VALUES ('w_owner', 'owner@test.local', 'x', 'merchant') "
                    "RETURNING id"
                )
            ).scalar_one()
            admin_id = db.session.execute(
                text(
                    "INSERT INTO users (username, email, password, role) "
                    "VALUES ('w_admin', 'wadmin@test.local', 'x', 'Admin') "
                    "RETURNING id"
                )
            ).scalar_one()
            wallet_id = db.session.execute(
                text("SELECT id FROM wallets WHERE user_id = :uid"),
                {"uid": merchant_id},
            ).scalar_one()
            with pytest.raises((IntegrityError, SQLAlchemyError)):
                db.session.execute(
                    text("UPDATE wallets SET user_id = :aid WHERE id = :wid"),
                    {"aid": admin_id, "wid": wallet_id},
                )
                db.session.commit()
            db.session.rollback()


class TestFileAndBackfillHelpers:
    def test_static_file_rejects_bad_paths(self, app, tmp_path):
        (tmp_path / "ok.txt").write_bytes(b"hello")
        (tmp_path.parent / "outside.txt").write_bytes(b"nope")
        assert database._static_file(tmp_path, None) is None
        assert database._static_file(tmp_path, "/not-static/ok.txt") is None
        assert database._static_file(tmp_path, "/static/missing.txt") is None
        assert database._static_file(tmp_path, "/static/../outside.txt") is None
        resolved = database._static_file(tmp_path, "/static/ok.txt")
        assert resolved == (tmp_path / "ok.txt").resolve()

    def test_seed_media_file_resolution(self, app):
        if not (SEED_IMAGES / "nobo.jpg").is_file():
            pytest.skip("seed images not present")
        assert database._seed_media_file(
            app, "/static/uploads/products/seed-nobo.jpg"
        ) == SEED_IMAGES / "nobo.jpg"
        assert database._seed_media_file(
            app, "/static/uploads/products/seed-unknown.jpg"
        ) is None
        assert database._seed_media_file(
            app, "/static/uploads/products/other.jpg"
        ) is None
        assert database._seed_media_file(app, None) is None

    def test_backfill_moves_legacy_files_to_database(self, app, tmp_path):
        static_dir = tmp_path / "static"
        uploads = static_dir / "uploads"
        uploads.mkdir(parents=True)
        product_bytes = b"\xff\xd8\xff\xe0legacy-product"
        receipt_bytes = b"%PDF-1.4 legacy-receipt"
        (uploads / "legacy-product.jpg").write_bytes(product_bytes)
        (uploads / "legacy-receipt.pdf").write_bytes(receipt_bytes)

        original_static = app.static_folder
        app.static_folder = str(static_dir)
        try:
            with app.app_context():
                category_id = db.session.execute(
                    text("INSERT INTO categories (name) VALUES ('cat') RETURNING id")
                ).scalar_one()
                factory_id = db.session.execute(
                    text(
                        "INSERT INTO users (username, email, password, role) "
                        "VALUES ('legacy_factory', 'legacyf@test.local', 'x', 'Manufacturer') "
                        "RETURNING id"
                    )
                ).scalar_one()
                db.session.execute(
                    text(
                        "INSERT INTO manufacturers (id, address) VALUES (:id, 'addr')"
                    ),
                    {"id": factory_id},
                )
                product_id = db.session.execute(
                    text(
                        "INSERT INTO products "
                        "(category_id, manufacturer_id, name, price) "
                        "VALUES (:cid, :mid, 'legacy', 10) RETURNING id"
                    ),
                    {"cid": category_id, "mid": factory_id},
                ).scalar_one()
                image_id = db.session.execute(
                    text(
                        "INSERT INTO product_images (product_id, image_url, is_primary) "
                        "VALUES (:pid, '/static/uploads/legacy-product.jpg', true) "
                        "RETURNING id"
                    ),
                    {"pid": product_id},
                ).scalar_one()
                merchant_id = db.session.execute(
                    text(
                        "INSERT INTO users (username, email, password, role) "
                        "VALUES ('legacy_merchant', 'legacym@test.local', 'x', 'merchant') "
                        "RETURNING id"
                    )
                ).scalar_one()
                db.session.execute(
                    text(
                        "INSERT INTO topup_requests "
                        "(user_id, amount, reference, receipt_url, receipt_name) "
                        "VALUES (:uid, 100, 'LEGACY-1', "
                        "        '/static/uploads/legacy-receipt.pdf', 'old.pdf') "
                        "RETURNING id"
                    ),
                    {"uid": merchant_id},
                )
                db.session.commit()

                database.backfill_media_to_database(app)

                image = db.session.execute(
                    text(
                        "SELECT image_url, image_data, mime_type, file_name, size_bytes "
                        "FROM product_images WHERE id = :id"
                    ),
                    {"id": image_id},
                ).mappings().one()
                assert image["image_url"] is None
                assert bytes(image["image_data"]) == product_bytes
                assert image["mime_type"] == "image/jpeg"
                assert image["file_name"] == "legacy-product.jpg"
                assert image["size_bytes"] == len(product_bytes)

                receipt = db.session.execute(
                    text(
                        "SELECT receipt_url, receipt_data, receipt_mime, receipt_name, "
                        "       receipt_size FROM topup_requests WHERE reference = 'LEGACY-1'"
                    )
                ).mappings().one()
                assert receipt["receipt_url"] is None
                assert bytes(receipt["receipt_data"]) == receipt_bytes
                assert receipt["receipt_mime"] == "application/pdf"
                assert receipt["receipt_name"] == "old.pdf"
                assert receipt["receipt_size"] == len(receipt_bytes)
        finally:
            app.static_folder = original_static

    def test_backfill_skips_missing_legacy_file(self, app):
        with app.app_context():
            category_id = db.session.execute(
                text("INSERT INTO categories (name) VALUES ('cat2') RETURNING id")
            ).scalar_one()
            factory_id = db.session.execute(
                text(
                    "INSERT INTO users (username, email, password, role) "
                    "VALUES ('missing_fac', 'missingf@test.local', 'x', 'Manufacturer') "
                    "RETURNING id"
                )
            ).scalar_one()
            db.session.execute(
                text("INSERT INTO manufacturers (id, address) VALUES (:id, 'addr')"),
                {"id": factory_id},
            )
            product_id = db.session.execute(
                text(
                    "INSERT INTO products "
                    "(category_id, manufacturer_id, name, price) "
                    "VALUES (:cid, :mid, 'missing', 10) RETURNING id"
                ),
                {"cid": category_id, "mid": factory_id},
            ).scalar_one()
            image_id = db.session.execute(
                text(
                    "INSERT INTO product_images (product_id, image_url, is_primary) "
                    "VALUES (:pid, '/static/uploads/does-not-exist.jpg', true) "
                    "RETURNING id"
                ),
                {"pid": product_id},
            ).scalar_one()
            db.session.commit()
            database.backfill_media_to_database(app)
            row = db.session.execute(
                text("SELECT image_url, image_data FROM product_images WHERE id = :id"),
                {"id": image_id},
            ).mappings().one()
            assert row["image_url"] == "/static/uploads/does-not-exist.jpg"
            assert row["image_data"] is None

    def test_backfill_reinserts_missing_logo(self, app):
        logo_file = SEED_IMAGES / "foodx-logo.jpg"
        if not logo_file.is_file():
            pytest.skip("foodx-logo.jpg seed asset not present")
        with app.app_context():
            db.session.execute(
                text("DELETE FROM site_assets WHERE asset_key = 'logo'")
            )
            db.session.commit()
            database.backfill_media_to_database(app)
            data = bytes(
                db.session.execute(
                    text("SELECT data FROM site_assets WHERE asset_key = 'logo'")
                ).scalar_one()
            )
            assert data == logo_file.read_bytes()
