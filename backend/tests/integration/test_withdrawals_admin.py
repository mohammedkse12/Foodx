"""Integration tests for factory wallets, withdrawals and Admin review."""
from decimal import Decimal

from sqlalchemy import text

from app.extensions import db
from tests.helpers import PASSWORD_HASH


def set_balance(app, user_id, amount, frozen=0):
    with app.app_context():
        db.session.execute(
            text(
                "UPDATE wallets SET balance = :amount, frozen_balance = :frozen "
                "WHERE user_id = :uid"
            ),
            {"amount": amount, "frozen": frozen, "uid": user_id},
        )
        db.session.commit()


def wallet_amounts(app, user_id):
    with app.app_context():
        row = db.session.execute(
            text(
                "SELECT balance, frozen_balance FROM wallets WHERE user_id = :uid"
            ),
            {"uid": user_id},
        ).mappings().one()
        return round(float(row["balance"]), 2), round(float(row["frozen_balance"]), 2)


def create_withdrawal(client, amount, note=""):
    return client.post(
        "/api/factory/withdrawals",
        json={"amount": amount, "note": note},
    )


def withdrawal_rows(app):
    with app.app_context():
        return db.session.execute(
            text(
                "SELECT id, manufacturer_id, amount, note, status, reason, "
                "       reviewed_at, created_at FROM withdrawal_requests "
                "ORDER BY id"
            )
        ).mappings().all()


def factory_transactions(app, user_id):
    with app.app_context():
        return db.session.execute(
            text(
                "SELECT t.id, t.amount, t.transaction_type, t.payment_method, "
                "       t.description, t.status "
                "FROM transactions t JOIN wallets w ON w.id = t.wallet_id "
                "WHERE w.user_id = :uid ORDER BY t.id"
            ),
            {"uid": user_id},
        ).mappings().all()


class TestFactoryEndpointGuards:
    def test_factory_endpoints_require_manufacturer(
        self, client, merchant, admin, seed_data
    ):
        calls = [
            ("get", "/api/factory/wallet", {}),
            ("get", "/api/factory/withdrawals", {}),
            ("post", "/api/factory/withdrawals", {"json": {"amount": 100}}),
        ]
        for actor, expected in ((client, 401), (merchant, 403), (admin, 403)):
            for method, path, kwargs in calls:
                response = getattr(actor, method)(path, **kwargs)
                assert response.status_code == expected, (method, path)
                if expected == 403:
                    assert response.get_json()["code"] == "FORBIDDEN"

    def test_admin_endpoints_require_admin(
        self, client, merchant, factory1, seed_data
    ):
        calls = [
            ("get", "/api/admin/withdrawals", {}),
            (
                "post",
                "/api/admin/withdrawals/1/review",
                {"json": {"decision": "approve"}},
            ),
        ]
        for actor, expected in ((client, 401), (merchant, 403), (factory1, 403)):
            for method, path, kwargs in calls:
                response = getattr(actor, method)(path, **kwargs)
                assert response.status_code == expected, (method, path)
                if expected == 403:
                    assert response.get_json()["code"] == "FORBIDDEN"


class TestFactoryWallet:
    def test_wallet_and_bank_profile(self, factory1, factory2, factory3, seed_data):
        first = factory1.get("/api/factory/wallet")
        assert first.status_code == 200
        payload = first.get_json()
        assert payload["balance"] == 0.0
        assert payload["pending_total"] == 0
        assert payload["bank"] == {
            "factory_name": "مصنع الاختبار الأول",
            "account_name": "اسم حساب المصنع الأول",
            "bank_name": "بنك الاختبار",
            "account_number": "1234567",
        }

        second = factory2.get("/api/factory/wallet").get_json()
        assert second["balance"] == 0.0
        assert second["bank"] == {
            "factory_name": "مصنع الاختبار الثاني",
            "account_name": "",
            "bank_name": "",
            "account_number": "",
        }

        third = factory3.get("/api/factory/wallet").get_json()
        assert third["bank"] == {
            "factory_name": "مصنع الاختبار الثالث",
            "account_name": "اسم حساب المصنع الثالث",
            "bank_name": "بنك آخر",
            "account_number": "3333333",
        }

    def test_wallet_reflects_balance_and_pending_total(
        self, app, factory1, seed_data
    ):
        set_balance(app, seed_data["users"]["factory1"], 10000)
        response = factory1.get("/api/factory/wallet")
        assert response.status_code == 200
        payload = response.get_json()
        assert payload["balance"] == 10000.0
        assert payload["pending_total"] == 0

        created = create_withdrawal(factory1, 2500, "pending")
        assert created.status_code == 201
        payload = factory1.get("/api/factory/wallet").get_json()
        assert payload["balance"] == 10000.0
        assert payload["pending_total"] == 2500


