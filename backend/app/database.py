"""Database helpers and ordered schema migrations."""
import mimetypes
import os
from pathlib import Path

from sqlalchemy import inspect as sa_inspect, text

from .extensions import db

def _ensure_bank_account():
    """Ensure the single platform bank account row exists in the database.

    Environment values are only bootstrap defaults for a brand-new database;
    the API always reads the stored row from ``bank_accounts``.
    """
    db.session.execute(
        text(
            "INSERT INTO bank_accounts "
            "(id, bank_name, account_name, account_number, note, is_active) "
            "VALUES (1, :bank_name, :account_name, :account_number, :note, true) "
            "ON CONFLICT (id) DO NOTHING"
        ),
        {
            "bank_name": os.getenv("BANK_NAME", "بنكك (Bankak)"),
            "account_name": os.getenv(
                "BANK_ACCOUNT_NAME", "شركة Food X للخدمات التجارية المحدودة"
            ),
            "account_number": os.getenv("BANK_ACCOUNT_NUMBER", "9425622"),
            "note": os.getenv("BANK_NOTE", "شحن محفظة Food X"),
        },
    )


def _static_file(static_folder, url):
    if not url or not url.startswith("/static/"):
        return None
    root = Path(static_folder).resolve()
    path = (root / url[len("/static/"):].replace("\\", "/")).resolve()
    if root not in path.parents or not path.is_file():
        return None
    return path


SEED_IMAGE_FILES = {
    "nobo": "nobo.jpg",
    "sayga": "sayga.jpg",
    "zadna": "zadna.jpg",
    "milk": "milk.jpeg",
}


def _seed_media_file(app, url):
    """Resolve legacy demo ``/static/uploads/products/seed-*`` URLs to seed assets."""
    name = (url or "").rsplit("/", 1)[-1]
    if not name.startswith("seed-"):
        return None
    key = name[len("seed-"):].split(".", 1)[0]
    filename = SEED_IMAGE_FILES.get(key)
    if not filename:
        return None
    path = Path(app.root_path).parent / "database" / "seed" / "images" / filename
    return path if path.is_file() else None


def backfill_media_to_database(app):
    """Store legacy uploaded media as database blobs and ensure the DB logo.

    New uploads are written straight to the database. This one-time backfill
    moves files referenced by older rows (and seeds the default FoodX logo when
    the ``site_assets`` table has no logo yet).
    """
    changed = False
    with app.app_context():
        rows = db.session.execute(
            text(
                "SELECT id, image_url FROM product_images "
                "WHERE image_data IS NULL AND image_url LIKE '/static/uploads/%'"
            )
        ).mappings().all()
        for row in rows:
            path = _static_file(app.static_folder, row["image_url"]) or _seed_media_file(
                app, row["image_url"]
            )
            if not path:
                continue
            data = path.read_bytes()
            mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            db.session.execute(
                text(
                    "UPDATE product_images SET image_data = :data, "
                    "mime_type = :mime, file_name = :name, size_bytes = :size, "
                    "image_url = NULL, updated_at = CURRENT_TIMESTAMP "
                    "WHERE id = :id"
                ),
                {
                    "data": data,
                    "mime": mime,
                    "name": path.name,
                    "size": len(data),
                    "id": row["id"],
                },
            )
            changed = True

        receipts = db.session.execute(
            text(
                "SELECT id, receipt_url, receipt_name FROM topup_requests "
                "WHERE receipt_data IS NULL AND receipt_url LIKE '/static/uploads/%'"
            )
        ).mappings().all()
        for row in receipts:
            path = _static_file(app.static_folder, row["receipt_url"])
            if not path:
                continue
            data = path.read_bytes()
            mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            db.session.execute(
                text(
                    "UPDATE topup_requests SET receipt_data = :data, "
                    "receipt_mime = :mime, receipt_size = :size, "
                    "receipt_name = COALESCE(receipt_name, :name), "
                    "receipt_url = NULL WHERE id = :id"
                ),
                {
                    "data": data,
                    "mime": mime,
                    "size": len(data),
                    "name": row["receipt_name"] or path.name,
                    "id": row["id"],
                },
            )
            changed = True

        has_logo = db.session.execute(
            text("SELECT 1 FROM site_assets WHERE asset_key = 'logo'")
        ).fetchone()
        if not has_logo:
            logo_path = (
                Path(app.root_path).parent
                / "database"
                / "seed"
                / "images"
                / "foodx-logo.jpg"
            )
            if logo_path.is_file():
                data = logo_path.read_bytes()
                db.session.execute(
                    text(
                        "INSERT INTO site_assets "
                        "(asset_key, file_name, mime_type, size_bytes, data) "
                        "VALUES ('logo', :name, :mime, :size, :data) "
                        "ON CONFLICT (asset_key) DO NOTHING"
                    ),
                    {
                        "name": logo_path.name,
                        "mime": mimetypes.guess_type(logo_path.name)[0]
                        or "image/jpeg",
                        "size": len(data),
                        "data": data,
                    },
                )
                changed = True

        if changed:
            db.session.commit()


