"""Integration tests for merchant wallet, top-ups, receipts, debts and orders."""
from decimal import Decimal
from io import BytesIO

import pytest
from sqlalchemy import text

from app.extensions import db
from app.routes.api_common import ensure_wallet, insert_transaction
from tests.helpers import JPEG_BYTES, PDF_BYTES, PNG_BYTES, WEBP_BYTES


def topup_form(
    reference="TOPUP-001",
    amount="15000",
    receipt=("receipt.pdf", PDF_BYTES, "application/pdf"),
    **extra,
):
    data = {"amount": amount, "reference": reference}
    if receipt is not None:
        filename, content, mime = receipt
        data["receipt"] = (BytesIO(content), filename, mime)
    data.update(extra)
    return data


def realmoney(value):
    return round(float(value), 2)


def wallet_row(app, user_id):
    with app.app_context():
        return db.session.execute(
            text(
                "SELECT balance, frozen_balance FROM wallets WHERE user_id = :uid"
            ),
            {"uid": user_id},
        ).mappings().one()


def row_count(app, table, where="", params=None):
    with app.app_context():
        sql = f"SELECT COUNT(*) FROM {table}"
        if where:
            sql += f" WHERE {where}"
        return db.session.execute(text(sql), params or {}).scalar_one()


class TestWalletEndpoints:
    def test_wallet_balances(self, merchant, merchant2, seed_data):
        response = merchant.get("/api/wallet")
        assert response.status_code == 200
        assert response.get_json() == {
            "balance": 200000.0,
            "held": 0.0,
            "has_debt": False,
        }
        second = merchant2.get("/api/wallet")
        assert second.status_code == 200
        assert second.get_json()["balance"] == 0.0

    def test_bank_info_from_database(self, app, merchant):
        response = merchant.get("/api/wallet/bank-info")
        assert response.status_code == 200
        payload = response.get_json()
        assert set(payload) == {"bank", "account_name", "account_number", "note"}
        with app.app_context():
            row = db.session.execute(
                text(
                    "SELECT bank_name, account_name, account_number, note "
                    "FROM bank_accounts WHERE id = 1"
                )
            ).mappings().one()
        assert payload["bank"] == row["bank_name"]
        assert payload["account_name"] == row["account_name"]
        assert payload["account_number"] == row["account_number"]
        assert payload["note"] == (row["note"] or "")

    def test_bank_info_unavailable_when_inactive(self, app, merchant, factory1):
        with app.app_context():
            db.session.execute(
                text("UPDATE bank_accounts SET is_active = false WHERE id = 1")
            )
            db.session.commit()
        response = merchant.get("/api/wallet/bank-info")
        assert response.status_code == 503
        assert response.get_json()["code"] == "BANK_UNAVAILABLE"
        # Role check happens before the bank lookup.
        assert factory1.get("/api/wallet/bank-info").status_code == 403

    def test_wallet_role_guards(self, client, merchant, factory1, admin, seed_data):
        merchant_paths = [
            ("get", "/api/wallet"),
            ("get", "/api/wallet/bank-info"),
            ("get", "/api/wallet/topups"),
            ("post", "/api/wallet/topups"),
            ("get", "/api/wallet/transactions"),
            ("get", "/api/debts"),
            ("post", "/api/debts/1/pay"),
        ]
        for actor, expected in ((client, 401), (factory1, 403), (admin, 403)):
            for method, path in merchant_paths:
                kwargs = {"data": topup_form()} if path == "/api/wallet/topups" and method == "post" else {}
                response = getattr(actor, method)(path, **kwargs)
                assert response.status_code == expected, (method, path, response.get_data())
                if expected == 403:
                    assert response.get_json()["code"] == "FORBIDDEN"

    def test_wallet_created_on_demand(self, app, merchant2, seed_data):
        user_id = seed_data["users"]["merchant2"]
        with app.app_context():
            db.session.execute(
                text("DELETE FROM wallets WHERE user_id = :uid"), {"uid": user_id}
            )
            db.session.commit()
        response = merchant2.get("/api/wallet")
        assert response.status_code == 200
        assert response.get_json()["balance"] == 0.0
        with app.app_context():
            assert db.session.execute(
                text("SELECT 1 FROM wallets WHERE user_id = :uid"), {"uid": user_id}
            ).fetchone() is not None