class TestCreateWithdrawal:
    def test_validation_errors(self, app, factory1, factory2, seed_data):
        for payload in (
            {},
            {"amount": None},
            {"amount": 0},
            {"amount": -5},
            {"amount": "abc"},
            {"amount": 1.5},
            {"amount": True},
        ):
            response = factory1.post("/api/factory/withdrawals", json=payload)
            assert response.status_code == 400
            assert response.get_json()["code"] == "INVALID_AMOUNT"

        set_balance(app, seed_data["users"]["factory1"], 10000)
        too_long = create_withdrawal(factory1, 100, "x" * 301)
        assert too_long.status_code == 400
        assert too_long.get_json()["code"] == "INVALID_INPUT"

        incomplete_bank = create_withdrawal(factory2, 100, "note")
        assert incomplete_bank.status_code == 400
        assert incomplete_bank.get_json()["code"] == "BANK_INCOMPLETE"

        insufficient = create_withdrawal(factory1, 10001, "too much")
        assert insufficient.status_code == 400
        assert insufficient.get_json()["code"] == "INSUFFICIENT_BALANCE"

        assert withdrawal_rows(app) == []

    def test_create_reserves_pending_and_lists_history(
        self, app, factory1, factory2, seed_data
    ):
        factory1_id = seed_data["users"]["factory1"]
        set_balance(app, factory1_id, 10000)

        first = create_withdrawal(factory1, 4000, "  سحب أول  ")
        assert first.status_code == 201, first.get_data(as_text=True)
        body = first.get_json()
        assert body["amount"] == 4000.0
        assert body["note"] == "سحب أول"
        assert body["status"] == "pending"
        assert body["reason"] == ""
        assert body["created_at"] is not None
        assert body["reviewed_at"] is None

        wallet = factory1.get("/api/factory/wallet").get_json()
        assert wallet["balance"] == 10000.0
        assert wallet["pending_total"] == 4000

        blocked = create_withdrawal(factory1, 7000, "too much reserved")
        assert blocked.status_code == 400
        assert blocked.get_json()["code"] == "INSUFFICIENT_BALANCE"

        second = create_withdrawal(factory1, 6000, "سحب ثان")
        assert second.status_code == 201
        assert factory1.get("/api/factory/wallet").get_json()["pending_total"] == 10000

        over = create_withdrawal(factory1, 1, "over")
        assert over.status_code == 400
        assert over.get_json()["code"] == "INSUFFICIENT_BALANCE"

        listed = factory1.get("/api/factory/withdrawals")
        assert listed.status_code == 200
        items = listed.get_json()
        assert [item["id"] for item in items] == [
            second.get_json()["id"],
            body["id"],
        ]
        assert all(item["status"] == "pending" for item in items)
        assert factory2.get("/api/factory/withdrawals").get_json() == []

        rows = withdrawal_rows(app)
        assert len(rows) == 2
        assert {row["status"] for row in rows} == {"pending"}
        assert {row["manufacturer_id"] for row in rows} == {factory1_id}

    def test_note_length_boundary_allowed(self, app, factory1, seed_data):
        set_balance(app, seed_data["users"]["factory1"], 10000)
        response = create_withdrawal(factory1, 100, "x" * 300)
        assert response.status_code == 201
        assert len(response.get_json()["note"]) == 300