def _migrate_sqlite_schema():
    """Bring an older SQLite development database up to the current schema."""
    db.create_all()
    inspector = sa_inspect(db.engine)
    tables = set(inspector.get_table_names())

    def add_column(table, column, ddl):
        columns = {item["name"] for item in sa_inspect(db.engine).get_columns(table)}
        if column not in columns:
            db.session.execute(
                text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
            )

    if "products" in tables:
        add_column("products", "units_per_box", "INTEGER NOT NULL DEFAULT 1")
        add_column("products", "is_available", "BOOLEAN NOT NULL DEFAULT 1")
    if "manufacturers" in tables:
        add_column("manufacturers", "bank_account_name", "VARCHAR(100)")
        add_column("manufacturers", "bank_name", "VARCHAR(100)")
        add_column("manufacturers", "account_number", "VARCHAR(50)")
    if "topup_requests" in tables:
        add_column("topup_requests", "receipt_data", "BLOB")
        add_column("topup_requests", "receipt_mime", "VARCHAR(100)")
        add_column("topup_requests", "receipt_size", "INTEGER")
    if "orders" in tables:
        add_column("orders", "held_amount", "NUMERIC(12, 2) NOT NULL DEFAULT 0.00")
        add_column("orders", "delivered_at", "TIMESTAMP")

    if "product_images" in tables:
        columns = {
            item["name"]: item
            for item in sa_inspect(db.engine).get_columns("product_images")
        }
        new_columns = (
            "image_data",
            "mime_type",
            "file_name",
            "size_bytes",
            "updated_at",
        )
        needs_rebuild = (
            any(name not in columns for name in new_columns)
            or not columns["image_url"]["nullable"]
        )
        if needs_rebuild:
            old_columns = set(columns)
            db.session.execute(
                text("DROP INDEX IF EXISTS product_images_product_id_idx")
            )
            db.session.execute(
                text(
                    "ALTER TABLE product_images "
                    "RENAME TO product_images_legacy"
                )
            )
            db.session.commit()
            db.create_all()
            target_columns = (
                "id",
                "product_id",
                "image_url",
                "alt_text",
                "sort_order",
                "is_primary",
                "image_data",
                "mime_type",
                "file_name",
                "size_bytes",
                "created_at",
                "updated_at",
            )
            expressions = []
            for column in target_columns:
                if column in old_columns:
                    expressions.append(column)
                elif column == "updated_at":
                    expressions.append("COALESCE(created_at, CURRENT_TIMESTAMP)")
                else:
                    expressions.append("NULL")
            db.session.execute(
                text(
                    "INSERT INTO product_images "
                    f"({', '.join(target_columns)}) "
                    f"SELECT {', '.join(expressions)} FROM product_images_legacy"
                )
            )
            db.session.execute(text("DROP TABLE product_images_legacy"))
            db.session.commit()

    # Every non-Admin user owns exactly one wallet; Admin users never do.
    db.session.execute(text(
        "DELETE FROM wallets "
        "WHERE user_id IN (SELECT id FROM users WHERE role = 'Admin')"
    ))
    db.session.execute(text(
        "INSERT OR IGNORE INTO wallets (user_id, balance, frozen_balance) "
        "SELECT id, 0, 0 FROM users WHERE role <> 'Admin'"
    ))
    db.session.execute(text("""
        CREATE TRIGGER IF NOT EXISTS users_wallet_after_insert
        AFTER INSERT ON users
        WHEN NEW.role <> 'Admin'
        BEGIN
            INSERT OR IGNORE INTO wallets (user_id, balance, frozen_balance)
            VALUES (NEW.id, 0, 0);
        END;
    """))
    db.session.execute(text("""
        CREATE TRIGGER IF NOT EXISTS users_wallet_after_role_update
        AFTER UPDATE OF role ON users
        BEGIN
            DELETE FROM wallets WHERE user_id = NEW.id AND NEW.role = 'Admin';
            INSERT OR IGNORE INTO wallets (user_id, balance, frozen_balance)
            SELECT NEW.id, 0, 0 WHERE NEW.role <> 'Admin';
        END;
    """))
    db.session.execute(text("""
        CREATE TRIGGER IF NOT EXISTS wallets_block_admin_insert
        BEFORE INSERT ON wallets
        WHEN (SELECT role FROM users WHERE id = NEW.user_id) = 'Admin'
        BEGIN
            SELECT RAISE(ABORT, 'Admin users cannot have a wallet');
        END;
    """))
    db.session.execute(text("""
        CREATE TRIGGER IF NOT EXISTS wallets_block_admin_update
        BEFORE UPDATE OF user_id ON wallets
        WHEN (SELECT role FROM users WHERE id = NEW.user_id) = 'Admin'
        BEGIN
            SELECT RAISE(ABORT, 'Admin users cannot have a wallet');
        END;
    """))

    db.session.commit()


