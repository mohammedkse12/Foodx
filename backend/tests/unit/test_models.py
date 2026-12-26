"""Unit tests for SQLAlchemy model definitions."""
from app.models import (
    Admin,
    BankAccount,
    Category,
    Debt,
    Manufacturer,
    Merchant,
    Notification,
    Order,
    OrderItem,
    Product,
    ProductImage,
    ProductReview,
    Return,
    ReturnItem,
    SchemaMigration,
    SiteAsset,
    TopupRequest,
    Transaction,
    User,
    Wallet,
    WithdrawalRequest,
)


def test_base_model_to_dict():
    category = Category(name="drinks", description="cold drinks")
    assert category.to_dict() == {"id": None, "name": "drinks", "description": "cold drinks"}


def test_all_models_have_expected_tables():
    expected = {
        User: "users",
        Admin: "admins",
        Manufacturer: "manufacturers",
        Merchant: "merchants",
        Category: "categories",
        Product: "products",
        ProductImage: "product_images",
        Order: "orders",
        OrderItem: "order_items",
        Debt: "debts",
        Wallet: "wallets",
        Transaction: "transactions",
        TopupRequest: "topup_requests",
        WithdrawalRequest: "withdrawal_requests",
        BankAccount: "bank_accounts",
        SiteAsset: "site_assets",
        Notification: "notifications",
        ProductReview: "product_reviews",
        Return: "returns",
        ReturnItem: "return_items",
        SchemaMigration: "schema_migrations",
    }
    for model, table_name in expected.items():
        assert model.__tablename__ == table_name
        columns = {column.name for column in model.__table__.columns}
        assert columns == set(model.__table__.c.keys())


def test_model_relationships_configured():
    assert {"admin", "manufacturer", "merchant", "wallet", "notifications"} <= set(
        User.__mapper__.relationships.keys()
    )
    assert {"user", "products", "orders"} <= set(
        Manufacturer.__mapper__.relationships.keys()
    )
    assert "wallet" in User.__mapper__.relationships
    assert "products" in Manufacturer.__mapper__.relationships
    assert "orders" in Merchant.__mapper__.relationships
    assert "images" in Product.__mapper__.relationships
    assert "items" in Order.__mapper__.relationships
    assert "transactions" in Wallet.__mapper__.relationships
    assert "returns" in Order.__mapper__.relationships