class TestAdminWithdrawalsListing:
    def test_listing_filters_and_serialization(
        self, app, factory1, factory3, admin, seed_data
    ):
        set_balance(app, seed_data["users"]["factory1"], 10000)
        set_balance(app, seed_data["users"]["factory3"], 8000)
        first = create_withdrawal(factory1, 1000, "first")
        assert first.status_code == 201
        first_id = first.get_json()["id"]
        second = create_withdrawal(factory3, 500, "second")
        assert second.status_code == 201
        second_id = second.get_json()["id"]

        response = admin.get("/api/admin/withdrawals")
        assert response.status_code == 200
        items = response.get_json()
        assert [item["id"] for item in items] == [second_id, first_id]
        assert all(item["status"] == "pending" for item in items)

        by_id = {item["id"]: item for item in items}
        first_item = by_id[first_id]
        assert first_item["manufacturer_id"] == seed_data["users"]["factory1"]
        assert first_item["factory_name"] == "مصنع الاختبار الأول"
        assert first_item["username"] == "test_factory_one"
        assert first_item["amount"] == 1000.0
        assert first_item["note"] == "first"
        assert first_item["reason"] == ""
        assert first_item["created_at"] is not None
        assert first_item["reviewed_at"] is None
        assert first_item["wallet_balance"] == 10000.0
        assert first_item["bank"] == {
            "account_name": "اسم حساب المصنع الأول",
            "bank_name": "بنك الاختبار",
            "account_number": "1234567",
        }
        assert by_id[second_id]["factory_name"] == "مصنع الاختبار الثالث"
        assert by_id[second_id]["bank"]["account_number"] == "3333333"

        pending = admin.get("/api/admin/withdrawals?status=pending").get_json()
        assert [item["id"] for item in pending] == [second_id, first_id]
        uppercase = admin.get("/api/admin/withdrawals?status=PENDING").get_json()
        assert [item["id"] for item in uppercase] == [second_id, first_id]
        assert admin.get("/api/admin/withdrawals?status=approved").get_json() == []
        assert admin.get("/api/admin/withdrawals?status=rejected").get_json() == []
        empty_filter = admin.get("/api/admin/withdrawals?status=").get_json()
        assert [item["id"] for item in empty_filter] == [second_id, first_id]

        invalid = admin.get("/api/admin/withdrawals?status=bogus")
        assert invalid.status_code == 400
        assert invalid.get_json()["code"] == "INVALID_STATUS"


class TestAdminReviewValidation:
    def test_decision_and_reason_validation(self, app, factory1, admin, seed_data):
        set_balance(app, seed_data["users"]["factory1"], 10000)
        created = create_withdrawal(factory1, 1000, "note")
        withdrawal_id = created.get_json()["id"]

        for payload, code in [
            ({}, "INVALID_DECISION"),
            ({"decision": "maybe"}, "INVALID_DECISION"),
            ({"decision": "reject"}, "REASON_REQUIRED"),
            ({"decision": "reject", "reason": "   "}, "REASON_REQUIRED"),
            ({"decision": "approve", "reason": "x" * 501}, "INVALID_REASON"),
            ({"decision": "reject", "reason": "x" * 501}, "INVALID_REASON"),
        ]:
            response = admin.post(
                f"/api/admin/withdrawals/{withdrawal_id}/review", json=payload
            )
            assert response.status_code == 400, payload
            assert response.get_json()["code"] == code, payload

        missing = admin.post(
            "/api/admin/withdrawals/999999/review",
            json={"decision": "approve"},
        )
        assert missing.status_code == 404
        assert missing.get_json()["code"] == "NOT_FOUND"

        assert withdrawal_rows(app)[0]["status"] == "pending"


