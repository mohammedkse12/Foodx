"""Persistence for orders, debts and order-held escrow amounts."""
from sqlalchemy import bindparam, text

from ..extensions import db


def _lock_clause():
    return " FOR UPDATE" if db.engine.dialect.name == "postgresql" else ""


ORDER_DETAIL_SELECT = """
SELECT o.id, o.merchant_id, o.manufacturer_id, o.total_amount,
       o.order_date, o.status, o.updated_at, o.payment_status,
       o.held_amount, o.delivered_at,
       COALESCE(m.factory_name, fu.username, 'مصنع') AS factory_name,
       mu.username AS merchant_username
FROM orders o
JOIN manufacturers m ON m.id = o.manufacturer_id
LEFT JOIN users fu ON fu.id = o.manufacturer_id
JOIN merchants me ON me.id = o.merchant_id
LEFT JOIN users mu ON mu.id = o.merchant_id
"""


class OrderRepository:
    """SQL data access for merchant orders, order lines and debts."""

    def fetch_products(self, product_ids):
        stmt = text(
            "SELECT p.id, p.name, p.price, p.is_available, p.status, "
            "       p.manufacturer_id, "
            "       COALESCE(m.factory_name, u.username, 'مصنع') AS factory_name "
            "FROM products p "
            "JOIN manufacturers m ON m.id = p.manufacturer_id "
            "LEFT JOIN users u ON u.id = m.id "
            "WHERE p.id IN :ids"
        ).bindparams(bindparam("ids", expanding=True))
        rows = db.session.execute(stmt, {"ids": list(product_ids)}).mappings().all()
        return [dict(row) for row in rows]

    def merchant_has_open_debt(self, merchant_id):
        return db.session.execute(
            text(
                "SELECT 1 FROM debts "
                "WHERE merchant_id = :merchant_id AND paid_at IS NULL LIMIT 1"
            ),
            {"merchant_id": merchant_id},
        ).fetchone() is not None

    def insert_order(
        self, merchant_id, manufacturer_id, total_amount, payment_status, held_amount
    ):
        return db.session.execute(
            text(
                "INSERT INTO orders "
                "(merchant_id, manufacturer_id, total_amount, status, "
                " payment_status, held_amount) "
                "VALUES (:merchant_id, :manufacturer_id, :total_amount, 'pending', "
                "        :payment_status, :held_amount) "
                "RETURNING id"
            ),
            {
                "merchant_id": merchant_id,
                "manufacturer_id": manufacturer_id,
                "total_amount": total_amount,
                "payment_status": payment_status,
                "held_amount": held_amount,
            },
        ).scalar_one()

    def insert_order_item(self, order_id, product_id, quantity, price):
        db.session.execute(
            text(
                "INSERT INTO order_items (order_id, product_id, quantity, price) "
                "VALUES (:order_id, :product_id, :quantity, :price)"
            ),
            {
                "order_id": order_id,
                "product_id": product_id,
                "quantity": quantity,
                "price": price,
            },
        )

    def insert_debt(self, order_id, merchant_id, manufacturer_id, amount):
        db.session.execute(
            text(
                "INSERT INTO debts "
                "(order_id, merchant_id, manufacturer_id, amount) "
                "VALUES (:order_id, :merchant_id, :manufacturer_id, :amount)"
            ),
            {
                "order_id": order_id,
                "merchant_id": merchant_id,
                "manufacturer_id": manufacturer_id,
                "amount": amount,
            },
        )

    def get_debt_for_update(self, debt_id, merchant_id):
        row = db.session.execute(
            text(
                "SELECT id, order_id, manufacturer_id, amount, paid_at "
                "FROM debts WHERE id = :id AND merchant_id = :merchant_id"
                + _lock_clause()
            ),
            {"id": debt_id, "merchant_id": merchant_id},
        ).mappings().first()
        return dict(row) if row is not None else None

    def get_order_for_update(self, order_id):
        row = db.session.execute(
            text(
                "SELECT id, merchant_id, manufacturer_id, total_amount, status, "
                "       payment_status, held_amount, delivered_at "
                "FROM orders WHERE id = :id"
                + _lock_clause()
            ),
            {"id": order_id},
        ).mappings().first()
        return dict(row) if row is not None else None

    def get_order_detail(self, order_id):
        row = db.session.execute(
            text(ORDER_DETAIL_SELECT + " WHERE o.id = :id"), {"id": order_id}
        ).mappings().first()
        return dict(row) if row is not None else None

    def list_orders_for_merchant(self, merchant_id):
        rows = db.session.execute(
            text(
                ORDER_DETAIL_SELECT
                + " WHERE o.merchant_id = :merchant_id "
                "ORDER BY o.order_date DESC, o.id DESC"
            ),
            {"merchant_id": merchant_id},
        ).mappings().all()
        return [dict(row) for row in rows]

    def list_orders_for_manufacturer(self, manufacturer_id):
        rows = db.session.execute(
            text(
                ORDER_DETAIL_SELECT
                + " WHERE o.manufacturer_id = :manufacturer_id "
                "ORDER BY o.order_date DESC, o.id DESC"
            ),
            {"manufacturer_id": manufacturer_id},
        ).mappings().all()
        return [dict(row) for row in rows]

    def factory_name(self, manufacturer_id):
        return db.session.execute(
            text(
                "SELECT COALESCE(m.factory_name, u.username, 'مصنع') AS factory_name "
                "FROM manufacturers m LEFT JOIN users u ON u.id = m.id "
                "WHERE m.id = :id"
            ),
            {"id": manufacturer_id},
        ).scalar_one_or_none()

    def mark_debt_paid(self, debt_id):
        db.session.execute(
            text("UPDATE debts SET paid_at = CURRENT_TIMESTAMP WHERE id = :id"),
            {"id": debt_id},
        )

    def mark_order_fully_paid(self, order_id):
        db.session.execute(
            text(
                "UPDATE orders SET payment_status = 'Paid', "
                "updated_at = CURRENT_TIMESTAMP WHERE id = :id"
            ),
            {"id": order_id},
        )

    def increment_order_held(self, order_id, amount):
        db.session.execute(
            text(
                "UPDATE orders SET held_amount = held_amount + :amount, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = :id"
            ),
            {"amount": amount, "id": order_id},
        )

    def mark_order_delivered(self, order_id):
        db.session.execute(
            text(
                "UPDATE orders SET status = 'completed', "
                "delivered_at = CURRENT_TIMESTAMP, held_amount = 0, "
                "updated_at = CURRENT_TIMESTAMP WHERE id = :id"
            ),
            {"id": order_id},
        )
