"""Idempotent development seed for the live FoodX database.

Seeds the platform categories, branding asset, Admin account, and (when the
database has no manufacturers or products yet) a small demo catalog with
factory/merchant accounts so the UI can be explored immediately. Demo images
are read from ``database/seed/images`` and stored directly in the database
(BYTEA/BLOB), never written to the static filesystem. Existing accounts and
data are never modified.
"""
import mimetypes
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import text
from werkzeug.security import generate_password_hash

from app import create_app
from app.extensions import db

DEMO_PASSWORD = "Demo@12345"
ADMIN_USERNAME = "demo_admin"
ADMIN_EMAIL = "demo_admin@demo.foodx.local"

CATEGORIES = [
    ("الحبوب والنشويات", "المكرونة والأرز والحبوب"),
    ("الدقيق", "دقيق الخبز والكسرة والعصيدة"),
    ("السكريات", "السكر الأبيض والناعم"),
    ("المعلبات والألبان", "الألبان المجففة والمعلبات"),
]

FACTORIES = [
    ("demo_factory_nile", "مصنع النيل", "الخرطوم، المنطقة الصناعية", "1001001"),
    ("demo_factory_jazira", "مصنع الجزيرة", "ود مدني، المنطقة الصناعية", "1001002"),
    ("demo_factory_amal", "مصنع الأمل الغذائي", "بحري، المنطقة الصناعية", "1001003"),
    ("demo_factory_dal", "دال الغذائية", "الخرطوم، الخرطوم بحري", "1001004"),
]

IMAGES = {
    "nobo": "nobo.jpg",
    "sayga": "sayga.jpg",
    "zadna": "zadna.jpg",
    "milk": "milk.jpeg",
}

SITE_ASSETS = {
    "logo": "foodx-logo.jpg",
}

SEED_IMAGES_DIR = ROOT / "database" / "seed" / "images"

# (factory key, name, category name, price, units_per_box, available, image key)
PRODUCTS = [
    ("dal", "مكرونة نوبو-كوع", "الحبوب والنشويات", 30000, 20, True, "nobo"),
    ("dal", "دقيق سيقا الخباز", "الدقيق", 45000, 10, False, "sayga"),
    ("dal", "دقيق زادنا للكسرة و العصيدة", "الدقيق", 84000, 20, True, "zadna"),
    ("dal", "لبن كابو المجفف", "المعلبات والألبان", 108000, 24, True, "milk"),
    ("jazira", "دقيق الخباز بلدي", "الدقيق", 47500, 10, True, "sayga"),
    ("jazira", "مكرونة أسرة كوع", "الحبوب والنشويات", 28500, 20, True, "nobo"),
    ("jazira", "لبن مجفف كامل الدسم", "المعلبات والألبان", 112000, 24, True, "milk"),
    ("amal", "دقيق فاخر 25 كجم", "الدقيق", 78000, 4, True, "zadna"),
    ("amal", "سكر ناعم 50 كجم", "السكريات", 70500, 1, True, None),
    ("nile", "مكرونة سباغيتي", "الحبوب والنشويات", 31500, 24, True, "nobo"),
    ("nile", "سكر أبيض 50 كجم", "السكريات", 68000, 1, True, None),
    ("nile", "لبن النيل المجفف", "المعلبات والألبان", 104500, 24, True, "milk"),
]


def load_seed_image(filename):
    """Read a demo image stored under database/seed/images for DB insertion."""
    path = SEED_IMAGES_DIR / filename
    if not path.is_file():
        raise FileNotFoundError(f"Missing database seed image: {path}")
    data = path.read_bytes()
    mime = mimetypes.guess_type(path.name)[0]
    if not mime:
        raise ValueError(f"Unsupported seed image type: {path.name}")
    return {
        "data": data,
        "file_name": path.name,
        "mime_type": mime,
        "size_bytes": len(data),
    }


def seed_site_assets():
    """Store the FoodX logo in the database (existing assets are preserved)."""
    for asset_key, filename in SITE_ASSETS.items():
        asset = load_seed_image(filename)
        db.session.execute(
            text(
                "INSERT INTO site_assets "
                "(asset_key, file_name, mime_type, size_bytes, data, updated_at) "
                "VALUES (:asset_key, :file_name, :mime_type, :size_bytes, "
                "        :data, CURRENT_TIMESTAMP) "
                "ON CONFLICT (asset_key) DO NOTHING"
            ),
            {
                "asset_key": asset_key,
                "file_name": asset["file_name"],
                "mime_type": asset["mime_type"],
                "size_bytes": asset["size_bytes"],
                "data": asset["data"],
            },
        )


def ensure_admin_account(password_hash):
    """Ensure at least one Admin account exists; Admin accounts have no wallet."""
    existing = db.session.execute(
        text(
            "SELECT id, username FROM users "
            "WHERE role = 'Admin' ORDER BY id LIMIT 1"
        )
    ).mappings().first()
    if existing:
        admin_id = existing["id"]
        admin_username = existing["username"]
        created = False
    else:
        conflict = db.session.execute(
            text("SELECT id FROM users WHERE username = :u OR email = :e"),
            {"u": ADMIN_USERNAME, "e": ADMIN_EMAIL},
        ).fetchone()
        if conflict:
            raise RuntimeError(
                "Cannot seed Admin account: demo_admin username/email is "
                "already used by a non-Admin user."
            )
        admin_id = db.session.execute(
            text(
                "INSERT INTO users (username, email, password, role, phone) "
                "VALUES (:username, :email, :password, 'Admin', '0900000009') "
                "RETURNING id"
            ),
            {
                "username": ADMIN_USERNAME,
                "email": ADMIN_EMAIL,
                "password": password_hash,
            },
        ).scalar_one()
        admin_username = ADMIN_USERNAME
        created = True

    db.session.execute(
        text("INSERT INTO admins (id) VALUES (:id) ON CONFLICT (id) DO NOTHING"),
        {"id": admin_id},
    )
    # Admin accounts never own a wallet.
    db.session.execute(
        text("DELETE FROM wallets WHERE user_id = :id"),
        {"id": admin_id},
    )
    return admin_username, created