class TestTopups:
    @pytest.mark.parametrize("receipt", [
        ("receipt.jpg", JPEG_BYTES, "image/jpeg"),
        ("receipt.png", PNG_BYTES, "image/png"),
        ("receipt.webp", WEBP_BYTES, "image/webp"),
        ("receipt.pdf", PDF_BYTES, "application/pdf"),
    ])
    def test_create_topup_with_receipt(
        self, app, merchant, seed_data, receipt
    ):
        filename, content, mime = receipt
        response = merchant.post(
            "/api/wallet/topups",
            data=topup_form(
                reference="TOPUP-100",
                amount="15000",
                receipt=receipt,
            ),
            content_type="multipart/form-data",
        )
        assert response.status_code == 201, response.get_data(as_text=True)
        topup = response.get_json()
        assert topup["amount"] == 15000.0
        assert topup["reference"] == "TOPUP-100"
        assert topup["receipt_name"] == filename
        assert topup["receipt_url"] == f"/api/receipts/{topup['id']}"
        assert topup["status"] == "pending"
        assert topup["reason"] == ""
        assert topup["created_at"] is not None
        assert topup["reviewed_at"] is None

        with app.app_context():
            row = db.session.execute(
                text(
                    "SELECT user_id, amount, reference, receipt_name, receipt_data, "
                    "       receipt_mime, receipt_size, status "
                    "FROM topup_requests WHERE id = :id"
                ),
                {"id": topup["id"]},
            ).mappings().one()
            assert row["user_id"] == seed_data["users"]["merchant"]
            assert float(row["amount"]) == 15000.0
            assert row["reference"] == "TOPUP-100"
            assert row["receipt_name"] == filename
            assert bytes(row["receipt_data"]) == content
            assert row["receipt_mime"] == mime
            assert row["receipt_size"] == len(content)
            assert row["status"] == "pending"

        listing = merchant.get("/api/wallet/topups")
        assert listing.status_code == 200
        assert [item["id"] for item in listing.get_json()] == [topup["id"]]

        served = merchant.get(topup["receipt_url"])
        assert served.status_code == 200
        assert served.data == content
        assert served.mimetype == mime

    def test_topup_validation(self, app, merchant):
        cases = [
            (lambda: topup_form(reference="TOPUP-BAD", amount="0"), "INVALID_AMOUNT"),
            (lambda: topup_form(reference="TOPUP-BAD", amount="-5"), "INVALID_AMOUNT"),
            (lambda: topup_form(reference="TOPUP-BAD", amount="1.5"), "INVALID_AMOUNT"),
            (lambda: topup_form(reference="TOPUP-BAD", amount="abc"), "INVALID_AMOUNT"),
            (lambda: {"reference": "TOPUP-BAD"}, "INVALID_AMOUNT"),
            (lambda: {"amount": "15000"}, "INVALID_REFERENCE"),
            (lambda: topup_form(reference="   "), "INVALID_REFERENCE"),
            (lambda: topup_form(reference="x" * 81), "INVALID_REFERENCE"),
            (lambda: topup_form(receipt=None), "INVALID_RECEIPT"),
            (lambda: topup_form(receipt=("note.txt", b"hello", "text/plain")),
             "INVALID_RECEIPT"),
            (lambda: topup_form(receipt=("fake.jpg", PNG_BYTES, "image/jpeg")),
             "INVALID_RECEIPT"),
            (lambda: topup_form(receipt=("mismatch.jpg", PNG_BYTES, "image/png")),
             "INVALID_RECEIPT"),
            (lambda: topup_form(receipt=("empty.pdf", b"", "application/pdf")),
             "INVALID_RECEIPT"),
            (lambda: topup_form(receipt=(
                "big.pdf",
                PDF_BYTES + b"x" * (2 * 1024 * 1024),
                "application/pdf",
            )), "INVALID_RECEIPT"),
        ]
        for make_data, code in cases:
            response = merchant.post(
                "/api/wallet/topups",
                data=make_data(),
                content_type="multipart/form-data",
            )
            assert response.status_code == 400, response.get_data(as_text=True)
            assert response.get_json()["code"] == code
        assert row_count(app, "topup_requests") == 0

    def test_duplicate_reference(self, merchant):
        first = merchant.post(
            "/api/wallet/topups",
            data=topup_form(reference="DUP-REF"),
            content_type="multipart/form-data",
        )
        assert first.status_code == 201
        duplicate = merchant.post(
            "/api/wallet/topups",
            data=topup_form(reference="DUP-REF"),
            content_type="multipart/form-data",
        )
        assert duplicate.status_code == 409
        assert duplicate.get_json()["code"] == "DUPLICATE_REFERENCE"
        trimmed = merchant.post(
            "/api/wallet/topups",
            data=topup_form(reference="  DUP-REF  "),
            content_type="multipart/form-data",
        )
        assert trimmed.status_code == 409
        assert trimmed.get_json()["code"] == "DUPLICATE_REFERENCE"

    def test_topups_isolated_per_merchant_and_sorted(self, merchant, merchant2):
        for reference in ("ORDER-A", "ORDER-B"):
            response = merchant.post(
                "/api/wallet/topups",
                data=topup_form(reference=reference),
                content_type="multipart/form-data",
            )
            assert response.status_code == 201
        other = merchant2.post(
            "/api/wallet/topups",
            data=topup_form(reference="OTHER-C"),
            content_type="multipart/form-data",
        )
        assert other.status_code == 201

        mine = merchant.get("/api/wallet/topups").get_json()
        assert [item["reference"] for item in mine] == ["ORDER-B", "ORDER-A"]
        theirs = merchant2.get("/api/wallet/topups").get_json()
        assert [item["reference"] for item in theirs] == ["OTHER-C"]

    def test_receipt_access_control_and_fallbacks(
        self, app, client, merchant, merchant2, factory1, admin, seed_data
    ):
        created = merchant.post(
            "/api/wallet/topups",
            data=topup_form(reference="ACCESS-1"),
            content_type="multipart/form-data",
        )
        assert created.status_code == 201
        url = created.get_json()["receipt_url"]

        assert client.get(url).status_code == 401
        assert merchant2.get(url).status_code == 403
        assert merchant2.get(url).get_json()["code"] == "FORBIDDEN"
        assert factory1.get(url).status_code == 403
        assert merchant.get(url).status_code == 200
        assert admin.get(url).status_code == 200
        missing = merchant.get("/api/receipts/999999")
        assert missing.status_code == 404
        assert missing.get_json()["code"] == "NOT_FOUND"

        merchant_id = seed_data["users"]["merchant"]
        with app.app_context():
            legacy_id = db.session.execute(
                text(
                    "INSERT INTO topup_requests "
                    "(user_id, amount, reference, receipt_url, receipt_name) "
                    "VALUES (:uid, 100, 'LEGACY-1', "
                    "        'https://legacy.example/receipt.pdf', 'legacy.pdf') "
                    "RETURNING id"
                ),
                {"uid": merchant_id},
            ).scalar_one()
            empty_id = db.session.execute(
                text(
                    "INSERT INTO topup_requests (user_id, amount, reference) "
                    "VALUES (:uid, 100, 'NO-RECEIPT') RETURNING id"
                ),
                {"uid": merchant_id},
            ).scalar_one()
            db.session.commit()

        redirect = merchant.get(f"/api/receipts/{legacy_id}")
        assert redirect.status_code == 302
        assert redirect.headers["Location"] == "https://legacy.example/receipt.pdf"
        no_file = merchant.get(f"/api/receipts/{empty_id}")
        assert no_file.status_code == 404
        assert no_file.get_json()["code"] == "NOT_FOUND"

        listed = {item["id"]: item for item in merchant.get("/api/wallet/topups").get_json()}
        assert listed[legacy_id]["receipt_url"] == "https://legacy.example/receipt.pdf"
        assert listed[empty_id]["receipt_url"] is None

    def test_receipt_headers(self, merchant):
        created = merchant.post(
            "/api/wallet/topups",
            data=topup_form(reference="HEADERS-1"),
            content_type="multipart/form-data",
        )
        response = merchant.get(created.get_json()["receipt_url"])
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "private, no-store"
        assert response.mimetype == "application/pdf"