def _table_exists(name):
    return db.session.execute(
        text("SELECT to_regclass(:qualified)"),
        {"qualified": f"public.{name}"},
    ).scalar() is not None


def _column_exists(table, column):
    return db.session.execute(
        text(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_schema = 'public' "
            "AND table_name = :table AND column_name = :column"
        ),
        {"table": table, "column": column},
    ).fetchone() is not None


def _constraint_exists(name):
    return db.session.execute(
        text("SELECT 1 FROM pg_constraint WHERE conname = :name"),
        {"name": name},
    ).fetchone() is not None


def run_schema_migrations(app):
    """Create the SQLite dev schema or apply the PostgreSQL migrations."""
    with app.app_context():
        # Register every model on db.metadata so create_all() can build the
        # complete SQLite schema.
        from . import models  # noqa: F401

        if db.engine.dialect.name == "sqlite":
            _migrate_sqlite_schema()
            _ensure_bank_account()
            db.session.commit()
            backfill_media_to_database(app)
            return

        db.session.execute(text("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version VARCHAR PRIMARY KEY,
                applied_at TIMESTAMPTZ DEFAULT now()
            );
        """))
        db.session.commit()

        def applied(version):
            return db.session.execute(
                text("SELECT 1 FROM schema_migrations WHERE version = :version"),
                {"version": version},
            ).fetchone() is not None

        def mark_applied(version):
            db.session.execute(
                text("INSERT INTO schema_migrations (version) VALUES (:version)"),
                {"version": version},
            )
            db.session.commit()

        if not applied("v1"):
            db.session.execute(text(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS username VARCHAR(30) UNIQUE"
            ))
            db.session.execute(text(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS phone VARCHAR(20)"
            ))
            db.session.execute(text(
                "ALTER TABLE manufacturers ADD COLUMN IF NOT EXISTS factory_name VARCHAR(100)"
            ))
            mark_applied("v1")

        if not applied("v2"):
            db.session.execute(text(
                "ALTER TABLE users ALTER COLUMN password TYPE VARCHAR(255)"
            ))
            mark_applied("v2")

        if not applied("v3"):
            db.session.execute(text("""
                CREATE TABLE IF NOT EXISTS product_images (
                    id SERIAL PRIMARY KEY,
                    product_id INTEGER NOT NULL
                        REFERENCES products(id) ON DELETE CASCADE,
                    image_url VARCHAR(500) NOT NULL,
                    alt_text VARCHAR(255),
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    is_primary BOOLEAN NOT NULL DEFAULT false,
                    created_at TIMESTAMPTZ DEFAULT now(),
                    CONSTRAINT product_images_sort_order_check
                        CHECK (sort_order >= 0)
                );
            """))
            db.session.execute(text(
                "CREATE INDEX IF NOT EXISTS product_images_product_id_idx "
                "ON product_images (product_id)"
            ))
            mark_applied("v3")

        if not applied("v4"):
            for table in (
                "logistics_details",
                "shipments",
                "warehouse_products",
                "delivery_methods",
                "manufacturer_warehouses",
            ):
                db.session.execute(text(f"DROP TABLE IF EXISTS {table} CASCADE"))
            mark_applied("v4")

        if not applied("v5"):
            if _table_exists("retailers"):
                db.session.execute(text("ALTER TABLE retailers RENAME TO merchants"))

            if _column_exists("orders", "retail_id"):
                db.session.execute(text(
                    "ALTER TABLE orders RENAME COLUMN retail_id TO merchant_id"
                ))

            if _column_exists("product_reviews", "retail_id"):
                db.session.execute(text(
                    "ALTER TABLE product_reviews RENAME COLUMN retail_id TO merchant_id"
                ))

            db.session.execute(text(
                "ALTER TABLE users DROP CONSTRAINT IF EXISTS users_role_check"
            ))
            db.session.execute(text(
                "UPDATE users SET role = 'merchant' WHERE role = 'retailer'"
            ))
            db.session.execute(text(
                "ALTER TABLE users ADD CONSTRAINT users_role_check "
                "CHECK (role IN ('Admin', 'merchant', 'Manufacturer'))"
            ))

            constraint_renames = (
                ("merchants", "retailers_pkey", "merchants_pkey"),
                ("merchants", "retailers_user_id_key", "merchants_user_id_key"),
                ("merchants", "retailers_nationa_num_key", "merchants_nationa_num_key"),
                ("merchants", "retailers_user_id_fkey", "merchants_user_id_fkey"),
                ("orders", "orders_retail_id_fkey", "orders_merchant_id_fkey"),
                (
                    "product_reviews",
                    "product_reviews_product_id_retail_id_key",
                    "product_reviews_product_id_merchant_id_key",
                ),
                (
                    "product_reviews",
                    "product_reviews_retail_id_fkey",
                    "product_reviews_merchant_id_fkey",
                ),
            )
            for table, old_name, new_name in constraint_renames:
                if _constraint_exists(old_name) and not _constraint_exists(new_name):
                    db.session.execute(text(
                        f"ALTER TABLE {table} RENAME CONSTRAINT {old_name} TO {new_name}"
                    ))

            sequence_exists = db.session.execute(text(
                "SELECT 1 FROM pg_class "
                "WHERE relkind = 'S' AND relname = 'retailers_id_seq'"
            )).fetchone()
            if sequence_exists:
                db.session.execute(text(
                    "ALTER SEQUENCE retailers_id_seq RENAME TO merchants_id_seq"
                ))
                db.session.execute(text(
                    "ALTER SEQUENCE merchants_id_seq OWNED BY merchants.id"
                ))
                db.session.execute(text(
                    "ALTER TABLE merchants ALTER COLUMN id "
                    "SET DEFAULT nextval('merchants_id_seq'::regclass)"
                ))

            mark_applied("v5")

        if not applied("v6"):
            # Role tables inherit the users.id primary key.

            if _column_exists("admins", "user_id"):
                db.session.execute(text("ALTER TABLE admins DROP CONSTRAINT IF EXISTS admins_pkey"))
                db.session.execute(text("ALTER TABLE admins DROP CONSTRAINT IF EXISTS admins_user_id_key"))
                db.session.execute(text("ALTER TABLE admins DROP CONSTRAINT IF EXISTS admins_user_id_fkey"))
                db.session.execute(text("ALTER TABLE admins DROP COLUMN id"))
                db.session.execute(text("ALTER TABLE admins RENAME COLUMN user_id TO id"))
                db.session.execute(text("ALTER TABLE admins ADD CONSTRAINT admins_pkey PRIMARY KEY (id)"))
                db.session.execute(text(
                    "ALTER TABLE admins ADD CONSTRAINT admins_id_fkey "
                    "FOREIGN KEY (id) REFERENCES users(id) ON DELETE CASCADE"
                ))
                db.session.execute(text("DROP SEQUENCE IF EXISTS admins_id_seq"))

            if _column_exists("manufacturers", "user_id"):
                db.session.execute(text(
                    "ALTER TABLE products DROP CONSTRAINT IF EXISTS products_manufacturer_id_fkey"
                ))
                db.session.execute(text(
                    "ALTER TABLE orders DROP CONSTRAINT IF EXISTS orders_manufacturer_id_fkey"
                ))
                db.session.execute(text(
                    "UPDATE products AS p SET manufacturer_id = m.user_id "
                    "FROM manufacturers AS m WHERE p.manufacturer_id = m.id"
                ))
                db.session.execute(text(
                    "UPDATE orders AS o SET manufacturer_id = m.user_id "
                    "FROM manufacturers AS m WHERE o.manufacturer_id = m.id"
                ))
                db.session.execute(text(
                    "ALTER TABLE manufacturers DROP CONSTRAINT IF EXISTS manufacturers_pkey"
                ))
                db.session.execute(text(
                    "ALTER TABLE manufacturers DROP CONSTRAINT IF EXISTS manufacturers_user_id_key"
                ))
                db.session.execute(text(
                    "ALTER TABLE manufacturers DROP CONSTRAINT IF EXISTS manufacturers_user_id_fkey"
                ))
                db.session.execute(text("ALTER TABLE manufacturers DROP COLUMN id"))
                db.session.execute(text("ALTER TABLE manufacturers RENAME COLUMN user_id TO id"))
                db.session.execute(text(
                    "ALTER TABLE manufacturers ADD CONSTRAINT manufacturers_pkey PRIMARY KEY (id)"
                ))
                db.session.execute(text(
                    "ALTER TABLE manufacturers ADD CONSTRAINT manufacturers_id_fkey "
                    "FOREIGN KEY (id) REFERENCES users(id) ON DELETE CASCADE"
                ))
                db.session.execute(text(
                    "ALTER TABLE products ADD CONSTRAINT products_manufacturer_id_fkey "
                    "FOREIGN KEY (manufacturer_id) REFERENCES manufacturers(id) ON DELETE CASCADE"
                ))
                db.session.execute(text(
                    "ALTER TABLE orders ADD CONSTRAINT orders_manufacturer_id_fkey "
                    "FOREIGN KEY (manufacturer_id) REFERENCES manufacturers(id)"
                ))
                db.session.execute(text("DROP SEQUENCE IF EXISTS manufacturers_id_seq"))

            if _column_exists("merchants", "user_id"):
                db.session.execute(text(
                    "ALTER TABLE orders DROP CONSTRAINT IF EXISTS orders_merchant_id_fkey"
                ))
                db.session.execute(text(
                    "ALTER TABLE product_reviews "
                    "DROP CONSTRAINT IF EXISTS product_reviews_merchant_id_fkey"
                ))
                db.session.execute(text(
                    "UPDATE orders AS o SET merchant_id = m.user_id "
                    "FROM merchants AS m WHERE o.merchant_id = m.id"
                ))
                db.session.execute(text(
                    "UPDATE product_reviews AS r SET merchant_id = m.user_id "
                    "FROM merchants AS m WHERE r.merchant_id = m.id"
                ))
                db.session.execute(text(
                    "ALTER TABLE merchants DROP CONSTRAINT IF EXISTS merchants_pkey"
                ))
                db.session.execute(text(
                    "ALTER TABLE merchants DROP CONSTRAINT IF EXISTS merchants_user_id_key"
                ))
                db.session.execute(text(
                    "ALTER TABLE merchants DROP CONSTRAINT IF EXISTS merchants_user_id_fkey"
                ))
                db.session.execute(text("ALTER TABLE merchants DROP COLUMN id"))
                db.session.execute(text("ALTER TABLE merchants RENAME COLUMN user_id TO id"))
                db.session.execute(text(
                    "ALTER TABLE merchants ADD CONSTRAINT merchants_pkey PRIMARY KEY (id)"
                ))
                db.session.execute(text(
                    "ALTER TABLE merchants ADD CONSTRAINT merchants_id_fkey "
                    "FOREIGN KEY (id) REFERENCES users(id) ON DELETE CASCADE"
                ))
                db.session.execute(text(
                    "ALTER TABLE orders ADD CONSTRAINT orders_merchant_id_fkey "
                    "FOREIGN KEY (merchant_id) REFERENCES merchants(id)"
                ))
                db.session.execute(text(
                    "ALTER TABLE product_reviews ADD CONSTRAINT product_reviews_merchant_id_fkey "
                    "FOREIGN KEY (merchant_id) REFERENCES merchants(id) ON DELETE CASCADE"
                ))
                db.session.execute(text("DROP SEQUENCE IF EXISTS merchants_id_seq"))

            mark_applied("v6")

        if not applied("v7"):
            # Business columns and tables required by the React API.
            db.session.execute(text(
                "ALTER TABLE products ADD COLUMN IF NOT EXISTS "
                "units_per_box INTEGER NOT NULL DEFAULT 1"
            ))
            db.session.execute(text(
                "ALTER TABLE products ADD COLUMN IF NOT EXISTS "
                "is_available BOOLEAN NOT NULL DEFAULT true"
            ))
            db.session.execute(text("""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_constraint
                        WHERE conname = 'products_units_per_box_check'
                    ) THEN
                        ALTER TABLE products
                        ADD CONSTRAINT products_units_per_box_check
                        CHECK (units_per_box > 0);
                    END IF;
                END $$;
            """))

            db.session.execute(text(
                "ALTER TABLE manufacturers ADD COLUMN IF NOT EXISTS "
                "bank_account_name VARCHAR(100)"
            ))
            db.session.execute(text(
                "ALTER TABLE manufacturers ADD COLUMN IF NOT EXISTS "
                "bank_name VARCHAR(100)"
            ))
            db.session.execute(text(
                "ALTER TABLE manufacturers ADD COLUMN IF NOT EXISTS "
                "account_number VARCHAR(50)"
            ))

            db.session.execute(text("""
                CREATE TABLE IF NOT EXISTS topup_requests (
                    id SERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL
                        REFERENCES users(id) ON DELETE CASCADE,
                    amount NUMERIC(12, 2) NOT NULL
                        CONSTRAINT topup_requests_amount_check CHECK (amount > 0),
                    reference VARCHAR(80) NOT NULL UNIQUE,
                    receipt_name VARCHAR(255),
                    receipt_url VARCHAR(500),
                    status VARCHAR(20) NOT NULL DEFAULT 'pending'
                        CONSTRAINT topup_requests_status_check
                        CHECK (status IN ('pending', 'approved', 'rejected')),
                    reason TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    reviewed_at TIMESTAMPTZ
                );
            """))
            db.session.execute(text(
                "CREATE INDEX IF NOT EXISTS topup_requests_user_id_idx "
                "ON topup_requests (user_id)"
            ))

            db.session.execute(text("""
                CREATE TABLE IF NOT EXISTS withdrawal_requests (
                    id SERIAL PRIMARY KEY,
                    manufacturer_id INTEGER NOT NULL
                        REFERENCES manufacturers(id) ON DELETE CASCADE,
                    amount NUMERIC(12, 2) NOT NULL
                        CONSTRAINT withdrawal_requests_amount_check CHECK (amount > 0),
                    note VARCHAR(300),
                    status VARCHAR(20) NOT NULL DEFAULT 'pending'
                        CONSTRAINT withdrawal_requests_status_check
                        CHECK (status IN ('pending', 'approved', 'rejected')),
                    reason TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    reviewed_at TIMESTAMPTZ
                );
            """))
            db.session.execute(text(
                "CREATE INDEX IF NOT EXISTS withdrawal_requests_manufacturer_idx "
                "ON withdrawal_requests (manufacturer_id)"
            ))

            db.session.execute(text("""
                CREATE TABLE IF NOT EXISTS debts (
                    id SERIAL PRIMARY KEY,
                    order_id INTEGER NOT NULL
                        REFERENCES orders(id) ON DELETE CASCADE,
                    merchant_id INTEGER NOT NULL
                        REFERENCES merchants(id) ON DELETE CASCADE,
                    manufacturer_id INTEGER NOT NULL
                        REFERENCES manufacturers(id),
                    amount NUMERIC(12, 2) NOT NULL
                        CONSTRAINT debts_amount_check CHECK (amount > 0),
                    due_date TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    paid_at TIMESTAMPTZ
                );
            """))
            db.session.execute(text(
                "CREATE INDEX IF NOT EXISTS debts_merchant_unpaid_idx "
                "ON debts (merchant_id) WHERE paid_at IS NULL"
            ))

            mark_applied("v7")

        if not applied("v8"):
            # Store uploaded images/receipts inside the database and expose the
            # platform bank account as data instead of hard-coded settings.
            db.session.execute(text(
                "ALTER TABLE product_images "
                "ADD COLUMN IF NOT EXISTS image_data BYTEA"
            ))
            db.session.execute(text(
                "ALTER TABLE product_images "
                "ADD COLUMN IF NOT EXISTS mime_type VARCHAR(100)"
            ))
            db.session.execute(text(
                "ALTER TABLE product_images "
                "ADD COLUMN IF NOT EXISTS file_name VARCHAR(255)"
            ))
            db.session.execute(text(
                "ALTER TABLE product_images "
                "ADD COLUMN IF NOT EXISTS size_bytes INTEGER"
            ))
            db.session.execute(text(
                "ALTER TABLE product_images ADD COLUMN IF NOT EXISTS "
                "updated_at TIMESTAMPTZ DEFAULT now()"
            ))
            db.session.execute(text(
                "ALTER TABLE product_images ALTER COLUMN image_url DROP NOT NULL"
            ))

            db.session.execute(text(
                "ALTER TABLE topup_requests "
                "ADD COLUMN IF NOT EXISTS receipt_data BYTEA"
            ))
            db.session.execute(text(
                "ALTER TABLE topup_requests "
                "ADD COLUMN IF NOT EXISTS receipt_mime VARCHAR(100)"
            ))
            db.session.execute(text(
                "ALTER TABLE topup_requests "
                "ADD COLUMN IF NOT EXISTS receipt_size INTEGER"
            ))

            db.session.execute(text("""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_constraint
                        WHERE conname = 'product_images_source_check'
                    ) THEN
                        ALTER TABLE product_images
                        ADD CONSTRAINT product_images_source_check
                        CHECK (image_url IS NOT NULL OR image_data IS NOT NULL);
                    END IF;
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_constraint
                        WHERE conname = 'product_images_size_bytes_check'
                    ) THEN
                        ALTER TABLE product_images
                        ADD CONSTRAINT product_images_size_bytes_check
                        CHECK (size_bytes IS NULL OR size_bytes > 0);
                    END IF;
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_constraint
                        WHERE conname = 'topup_requests_receipt_size_check'
                    ) THEN
                        ALTER TABLE topup_requests
                        ADD CONSTRAINT topup_requests_receipt_size_check
                        CHECK (receipt_size IS NULL OR receipt_size > 0);
                    END IF;
                END $$;
            """))

            db.session.execute(text("""
                CREATE TABLE IF NOT EXISTS bank_accounts (
                    id INTEGER PRIMARY KEY
                        CONSTRAINT bank_accounts_singleton_check CHECK (id = 1),
                    bank_name VARCHAR(120) NOT NULL,
                    account_name VARCHAR(150) NOT NULL,
                    account_number VARCHAR(60) NOT NULL,
                    note VARCHAR(300),
                    is_active BOOLEAN NOT NULL DEFAULT true,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                );
            """))

            db.session.execute(text("""
                CREATE TABLE IF NOT EXISTS site_assets (
                    asset_key VARCHAR(50) PRIMARY KEY,
                    file_name VARCHAR(255) NOT NULL,
                    mime_type VARCHAR(100) NOT NULL,
                    size_bytes INTEGER NOT NULL
                        CONSTRAINT site_assets_size_bytes_check CHECK (size_bytes > 0),
                    data BYTEA NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                );
            """))
            mark_applied("v8")

        if not applied("v9"):
            # Every non-Admin user must have exactly one wallet. Admin users
            # must not have a wallet. Triggers keep this invariant for future
            # inserts and role changes.
            db.session.execute(text(
                "DELETE FROM wallets "
                "WHERE user_id IN (SELECT id FROM users WHERE role = 'Admin')"
            ))
            db.session.execute(text("""
                INSERT INTO wallets (user_id, balance, frozen_balance, updated_at)
                SELECT u.id, 0, 0, CURRENT_TIMESTAMP
                FROM users u
                WHERE u.role <> 'Admin'
                  AND NOT EXISTS (
                      SELECT 1 FROM wallets w WHERE w.user_id = u.id
                  )
                ON CONFLICT (user_id) DO NOTHING
            """))
            db.session.execute(text("""
                CREATE OR REPLACE FUNCTION foodx_sync_user_wallet()
                RETURNS TRIGGER AS $$
                BEGIN
                    IF NEW.role = 'Admin' THEN
                        DELETE FROM wallets WHERE user_id = NEW.id;
                    ELSE
                        INSERT INTO wallets (user_id, balance, frozen_balance)
                        VALUES (NEW.id, 0, 0)
                        ON CONFLICT (user_id) DO NOTHING;
                    END IF;
                    RETURN NEW;
                END;
                $$ LANGUAGE plpgsql
            """))
            db.session.execute(text(
                "DROP TRIGGER IF EXISTS users_wallet_sync ON users"
            ))
            db.session.execute(text("""
                CREATE TRIGGER users_wallet_sync
                AFTER INSERT OR UPDATE OF role ON users
                FOR EACH ROW EXECUTE FUNCTION foodx_sync_user_wallet()
            """))
            db.session.execute(text("""
                CREATE OR REPLACE FUNCTION foodx_block_admin_wallet()
                RETURNS TRIGGER AS $$
                BEGIN
                    IF EXISTS (
                        SELECT 1 FROM users
                        WHERE id = NEW.user_id AND role = 'Admin'
                    ) THEN
                        RAISE EXCEPTION 'Admin users cannot have a wallet'
                            USING ERRCODE = 'check_violation';
                    END IF;
                    RETURN NEW;
                END;
                $$ LANGUAGE plpgsql
            """))
            db.session.execute(text(
                "DROP TRIGGER IF EXISTS wallets_block_admin ON wallets"
            ))
            db.session.execute(text("""
                CREATE TRIGGER wallets_block_admin
                BEFORE INSERT OR UPDATE OF user_id ON wallets
                FOR EACH ROW EXECUTE FUNCTION foodx_block_admin_wallet()
            """))
            mark_applied("v9")

        if not applied("v10"):
            # Server-side sessions (OTP data stays on the server) and revoked
            # JWT identifiers for logout invalidation.
            db.session.execute(text("""
                CREATE TABLE IF NOT EXISTS server_sessions (
                    session_hash VARCHAR(64) PRIMARY KEY,
                    data TEXT NOT NULL,
                    expires_at TIMESTAMPTZ NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                );
            """))
            db.session.execute(text(
                "CREATE INDEX IF NOT EXISTS server_sessions_expires_at_idx "
                "ON server_sessions (expires_at)"
            ))
            db.session.execute(text("""
                CREATE TABLE IF NOT EXISTS revoked_tokens (
                    jti VARCHAR(64) PRIMARY KEY,
                    expires_at TIMESTAMPTZ NOT NULL,
                    revoked_at TIMESTAMPTZ NOT NULL DEFAULT now()
                );
            """))
            db.session.execute(text(
                "CREATE INDEX IF NOT EXISTS revoked_tokens_expires_at_idx "
                "ON revoked_tokens (expires_at)"
            ))
            mark_applied("v10")

        if not applied("v11"):
            # Shared login lockout state for all application workers.
            db.session.execute(text("""
                CREATE TABLE IF NOT EXISTS login_attempts (
                    account_hash VARCHAR(64) NOT NULL,
                    ip_hash VARCHAR(64) NOT NULL,
                    failed_count INTEGER NOT NULL DEFAULT 0,
                    locked_until DOUBLE PRECISION,
                    updated_at DOUBLE PRECISION NOT NULL,
                    PRIMARY KEY (account_hash, ip_hash),
                    CONSTRAINT login_attempts_failed_count_check
                        CHECK (failed_count >= 0)
                );
            """))
            db.session.execute(text(
                "CREATE INDEX IF NOT EXISTS login_attempts_updated_at_idx "
                "ON login_attempts (updated_at)"
            ))
            mark_applied("v11")

        if not applied("v12"):
            # Order escrow: paid amounts remain frozen in the factory wallet
            # until the merchant accepts delivery.
            db.session.execute(text(
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS "
                "held_amount NUMERIC(12, 2) NOT NULL DEFAULT 0.00"
            ))
            db.session.execute(text(
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS "
                "delivered_at TIMESTAMPTZ"
            ))
            db.session.execute(text("""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_constraint
                        WHERE conname = 'orders_held_amount_check'
                    ) THEN
                        ALTER TABLE orders
                        ADD CONSTRAINT orders_held_amount_check
                        CHECK (held_amount >= 0);
                    END IF;
                END $$;
            """))
            mark_applied("v12")

        _ensure_bank_account()
        db.session.commit()
        backfill_media_to_database(app)