class TestApproveWithdrawal:
    def test_approve_deducts_wallet_and_records_transaction(
        self, app, factory1, admin, seed_data
    ):
        factory1_id = seed_data["users"]["factory1"]
        set_balance(app, factory1_id, 10000)
        created = create_withdrawal(factory1, 3000, "سحب أرباح")
        withdrawal_id = created.get_json()["id"]

        response = admin.post(
            f"/api/admin/withdrawals/{withdrawal_id}/review",
            json={"decision": "approve", "reason": "تحويل بنكي 777"},
        )
        assert response.status_code == 200, response.get_data(as_text=True)
        body = response.get_json()
        assert body["id"] == withdrawal_id
        assert body["status"] == "approved"
        assert body["reason"] == "تحويل بنكي 777"
        assert body["reviewed_at"] is not None
        assert body["wallet_balance"] == 7000.0
        assert body["amount"] == 3000.0
        assert body["factory_name"] == "مصنع الاختبار الأول"
        assert body["bank"]["account_number"] == "1234567"

        assert wallet_amounts(app, factory1_id) == (7000.0, 0.0)
        rows = withdrawal_rows(app)
        assert len(rows) == 1
        assert rows[0]["status"] == "approved"
        assert rows[0]["reason"] == "تحويل بنكي 777"
        assert rows[0]["reviewed_at"] is not None

        txs = factory_transactions(app, factory1_id)
        assert len(txs) == 1
        tx = txs[0]
        assert round(float(tx["amount"]), 2) == 3000.0
        assert tx["transaction_type"] == "Withdrawal"
        assert tx["payment_method"] == "bank_withdrawal"
        assert tx["status"] == "Completed"
        assert f"#{withdrawal_id}" in tx["description"]
        assert "test_admin" in tx["description"]
        assert "تحويل بنكي 777" in tx["description"]

        wallet = factory1.get("/api/factory/wallet").get_json()
        assert wallet["balance"] == 7000.0
        assert wallet["pending_total"] == 0
        history = factory1.get("/api/factory/withdrawals").get_json()
        assert history[0]["status"] == "approved"
        assert history[0]["reason"] == "تحويل بنكي 777"

        approved = admin.get("/api/admin/withdrawals?status=approved").get_json()
        assert [item["id"] for item in approved] == [withdrawal_id]
        assert approved[0]["wallet_balance"] == 7000.0
        assert approved[0]["reviewed_at"] is not None

        # A reviewed request cannot be reviewed twice.
        again = admin.post(
            f"/api/admin/withdrawals/{withdrawal_id}/review",
            json={"decision": "reject", "reason": "changed mind"},
        )
        assert again.status_code == 409
        assert again.get_json()["code"] == "ALREADY_REVIEWED"
        assert wallet_amounts(app, factory1_id) == (7000.0, 0.0)
        assert len(factory_transactions(app, factory1_id)) == 1

    def test_approve_without_reason(self, app, factory1, admin, seed_data):
        factory1_id = seed_data["users"]["factory1"]
        set_balance(app, factory1_id, 5000)
        created = create_withdrawal(factory1, 2000, "")
        withdrawal_id = created.get_json()["id"]

        response = admin.post(
            f"/api/admin/withdrawals/{withdrawal_id}/review",
            json={"decision": "approve"},
        )
        assert response.status_code == 200
        body = response.get_json()
        assert body["status"] == "approved"
        assert body["reason"] == ""
        assert body["wallet_balance"] == 3000.0

        tx = factory_transactions(app, factory1_id)[0]
        assert tx["transaction_type"] == "Withdrawal"
        assert f"#{withdrawal_id}" in tx["description"]
        assert "test_admin" in tx["description"]
        assert tx["description"].rstrip().endswith("test_admin")

    def test_approve_insufficient_wallet_balance(
        self, app, factory1, admin, seed_data
    ):
        factory1_id = seed_data["users"]["factory1"]
        set_balance(app, factory1_id, 5000)
        created = create_withdrawal(factory1, 3000, "pending")
        withdrawal_id = created.get_json()["id"]
        set_balance(app, factory1_id, 1000)

        response = admin.post(
            f"/api/admin/withdrawals/{withdrawal_id}/review",
            json={"decision": "approve"},
        )
        assert response.status_code == 400
        assert response.get_json()["code"] == "INSUFFICIENT_BALANCE"
        assert wallet_amounts(app, factory1_id) == (1000.0, 0.0)
        assert factory_transactions(app, factory1_id) == []
        row = withdrawal_rows(app)[0]
        assert row["status"] == "pending"
        assert row["reviewed_at"] is None

        # Rejection still works after a failed approval.
        rejected = admin.post(
            f"/api/admin/withdrawals/{withdrawal_id}/review",
            json={"decision": "reject", "reason": "الرصيد غير كاف"},
        )
        assert rejected.status_code == 200
        assert rejected.get_json()["status"] == "rejected"
        assert rejected.get_json()["wallet_balance"] == 1000.0

    def test_approve_wallet_missing(self, app, factory1, admin, seed_data):
        factory1_id = seed_data["users"]["factory1"]
        set_balance(app, factory1_id, 5000)
        created = create_withdrawal(factory1, 1000, "pending")
        withdrawal_id = created.get_json()["id"]
        with app.app_context():
            db.session.execute(
                text("DELETE FROM wallets WHERE user_id = :uid"),
                {"uid": factory1_id},
            )
            db.session.commit()

        response = admin.post(
            f"/api/admin/withdrawals/{withdrawal_id}/review",
            json={"decision": "approve"},
        )
        assert response.status_code == 409
        assert response.get_json()["code"] == "WALLET_MISSING"
        assert withdrawal_rows(app)[0]["status"] == "pending"
        assert factory_transactions(app, factory1_id) == []