class TestTransactionsEndpoint:
    def test_transactions_serialization(self, app, merchant, seed_data):
        user_id = seed_data["users"]["merchant"]
        with app.app_context():
            wallet = ensure_wallet(user_id)
            entries = [
                (Decimal("100.00"), "Deposit", "topup", "شحن"),
                (Decimal("40.00"), "Payment", "order", "دفع طلب"),
                (Decimal("15.00"), "Refund", "refund", "استرجاع"),
                (Decimal("25.00"), "Withdrawal", "bank_withdrawal", "سحب"),
                (Decimal("30.00"), "Payment", "debt_payment", "سداد دين"),
                (Decimal("60.00"), "Deposit", "order_earning", "إيراد"),
            ]
            for amount, tx_type, method, description in entries:
                insert_transaction(
                    wallet["id"], amount, tx_type,
                    payment_method=method, description=description,
                )
            db.session.commit()

        response = merchant.get("/api/wallet/transactions")
        assert response.status_code == 200
        rows = response.get_json()
        assert len(rows) == 6
        by_note = {row["note"]: row for row in rows}
        assert by_note["شحن"]["type"] == "topup"
        assert by_note["شحن"]["amount"] == 100.0
        assert by_note["دفع طلب"]["type"] == "order"
        assert by_note["دفع طلب"]["amount"] == -40.0
        assert by_note["استرجاع"]["type"] == "refund"
        assert by_note["استرجاع"]["amount"] == 15.0
        assert by_note["سحب"]["type"] == "withdrawal"
        assert by_note["سحب"]["amount"] == -25.0
        assert by_note["سداد دين"]["type"] == "debt_payment"
        assert by_note["سداد دين"]["amount"] == -30.0
        assert by_note["إيراد"]["type"] == "topup"
        assert by_note["إيراد"]["amount"] == 60.0
        for row in rows:
            assert row["created_at"] is not None
            assert set(row) == {"id", "type", "amount", "note", "created_at"}
        # Newest first (created_at desc, id desc).
        assert [row["note"] for row in rows] == [
            "إيراد",
            "سداد دين",
            "سحب",
            "استرجاع",
            "دفع طلب",
            "شحن",
        ]

    def test_transactions_empty_for_new_merchant(self, merchant2):
        response = merchant2.get("/api/wallet/transactions")
        assert response.status_code == 200
        assert response.get_json() == []


