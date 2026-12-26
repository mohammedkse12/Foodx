"""Integration tests for order escrow release on merchant delivery acceptance."""
from sqlalchemy import text

from app.extensions import db


def create_order(client, items, payment="full"):
    response = client.post(
        "/api/orders",
        json={"payment": payment, "items": items},
    )
    assert response.status_code == 201, response.get_data(as_text=True)
    return response.get_json()


def balances(app, user_id):
    with app.app_context():
        row = db.session.execute(
            text(
                "SELECT balance, frozen_balance FROM wallets WHERE user_id = :uid"
            ),
            {"uid": user_id},
        ).mappings().one()
        return round(float(row["balance"]), 2), round(float(row["frozen_balance"]), 2)


def order_row(app, order_id):
    with app.app_context():
        return dict(db.session.execute(
            text(
                "SELECT status, payment_status, held_amount, delivered_at "
                "FROM orders WHERE id = :id"
            ),
            {"id": order_id},
        ).mappings().one())


class TestOrderDeliveryAcceptance:
    def test_accept_delivery_releases_escrow_to_available_balance(
        self, app, client, merchant, merchant2, factory1, admin, seed_data
    ):
        p1 = seed_data["products"]["p1"]
        merchant_id = seed_data["users"]["merchant"]
        factory_id = seed_data["users"]["factory1"]
        body = create_order(merchant, [{"product_id": p1, "quantity": 2}])
        order_id = body["orders"][0]["id"]
        path = f"/api/orders/{order_id}/accept-delivery"

        assert balances(app, factory_id) == (0.0, 60000.0)
        assert balances(app, merchant_id) == (140000.0, 0.0)

        # Authentication, role and ownership checks run before any release.
        assert client.post(path).status_code == 401
        for actor in (factory1, admin):
            forbidden = actor.post(path)
            assert forbidden.status_code == 403
            assert forbidden.get_json()["code"] == "FORBIDDEN"
        other = merchant2.post(path)
        assert other.status_code == 404
        assert other.get_json()["code"] == "NOT_FOUND"
        assert balances(app, factory_id) == (0.0, 60000.0)

        response = merchant.post(path)
        assert response.status_code == 200, response.get_data(as_text=True)
        payload = response.get_json()
        assert payload["id"] == order_id
        assert payload["factory_name"] == "مصنع الاختبار الأول"
        assert payload["total"] == 60000.0
        assert payload["status"] == "completed"
        assert payload["payment_status"] == "Paid"
        assert payload["held_amount"] == 0.0
        assert payload["delivered_at"] is not None
        assert payload["order_date"] is not None

        assert balances(app, factory_id) == (60000.0, 0.0)
        assert balances(app, merchant_id) == (140000.0, 0.0)
        row = order_row(app, order_id)
        assert row["status"] == "completed"
        assert row["payment_status"] == "Paid"
        assert round(float(row["held_amount"]), 2) == 0.0
        assert row["delivered_at"] is not None

        # Repeating acceptance is rejected and never pays the factory twice.
        again = merchant.post(path)
        assert again.status_code == 409
        assert again.get_json()["code"] == "ALREADY_DELIVERED"
        assert balances(app, factory_id) == (60000.0, 0.0)

        # The alias endpoint behaves identically.
        alias = merchant.post(f"/api/orders/{order_id}/accept")
        assert alias.status_code == 409
        assert alias.get_json()["code"] == "ALREADY_DELIVERED"

    def test_accept_one_factory_order_releases_only_that_factories_escrow(
        self, app, merchant, seed_data
    ):
        p1 = seed_data["products"]["p1"]
        p3 = seed_data["products"]["p3"]
        factory1_id = seed_data["users"]["factory1"]
        factory2_id = seed_data["users"]["factory2"]
        body = create_order(
            merchant,
            [
                {"product_id": p1, "quantity": 1},
                {"product_id": p3, "quantity": 2},
            ],
        )
        orders = {
            order["factory_name"]: order for order in body["orders"]
        }
        first_factory_order = orders["مصنع الاختبار الأول"]["id"]
        second_factory_order = orders["مصنع الاختبار الثاني"]["id"]
        assert balances(app, factory1_id) == (0.0, 30000.0)
        assert balances(app, factory2_id) == (0.0, 20000.0)

        accepted = merchant.post(f"/api/orders/{first_factory_order}/accept-delivery")
        assert accepted.status_code == 200
        assert balances(app, factory1_id) == (30000.0, 0.0)
        assert balances(app, factory2_id) == (0.0, 20000.0)
        assert order_row(app, first_factory_order)["status"] == "completed"
        assert order_row(app, second_factory_order)["status"] == "pending"

        accepted_second = merchant.post(
            f"/api/orders/{second_factory_order}/accept-delivery"
        )
        assert accepted_second.status_code == 200
        assert balances(app, factory2_id) == (20000.0, 0.0)

    def test_pay_debt_before_delivery_increases_escrow_and_is_released(
        self, app, merchant, seed_data
    ):
        p1 = seed_data["products"]["p1"]
        merchant_id = seed_data["users"]["merchant"]
        factory_id = seed_data["users"]["factory1"]
        body = create_order(
            merchant,
            [{"product_id": p1, "quantity": 1}],
            payment="deferred",
        )
        order_id = body["orders"][0]["id"]
        # Total 30000, deposit 15000, debt 15000.
        assert balances(app, merchant_id) == (185000.0, 0.0)
        assert balances(app, factory_id) == (0.0, 15000.0)
        assert round(float(order_row(app, order_id)["held_amount"]), 2) == 15000.0

        debt = merchant.get("/api/debts").get_json()[0]
        assert merchant.post(f"/api/debts/{debt['id']}/pay").status_code == 200
        assert balances(app, merchant_id) == (170000.0, 0.0)
        assert balances(app, factory_id) == (0.0, 30000.0)
        row = order_row(app, order_id)
        assert row["payment_status"] == "Paid"
        assert round(float(row["held_amount"]), 2) == 30000.0

        accepted = merchant.post(f"/api/orders/{order_id}/accept-delivery")
        assert accepted.status_code == 200
        assert balances(app, factory_id) == (30000.0, 0.0)
        row = order_row(app, order_id)
        assert row["status"] == "completed"
        assert round(float(row["held_amount"]), 2) == 0.0

    def test_pay_debt_after_delivery_credits_available_balance(
        self, app, merchant, seed_data
    ):
        p1 = seed_data["products"]["p1"]
        merchant_id = seed_data["users"]["merchant"]
        factory_id = seed_data["users"]["factory1"]
        body = create_order(
            merchant,
            [{"product_id": p1, "quantity": 1}],
            payment="deferred",
        )
        order_id = body["orders"][0]["id"]

        accepted = merchant.post(f"/api/orders/{order_id}/accept-delivery")
        assert accepted.status_code == 200
        assert balances(app, factory_id) == (15000.0, 0.0)
        row = order_row(app, order_id)
        assert row["status"] == "completed"
        assert row["payment_status"] == "Pending"
        assert round(float(row["held_amount"]), 2) == 0.0

        debt = merchant.get("/api/debts").get_json()[0]
        assert merchant.post(f"/api/debts/{debt['id']}/pay").status_code == 200
        assert balances(app, merchant_id) == (170000.0, 0.0)
        assert balances(app, factory_id) == (30000.0, 0.0)
        row = order_row(app, order_id)
        assert row["payment_status"] == "Paid"
        assert round(float(row["held_amount"]), 2) == 0.0

    def test_cancelled_order_cannot_be_accepted(self, app, merchant, seed_data):
        p1 = seed_data["products"]["p1"]
        factory_id = seed_data["users"]["factory1"]
        body = create_order(merchant, [{"product_id": p1, "quantity": 1}])
        order_id = body["orders"][0]["id"]
        with app.app_context():
            db.session.execute(
                text("UPDATE orders SET status = 'cancelled' WHERE id = :id"),
                {"id": order_id},
            )
            db.session.commit()

        response = merchant.post(f"/api/orders/{order_id}/accept-delivery")
        assert response.status_code == 409
        assert response.get_json()["code"] == "ORDER_CANCELLED"
        assert balances(app, factory_id) == (0.0, 30000.0)
        assert order_row(app, order_id)["status"] == "cancelled"
        assert order_row(app, order_id)["delivered_at"] is None

    def test_delivery_fails_atomically_when_frozen_balance_is_insufficient(
        self, app, merchant, seed_data
    ):
        p1 = seed_data["products"]["p1"]
        factory_id = seed_data["users"]["factory1"]
        body = create_order(merchant, [{"product_id": p1, "quantity": 1}])
        order_id = body["orders"][0]["id"]
        with app.app_context():
            db.session.execute(
                text(
                    "UPDATE wallets SET frozen_balance = 1000 WHERE user_id = :uid"
                ),
                {"uid": factory_id},
            )
            db.session.commit()

        response = merchant.post(f"/api/orders/{order_id}/accept-delivery")
        assert response.status_code == 409
        assert response.get_json()["code"] == "INSUFFICIENT_FROZEN_BALANCE"
        assert balances(app, factory_id) == (0.0, 1000.0)
        row = order_row(app, order_id)
        assert row["status"] == "pending"
        assert row["delivered_at"] is None
        assert round(float(row["held_amount"]), 2) == 30000.0

    def test_delivery_fails_when_factory_wallet_is_missing(
        self, app, merchant, seed_data
    ):
        p1 = seed_data["products"]["p1"]
        factory_id = seed_data["users"]["factory1"]
        body = create_order(merchant, [{"product_id": p1, "quantity": 1}])
        order_id = body["orders"][0]["id"]
        with app.app_context():
            db.session.execute(
                text("DELETE FROM wallets WHERE user_id = :uid"),
                {"uid": factory_id},
            )
            db.session.commit()

        response = merchant.post(f"/api/orders/{order_id}/accept-delivery")
        assert response.status_code == 409
        assert response.get_json()["code"] == "WALLET_MISSING"
        row = order_row(app, order_id)
        assert row["status"] == "pending"
        assert row["delivered_at"] is None

    def test_accept_missing_order_returns_not_found(self, merchant):
        response = merchant.post("/api/orders/999999/accept-delivery")
        assert response.status_code == 404
        assert response.get_json()["code"] == "NOT_FOUND"