class TestRejectWithdrawal:
    def test_reject_releases_reservation_without_deduction(
        self, app, factory1, admin, seed_data
    ):
        factory1_id = seed_data["users"]["factory1"]
        set_balance(app, factory1_id, 10000)
        created = create_withdrawal(factory1, 4000, "سحب للرفض")
        withdrawal_id = created.get_json()["id"]

        invalid = admin.post(
            f"/api/admin/withdrawals/{withdrawal_id}/review",
            json={"decision": "reject", "reason": "   "},
        )
        assert invalid.status_code == 400
        assert invalid.get_json()["code"] == "REASON_REQUIRED"
        assert factory1.get("/api/factory/wallet").get_json()["pending_total"] == 4000

        rejected = admin.post(
            f"/api/admin/withdrawals/{withdrawal_id}/review",
            json={"decision": "reject", "reason": "بيانات الحساب غير مطابقة"},
        )
        assert rejected.status_code == 200, rejected.get_data(as_text=True)
        body = rejected.get_json()
        assert body["status"] == "rejected"
        assert body["reason"] == "بيانات الحساب غير مطابقة"
        assert body["reviewed_at"] is not None
        assert body["wallet_balance"] == 10000.0

        assert wallet_amounts(app, factory1_id) == (10000.0, 0.0)
        row = withdrawal_rows(app)[0]
        assert row["status"] == "rejected"
        assert row["reason"] == "بيانات الحساب غير مطابقة"
        assert row["reviewed_at"] is not None
        assert factory_transactions(app, factory1_id) == []

        wallet = factory1.get("/api/factory/wallet").get_json()
        assert wallet["balance"] == 10000.0
        assert wallet["pending_total"] == 0

        history = factory1.get("/api/factory/withdrawals").get_json()
        assert history == [{
            "id": withdrawal_id,
            "amount": 4000.0,
            "note": "سحب للرفض",
            "status": "rejected",
            "reason": "بيانات الحساب غير مطابقة",
            "created_at": history[0]["created_at"],
            "reviewed_at": history[0]["reviewed_at"],
        }]
        assert history[0]["created_at"] is not None
        assert history[0]["reviewed_at"] is not None

        # The rejected amount is available again for a new request.
        replacement = create_withdrawal(factory1, 10000, "full balance")
        assert replacement.status_code == 201
        assert factory1.get("/api/factory/wallet").get_json()["pending_total"] == 10000

        rejected_filter = admin.get("/api/admin/withdrawals?status=rejected").get_json()
        assert [item["id"] for item in rejected_filter] == [withdrawal_id]
        assert rejected_filter[0]["reason"] == "بيانات الحساب غير مطابقة"

        again = admin.post(
            f"/api/admin/withdrawals/{withdrawal_id}/review",
            json={"decision": "approve"},
        )
        assert again.status_code == 409
        assert again.get_json()["code"] == "ALREADY_REVIEWED"

    def test_admin_all_listing_orders_pending_first(
        self, app, factory1, factory3, admin, seed_data
    ):
        set_balance(app, seed_data["users"]["factory1"], 10000)
        set_balance(app, seed_data["users"]["factory3"], 10000)
        first = create_withdrawal(factory1, 1000, "approved")
        rejected = create_withdrawal(factory1, 1500, "rejected")
        pending = create_withdrawal(factory3, 2000, "pending")
        assert first.status_code == rejected.status_code == pending.status_code == 201

        for created, decision, reason, expected_status in (
            (first, "approve", "", "approved"),
            (rejected, "reject", "سبب الرفض", "rejected"),
        ):
            response = admin.post(
                f"/api/admin/withdrawals/{created.get_json()['id']}/review",
                json={"decision": decision, "reason": reason},
            )
            assert response.status_code == 200
            assert response.get_json()["status"] == expected_status

        items = admin.get("/api/admin/withdrawals").get_json()
        assert items[0]["id"] == pending.get_json()["id"]
        assert items[0]["status"] == "pending"
        assert [item["id"] for item in items[1:]] == [
            rejected.get_json()["id"],
            first.get_json()["id"],
        ]
        assert admin.get("/api/admin/withdrawals?status=approved").get_json()[0][
            "id"
        ] == first.get_json()["id"]
        assert admin.get("/api/admin/withdrawals?status=rejected").get_json()[0][
            "id"
        ] == rejected.get_json()["id"]
        assert admin.get("/api/admin/withdrawals?status=pending").get_json()[0][
            "id"
        ] == pending.get_json()["id"]