def _insert_debt(app, seed_data, merchant_id, factory_id, amount, order_total=100):
    with app.app_context():
        order_id = db.session.execute(
            text(
                "INSERT INTO orders (merchant_id, manufacturer_id, total_amount) "
                "VALUES (:m, :f, :total) RETURNING id"
            ),
            {"m": merchant_id, "f": factory_id, "total": order_total},
        ).scalar_one()
        debt_id = db.session.execute(
            text(
                "INSERT INTO debts (order_id, merchant_id, manufacturer_id, amount) "
                "VALUES (:o, :m, :f, :amount) RETURNING id"
            ),
            {"o": order_id, "m": merchant_id, "f": factory_id, "amount": amount},
        ).scalar_one()
        db.session.commit()
        return order_id, debt_id


class TestDebts:
    def test_list_and_pay_debt(self, app, merchant, merchant2, factory1, seed_data):
        merchant_id = seed_data["users"]["merchant"]
        factory1_id = seed_data["users"]["factory1"]
        factory2_id = seed_data["users"]["factory2"]
        order1, debt1 = _insert_debt(app, seed_data, merchant_id, factory1_id, 50)
        order2, debt2 = _insert_debt(app, seed_data, merchant_id, factory2_id, 25, 80)
        paid_order, paid_debt = _insert_debt(
            app, seed_data, merchant_id, factory1_id, 10
        )
        with app.app_context():
            db.session.execute(
                text("UPDATE debts SET paid_at = CURRENT_TIMESTAMP WHERE id = :id"),
                {"id": paid_debt},
            )
            db.session.execute(
                text("UPDATE orders SET payment_status = 'Paid' WHERE id = :id"),
                {"id": paid_order},
            )
            db.session.commit()

        listing = merchant.get("/api/debts")
        assert listing.status_code == 200
        debts = listing.get_json()
        assert [item["id"] for item in debts] == [debt1, debt2]
        assert debts[0] == {
            "id": debt1,
            "order_id": order1,
            "factory_name": "مصنع الاختبار الأول",
            "amount": 50.0,
            "due_date": None,
        }
        assert debts[1]["factory_name"] == "مصنع الاختبار الثاني"
        assert debts[1]["amount"] == 25.0
        assert merchant2.get("/api/debts").get_json() == []

        # Not owned / missing debts are 404.
        assert merchant2.post(f"/api/debts/{debt1}/pay").status_code == 404
        missing = merchant.post("/api/debts/999999/pay")
        assert missing.status_code == 404
        assert missing.get_json()["code"] == "NOT_FOUND"

        paid = merchant.post(f"/api/debts/{debt1}/pay")
        assert paid.status_code == 200
        assert paid.get_json() == {"ok": True}
        assert merchant.post(f"/api/debts/{debt1}/pay").status_code == 404

        with app.app_context():
            debt = db.session.execute(
                text("SELECT paid_at FROM debts WHERE id = :id"), {"id": debt1}
            ).mappings().one()
            assert debt["paid_at"] is not None
            order = db.session.execute(
                text("SELECT payment_status FROM orders WHERE id = :id"),
                {"id": order1},
            ).mappings().one()
            assert order["payment_status"] == "Paid"

            merchant_wallet = db.session.execute(
                text("SELECT id, balance FROM wallets WHERE user_id = :uid"),
                {"uid": merchant_id},
            ).mappings().one()
            factory_wallet = db.session.execute(
                text(
                    "SELECT id, balance, frozen_balance FROM wallets "
                    "WHERE user_id = :uid"
                ),
                {"uid": factory1_id},
            ).mappings().one()
            assert realmoney(merchant_wallet["balance"]) == 199950.0
            assert realmoney(factory_wallet["balance"]) == 0.0
            assert realmoney(factory_wallet["frozen_balance"]) == 50.0
            held = db.session.execute(
                text("SELECT held_amount FROM orders WHERE id = :id"),
                {"id": order1},
            ).scalar_one()
            assert realmoney(held) == 50.0

            merchant_tx = db.session.execute(
                text(
                    "SELECT amount, transaction_type, payment_method, description "
                    "FROM transactions WHERE wallet_id = :wid"
                ),
                {"wid": merchant_wallet["id"]},
            ).mappings().one()
            assert realmoney(merchant_tx["amount"]) == 50.0
            assert merchant_tx["transaction_type"] == "Payment"
            assert merchant_tx["payment_method"] == "debt_payment"
            assert str(order1) in merchant_tx["description"]
            assert "مصنع الاختبار الأول" in merchant_tx["description"]

            factory_tx = db.session.execute(
                text(
                    "SELECT amount, transaction_type, payment_method, description "
                    "FROM transactions WHERE wallet_id = :wid"
                ),
                {"wid": factory_wallet["id"]},
            ).mappings().one()
            assert realmoney(factory_tx["amount"]) == 50.0
            assert factory_tx["transaction_type"] == "Deposit"
            assert factory_tx["payment_method"] == "order_earning"
            assert str(order1) in factory_tx["description"]

        remaining = merchant.get("/api/debts").get_json()
        assert [item["id"] for item in remaining] == [debt2]
        wallet = merchant.get("/api/wallet").get_json()
        assert wallet["balance"] == 199950.0
        assert wallet["has_debt"] is True

        assert merchant.post(f"/api/debts/{debt2}/pay").status_code == 200
        assert merchant.get("/api/debts").get_json() == []
        assert merchant.get("/api/wallet").get_json()["has_debt"] is False
        assert merchant.get("/api/wallet").get_json()["balance"] == 199925.0

    def test_pay_debt_insufficient_balance(self, app, merchant, seed_data):
        merchant_id = seed_data["users"]["merchant"]
        factory_id = seed_data["users"]["factory1"]
        order_id, debt_id = _insert_debt(
            app, seed_data, merchant_id, factory_id, 300000
        )
        response = merchant.post(f"/api/debts/{debt_id}/pay")
        assert response.status_code == 400
        assert response.get_json()["code"] == "INSUFFICIENT_BALANCE"

        with app.app_context():
            assert db.session.execute(
                text("SELECT paid_at FROM debts WHERE id = :id"), {"id": debt_id}
            ).scalar_one() is None
            assert db.session.execute(
                text("SELECT payment_status FROM orders WHERE id = :id"),
                {"id": order_id},
            ).scalar_one() == "Pending"
        assert realmoney(wallet_row(app, merchant_id)["balance"]) == 200000.0
        assert realmoney(wallet_row(app, factory_id)["balance"]) == 0.0
        assert row_count(app, "transactions") == 0