def seed():
    app = create_app()
    with app.app_context():
        category_ids = {}
        for name, description in CATEGORIES:
            db.session.execute(
                text(
                    "INSERT INTO categories (name, description) "
                    "VALUES (:name, :description) "
                    "ON CONFLICT (name) DO NOTHING"
                ),
                {"name": name, "description": description},
            )
            category_ids[name] = db.session.execute(
                text("SELECT id FROM categories WHERE name = :name"),
                {"name": name},
            ).scalar_one()

        seed_site_assets()

        password_hash = generate_password_hash(DEMO_PASSWORD)
        admin_username, admin_created = ensure_admin_account(password_hash)

        existing_manufacturers = db.session.execute(
            text("SELECT COUNT(*) FROM manufacturers")
        ).scalar_one()
        existing_products = db.session.execute(
            text("SELECT COUNT(*) FROM products")
        ).scalar_one()

        if existing_manufacturers > 0 or existing_products > 0:
            db.session.commit()
            print("Categories, site assets and Admin account are ready. Existing manufacturers/products found; skipping demo catalog.")
            print(f"  admin:    {admin_username} / {DEMO_PASSWORD} (no wallet)")
            return

        factory_ids = {}
        for username, factory_name, address, account_number in FACTORIES:
            user_id = db.session.execute(
                text(
                    "INSERT INTO users (username, email, password, role, phone) "
                    "VALUES (:username, :email, :password, 'Manufacturer', :phone) "
                    "RETURNING id"
                ),
                {
                    "username": username,
                    "email": f"{username}@demo.foodx.local",
                    "password": password_hash,
                    "phone": "0900000000",
                },
            ).scalar_one()
            db.session.execute(
                text(
                    "INSERT INTO manufacturers "
                    "(id, commercial_register, address, have_cars, factory_name, "
                    " bank_account_name, bank_name, account_number) "
                    "VALUES (:id, :cr, :address, true, :factory_name, "
                    "        :account_name, 'بنك الخرطوم', :account_number)"
                ),
                {
                    "id": user_id,
                    "cr": account_number,
                    "address": address,
                    "factory_name": factory_name,
                    "account_name": factory_name,
                    "account_number": account_number,
                },
            )
            factory_ids[username] = user_id
            db.session.execute(
                text(
                    "INSERT INTO wallets (user_id, balance, frozen_balance) "
                    "VALUES (:id, 0, 0) ON CONFLICT (user_id) DO NOTHING"
                ),
                {"id": user_id},
            )

        images = {
            key: load_seed_image(filename) for key, filename in IMAGES.items()
        }
        factory_by_key = {
            "nile": factory_ids["demo_factory_nile"],
            "jazira": factory_ids["demo_factory_jazira"],
            "amal": factory_ids["demo_factory_amal"],
            "dal": factory_ids["demo_factory_dal"],
        }
        for factory_key, name, category_name, price, units, available, image_key in PRODUCTS:
            product_id = db.session.execute(
                text(
                    "INSERT INTO products "
                    "(category_id, manufacturer_id, name, price, status, "
                    " units_per_box, is_available) "
                    "VALUES (:category_id, :manufacturer_id, :name, :price, 'active', "
                    "        :units, :available) "
                    "RETURNING id"
                ),
                {
                    "category_id": category_ids[category_name],
                    "manufacturer_id": factory_by_key[factory_key],
                    "name": name,
                    "price": price,
                    "units": units,
                    "available": available,
                },
            ).scalar_one()
            if image_key:
                image = images[image_key]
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
                        "alt_text": name,
                        "image_data": image["data"],
                        "mime_type": image["mime_type"],
                        "file_name": image["file_name"],
                        "size_bytes": image["size_bytes"],
                    },
                )

        demo_merchant = db.session.execute(
            text("SELECT id FROM users WHERE username = 'demo_merchant'")
        ).fetchone()
        if not demo_merchant:
            merchant_id = db.session.execute(
                text(
                    "INSERT INTO users (username, email, password, role, phone) "
                    "VALUES ('demo_merchant', 'demo_merchant@demo.foodx.local', "
                    "        :password, 'merchant', '0900000001') "
                    "RETURNING id"
                ),
                {"password": password_hash},
            ).scalar_one()
            db.session.execute(
                text(
                    "INSERT INTO merchants (id, shipping_address, nationa_num) "
                    "VALUES (:id, 'الخرطوم، السوق الكبير', 199999999)"
                ),
                {"id": merchant_id},
            )
            db.session.execute(
                text(
                    "INSERT INTO wallets (user_id, balance, frozen_balance) "
                    "VALUES (:id, 250000, 0) "
                    "ON CONFLICT (user_id) DO UPDATE "
                    "SET balance = EXCLUDED.balance, "
                    "    frozen_balance = EXCLUDED.frozen_balance, "
                    "    updated_at = CURRENT_TIMESTAMP"
                ),
                {"id": merchant_id},
            )

        db.session.commit()
        print("Demo seed completed:")
        print(f"  admin:    {admin_username} / {DEMO_PASSWORD} (no wallet)")
        print(f"  merchant: demo_merchant / {DEMO_PASSWORD} (wallet 250,000 SDG)")
        for username, factory_name, _address, _account in FACTORIES:
            print(f"  factory:  {username} / {DEMO_PASSWORD} ({factory_name})")


if __name__ == "__main__":
    seed()