class TestOrders:
    def test_order_role_guards(self, client, factory1, admin, seed_data):
        payload = {
            "items": [{"product_id": seed_data["products"]["p1"], "quantity": 1}],
            "payment": "full",
        }
        for actor, expected in ((client, 401), (factory1, 403), (admin, 403)):
            response = actor.post("/api/orders", json=payload)
            assert response.status_code == expected
            if expected == 403:
                assert response.get_json()["code"] == "FORBIDDEN"

    def test_order_validation(self, app, merchant, seed_data):
        p1 = seed_data["products"]["p1"]
        cases = [
            ({"payment": "card", "items": [{"product_id": p1, "quantity": 1}]},
             "INVALID_PAYMENT"),
            ({"items": [{"product_id": p1, "quantity": 1}]}, "INVALID_PAYMENT"),
            ({"payment": "full"}, "EMPTY_ORDER"),
            ({"payment": "full", "items": []}, "EMPTY_ORDER"),
            ({"payment": "full", "items": "x"}, "EMPTY_ORDER"),
            ({"payment": "full", "items": {"product_id": p1}}, "EMPTY_ORDER"),
            ({"payment": "full", "items": ["x"]}, "INVALID_ITEMS"),
            ({"payment": "full", "items": [{"quantity": 1}]}, "INVALID_ITEMS"),
            ({"payment": "full", "items": [{"product_id": "abc", "quantity": 1}]},
             "INVALID_ITEMS"),
            ({"payment": "full", "items": [{"product_id": p1, "quantity": 0}]},
             "INVALID_ITEMS"),
            ({"payment": "full", "items": [{"product_id": p1, "quantity": 1000}]},
             "INVALID_ITEMS"),
            ({"payment": "full", "items": [{"product_id": p1, "quantity": "x"}]},
             "INVALID_ITEMS"),
            ({"payment": "full", "items": [
                {"product_id": p1, "quantity": 600},
                {"product_id": p1, "quantity": 600},
            ]}, "INVALID_ITEMS"),
            ({"payment": "full", "items": [{"product_id": 999999, "quantity": 1}]},
             "PRODUCT_UNAVAILABLE"),
            ({"payment": "full", "items": [
                {"product_id": seed_data["products"]["p4"], "quantity": 1}
            ]}, "PRODUCT_UNAVAILABLE"),
            ({"payment": "full", "items": [
                {"product_id": seed_data["products"]["p5"], "quantity": 1}
            ]}, "PRODUCT_UNAVAILABLE"),
            ({"payment": "full", "items": [
                {"product_id": p1, "quantity": 1},
                {"product_id": 999999, "quantity": 1},
            ]}, "PRODUCT_UNAVAILABLE"),
        ]
        for payload, code in cases:
            response = merchant.post("/api/orders", json=payload)
            assert response.status_code == 400, payload
            assert response.get_json()["code"] == code, payload
        assert row_count(app, "orders") == 0
        assert row_count(app, "order_items") == 0
        assert row_count(app, "debts") == 0
        assert row_count(app, "transactions") == 0

    def test_full_order_single_factory(self, app, merchant, seed_data):
        p1 = seed_data["products"]["p1"]
        merchant_id = seed_data["users"]["merchant"]
        factory_id = seed_data["users"]["factory1"]
        response = merchant.post(
            "/api/orders",
            json={
                "payment": "full",
                "items": [{"product_id": p1, "quantity": 2}],
            },
        )
        assert response.status_code == 201, response.get_data(as_text=True)
        body = response.get_json()
        assert body["paid"] == 60000.0
        assert body["remaining"] == 0.0
        assert len(body["orders"]) == 1
        order = body["orders"][0]
        assert order["factory_name"] == "مصنع الاختبار الأول"
        assert order["total"] == 60000.0

        wallet = merchant.get("/api/wallet").get_json()
        assert wallet == {"balance": 140000.0, "held": 0.0, "has_debt": False}
        assert merchant.get("/api/wallet/transactions").get_json()[0]["type"] == "order"
        assert merchant.get("/api/wallet/transactions").get_json()[0]["amount"] == -60000.0

        # Paid money is escrowed in the factory's frozen balance until delivery.
        assert factory_balances(app, factory_id) == (0.0, 60000.0)

        with app.app_context():
            order_row = db.session.execute(
                text(
                    "SELECT merchant_id, manufacturer_id, total_amount, status, "
                    "       payment_status, held_amount, delivered_at "
                    "FROM orders WHERE id = :id"
                ),
                {"id": order["id"]},
            ).mappings().one()
            assert order_row["merchant_id"] == merchant_id
            assert order_row["manufacturer_id"] == factory_id
            assert realmoney(order_row["total_amount"]) == 60000.0
            assert order_row["status"] == "pending"
            assert order_row["payment_status"] == "Paid"
            assert realmoney(order_row["held_amount"]) == 60000.0
            assert order_row["delivered_at"] is None

            item = db.session.execute(
                text(
                    "SELECT product_id, quantity, price FROM order_items "
                    "WHERE order_id = :oid"
                ),
                {"oid": order["id"]},
            ).mappings().one()
            assert item["product_id"] == p1
            assert item["quantity"] == 2
            assert realmoney(item["price"]) == 30000.0

            merchant_tx = db.session.execute(
                text(
                    "SELECT t.amount, t.transaction_type, t.payment_method, t.description "
                    "FROM transactions t JOIN wallets w ON w.id = t.wallet_id "
                    "WHERE w.user_id = :uid"
                ),
                {"uid": merchant_id},
            ).mappings().one()
            assert realmoney(merchant_tx["amount"]) == 60000.0
            assert merchant_tx["transaction_type"] == "Payment"
            assert merchant_tx["payment_method"] == "order"
            assert str(order["id"]) in merchant_tx["description"]

            factory_tx = db.session.execute(
                text(
                    "SELECT t.amount, t.transaction_type, t.payment_method, t.description "
                    "FROM transactions t JOIN wallets w ON w.id = t.wallet_id "
                    "WHERE w.user_id = :uid"
                ),
                {"uid": factory_id},
            ).mappings().one()
            assert realmoney(factory_tx["amount"]) == 60000.0
            assert factory_tx["transaction_type"] == "Deposit"
            assert factory_tx["payment_method"] == "order_earning"
            assert "test_merchant" in factory_tx["description"]

        assert row_count(app, "debts") == 0

    def test_full_order_across_factories_and_duplicate_lines(
        self, app, merchant, seed_data
    ):
        p1 = seed_data["products"]["p1"]
        p3 = seed_data["products"]["p3"]
        response = merchant.post(
            "/api/orders",
            json={
                "payment": "full",
                "items": [
                    {"product_id": p1, "quantity": 1},
                    {"product_id": p1, "quantity": 1},
                    {"product_id": p3, "quantity": 2},
                ],
            },
        )
        assert response.status_code == 201
        body = response.get_json()
        # Duplicate p1 lines merge: p1 total 2 * 30000 = 60000,
        # p3 total 2 * 10000 = 20000, grand total 80000.
        assert body["paid"] == 80000.0
        assert body["remaining"] == 0.0
        assert len(body["orders"]) == 2
        assert {o["total"] for o in body["orders"]} == {60000.0, 20000.0}

        assert realmoney(wallet_row(app, seed_data["users"]["merchant"])["balance"]) == 120000.0
        assert realmoney(wallet_row(app, seed_data["users"]["merchant"])["frozen_balance"]) == 0.0
        assert factory_balances(app, seed_data["users"]["factory1"]) == (0.0, 60000.0)
        assert factory_balances(app, seed_data["users"]["factory2"]) == (0.0, 20000.0)

        with app.app_context():
            rows = db.session.execute(
                text(
                    "SELECT oi.order_id, oi.product_id, oi.quantity "
                    "FROM order_items oi JOIN orders o ON o.id = oi.order_id "
                    "WHERE o.merchant_id = :mid ORDER BY oi.product_id"
                ),
                {"mid": seed_data["users"]["merchant"]},
            ).mappings().all()
            assert [
                (row["product_id"], row["quantity"]) for row in rows
            ] == [(p1, 2), (p3, 2)]
            statuses = db.session.execute(
                text(
                    "SELECT payment_status FROM orders WHERE merchant_id = :mid"
                ),
                {"mid": seed_data["users"]["merchant"]},
            ).scalars().all()
            assert statuses == ["Paid", "Paid"]
        assert row_count(app, "debts") == 0

    def test_deferred_order_across_factories_and_debt_payment(
        self, app, merchant, seed_data
    ):
        p1 = seed_data["products"]["p1"]
        p3 = seed_data["products"]["p3"]
        merchant_id = seed_data["users"]["merchant"]
        factory1_id = seed_data["users"]["factory1"]
        factory2_id = seed_data["users"]["factory2"]

        response = merchant.post(
            "/api/orders",
            json={
                "payment": "deferred",
                "items": [
                    {"product_id": p1, "quantity": 1},
                    {"product_id": p3, "quantity": 3},
                ],
            },
        )
        assert response.status_code == 201, response.get_data(as_text=True)
        body = response.get_json()
        # Totals: factory1 30000, factory2 30000 => total 60000, deposit 30000.
        assert body["paid"] == 30000.0
        assert body["remaining"] == 30000.0
        assert len(body["orders"]) == 2
        assert sum(o["total"] for o in body["orders"]) == 60000.0
        assert {o["factory_name"] for o in body["orders"]} == {
            "مصنع الاختبار الأول",
            "مصنع الاختبار الثاني",
        }

        wallet = merchant.get("/api/wallet").get_json()
        assert wallet == {"balance": 170000.0, "held": 0.0, "has_debt": True}
        assert factory_balances(app, factory1_id) == (0.0, 15000.0)
        assert factory_balances(app, factory2_id) == (0.0, 15000.0)

        debts = merchant.get("/api/debts").get_json()
        assert len(debts) == 2
        assert sum(d["amount"] for d in debts) == 30000.0
        assert {d["factory_name"] for d in debts} == {
            "مصنع الاختبار الأول",
            "مصنع الاختبار الثاني",
        }
        assert all(d["amount"] == 15000.0 for d in debts)

        with app.app_context():
            rows = db.session.execute(
                text(
                    "SELECT id, manufacturer_id, total_amount, payment_status "
                    "FROM orders WHERE merchant_id = :mid"
                ),
                {"mid": merchant_id},
            ).mappings().all()
            assert len(rows) == 2
            for row in rows:
                assert realmoney(row["total_amount"]) == 30000.0
                assert row["payment_status"] == "Pending"
            tx_rows = db.session.execute(
                text(
                    "SELECT w.user_id, t.amount, t.transaction_type, t.payment_method "
                    "FROM transactions t JOIN wallets w ON w.id = t.wallet_id"
                )
            ).mappings().all()
            assert len(tx_rows) == 4
            merchant_txs = [r for r in tx_rows if r["user_id"] == merchant_id]
            assert len(merchant_txs) == 2
            assert all(
                realmoney(r["amount"]) == 15000.0
                and r["transaction_type"] == "Payment"
                and r["payment_method"] == "order"
                for r in merchant_txs
            )

        # Further deferred orders are blocked while a debt is open.
        blocked = merchant.post(
            "/api/orders",
            json={
                "payment": "deferred",
                "items": [{"product_id": p1, "quantity": 1}],
            },
        )
        assert blocked.status_code == 400
        assert blocked.get_json()["code"] == "HAS_DEBT"

        # A full order exceeding the wallet balance is blocked.
        too_big = merchant.post(
            "/api/orders",
            json={
                "payment": "full",
                "items": [{"product_id": p1, "quantity": 10}],
            },
        )
        assert too_big.status_code == 400
        assert too_big.get_json()["code"] == "INSUFFICIENT_BALANCE"

        for debt in debts:
            paid = merchant.post(f"/api/debts/{debt['id']}/pay")
            assert paid.status_code == 200
            assert paid.get_json() == {"ok": True}

        final_wallet = merchant.get("/api/wallet").get_json()
        assert final_wallet["balance"] == 140000.0
        assert final_wallet["held"] == 0.0
        assert final_wallet["has_debt"] is False
        assert factory_balances(app, factory1_id) == (0.0, 30000.0)
        assert factory_balances(app, factory2_id) == (0.0, 30000.0)
        transactions = merchant.get("/api/wallet/transactions").get_json()
        debt_txs = [t for t in transactions if t["type"] == "debt_payment"]
        assert len(debt_txs) == 2
        assert all(t["amount"] == -15000.0 for t in debt_txs)

        with app.app_context():
            statuses = db.session.execute(
                text("SELECT payment_status FROM orders WHERE merchant_id = :mid"),
                {"mid": merchant_id},
            ).scalars().all()
            assert statuses == ["Paid", "Paid"]
            unpaid = db.session.execute(
                text(
                    "SELECT COUNT(*) FROM debts WHERE merchant_id = :mid "
                    "AND paid_at IS NULL"
                ),
                {"mid": merchant_id},
            ).scalar_one()
            assert unpaid == 0

    def test_deferred_odd_total_rounds_up_deposit(self, app, merchant, seed_data):
        with app.app_context():
            product_id = db.session.execute(
                text(
                    "INSERT INTO products "
                    "(category_id, manufacturer_id, name, price, status, "
                    " units_per_box, is_available) "
                    "VALUES (:cid, :mid, 'منتج كسور', 100.01, 'active', 1, true) "
                    "RETURNING id"
                ),
                {
                    "cid": seed_data["categories"]["food"],
                    "mid": seed_data["users"]["factory1"],
                },
            ).scalar_one()
            db.session.commit()
        response = merchant.post(
            "/api/orders",
            json={
                "payment": "deferred",
                "items": [{"product_id": product_id, "quantity": 1}],
            },
        )
        assert response.status_code == 201
        body = response.get_json()
        # Half of 100.01 is 50.005 -> rounded up to 50.01 for the deposit.
        assert body["paid"] == 50.01
        assert body["remaining"] == 50.0
        debts = merchant.get("/api/debts").get_json()
        assert len(debts) == 1
        assert debts[0]["amount"] == 50.0
        assert merchant.get("/api/wallet").get_json()["balance"] == 199949.99
        assert merchant.get("/api/wallet").get_json()["held"] == 0.0
        assert factory_balances(app, seed_data["users"]["factory1"]) == (0.0, 50.01)


def factory_balances(app, user_id):
    with app.app_context():
        row = db.session.execute(
            text(
                "SELECT balance, frozen_balance FROM wallets WHERE user_id = :uid"
            ),
            {"uid": user_id},
        ).mappings().one()
        return realmoney(row["balance"]), realmoney(row["frozen_balance"])
