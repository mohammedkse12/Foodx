"""Integration tests for Admin review of merchant wallet top-up requests."""
from io import BytesIO

from sqlalchemy import text

from app.extensions import db
from tests.helpers import PDF_BYTES


def topup_form(reference="TOPUP-001", amount="15000"):
    return {
        "amount": amount,
        "reference": reference,
        "receipt": (BytesIO(PDF_BYTES), "receipt.pdf", "application/pdf"),
    }


def create_topup(client, reference="TOPUP-001", amount="15000"):
    response = client.post(
        "/api/wallet/topups",
        data=topup_form(reference, amount),
        content_type="multipart/form-data",
    )
    assert response.status_code == 201, response.get_data(as_text=True)
    return response.get_json()


def wallet_balances(app, user_id):
    with app.app_context():
        row = db.session.execute(
            text(
                "SELECT balance, frozen_balance FROM wallets WHERE user_id = :uid"
            ),
            {"uid": user_id},
        ).mappings().one()
        return round(float(row["balance"]), 2), round(float(row["frozen_balance"]), 2)


def topup_rows(app):
    with app.app_context():
        return db.session.execute(
            text(
                "SELECT id, user_id, amount, reference, status, reason, "
                "       reviewed_at FROM topup_requests ORDER BY id"
            )
        ).mappings().all()


def merchant_transactions(app, user_id):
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


class TestAdminTopupGuards:
    def test_admin_topup_endpoints_require_admin(
        self, client, merchant, factory1, seed_data
    ):
        topup = create_topup(merchant, "GUARD-TOPUP")
        calls = [
            ("get", "/api/admin/topups", {}),
            (
                "post",
                f"/api/admin/topups/{topup['id']}/review",
                {"json": {"decision": "approve"}},
            ),
        ]
        for actor, expected in ((client, 401), (merchant, 403), (factory1, 403)):
            for method, path, kwargs in calls:
                response = getattr(actor, method)(path, **kwargs)
                assert response.status_code == expected, (method, path)
                if expected == 403:
                    assert response.get_json()["code"] == "FORBIDDEN"


class TestAdminTopupListing:
    def test_listing_filters_and_serialization(
        self, app, merchant, merchant2, admin, seed_data
    ):
        first = create_topup(merchant, "LIST-1", "15000")
        second = create_topup(merchant2, "LIST-2", "25000")

        response = admin.get("/api/admin/topups")
        assert response.status_code == 200
        items = response.get_json()
        assert [item["id"] for item in items] == [second["id"], first["id"]]
        assert all(item["status"] == "pending" for item in items)

        by_id = {item["id"]: item for item in items}
        first_item = by_id[first["id"]]
        assert first_item == {
            "id": first["id"],
            "user_id": seed_data["users"]["merchant"],
            "username": "test_merchant",
            "amount": 15000.0,
            "reference": "LIST-1",
            "receipt_name": "receipt.pdf",
            "receipt_url": f"/api/receipts/{first['id']}",
            "status": "pending",
            "reason": "",
            "wallet_balance": 200000.0,
            "created_at": first_item["created_at"],
            "reviewed_at": None,
        }
        assert first_item["created_at"] is not None
        assert by_id[second["id"]]["username"] == "test_merchant2"
        assert by_id[second["id"]]["amount"] == 25000.0
        assert by_id[second["id"]]["wallet_balance"] == 0.0

        pending = admin.get("/api/admin/topups?status=pending").get_json()
        assert [item["id"] for item in pending] == [second["id"], first["id"]]
        uppercase = admin.get("/api/admin/topups?status=PENDING").get_json()
        assert [item["id"] for item in uppercase] == [second["id"], first["id"]]
        assert admin.get("/api/admin/topups?status=approved").get_json() == []
        assert admin.get("/api/admin/topups?status=rejected").get_json() == []
        empty_filter = admin.get("/api/admin/topups?status=").get_json()
        assert [item["id"] for item in empty_filter] == [second["id"], first["id"]]

        invalid = admin.get("/api/admin/topups?status=bogus")
        assert invalid.status_code == 400
        assert invalid.get_json()["code"] == "INVALID_STATUS"

    def test_listing_orders_pending_before_reviewed(
        self, app, merchant, merchant2, admin
    ):
        first = create_topup(merchant, "ORDER-A", "100")
        rejected = create_topup(merchant, "ORDER-B", "200")
        pending = create_topup(merchant2, "ORDER-C", "300")

        reviewed = admin.post(
            f"/api/admin/topups/{first['id']}/review",
            json={"decision": "approve"},
        )
        assert reviewed.status_code == 200
        rejected_response = admin.post(
            f"/api/admin/topups/{rejected['id']}/review",
            json={"decision": "reject", "reason": "إيصال غير واضح"},
        )
        assert rejected_response.status_code == 200

        items = admin.get("/api/admin/topups").get_json()
        assert items[0]["id"] == pending["id"]
        assert items[0]["status"] == "pending"
        assert [item["id"] for item in items[1:]] == [
            rejected["id"],
            first["id"],
        ]
        approved_filter = admin.get("/api/admin/topups?status=approved").get_json()
        assert [item["id"] for item in approved_filter] == [first["id"]]
        rejected_filter = admin.get("/api/admin/topups?status=rejected").get_json()
        assert [item["id"] for item in rejected_filter] == [rejected["id"]]
        assert rejected_filter[0]["reason"] == "إيصال غير واضح"


class TestAdminTopupReviewValidation:
    def test_decision_and_reason_validation(self, app, merchant, admin, seed_data):
        topup = create_topup(merchant, "VALID-1", "500")
        merchant_id = seed_data["users"]["merchant"]

        for payload, code in [
            ({}, "INVALID_DECISION"),
            ({"decision": "maybe"}, "INVALID_DECISION"),
            ({"decision": "reject"}, "REASON_REQUIRED"),
            ({"decision": "reject", "reason": "   "}, "REASON_REQUIRED"),
            ({"decision": "approve", "reason": "x" * 501}, "INVALID_REASON"),
            ({"decision": "reject", "reason": "x" * 501}, "INVALID_REASON"),
        ]:
            response = admin.post(
                f"/api/admin/topups/{topup['id']}/review", json=payload
            )
            assert response.status_code == 400, payload
            assert response.get_json()["code"] == code, payload

        missing = admin.post(
            "/api/admin/topups/999999/review",
            json={"decision": "approve"},
        )
        assert missing.status_code == 404
        assert missing.get_json()["code"] == "NOT_FOUND"

        assert topup_rows(app)[0]["status"] == "pending"
        assert topup_rows(app)[0]["reviewed_at"] is None
        assert wallet_balances(app, merchant_id) == (200000.0, 0.0)
        assert merchant_transactions(app, merchant_id) == []


class TestApproveTopup:
    def test_approve_credits_available_balance_and_records_deposit(
        self, app, merchant, admin, seed_data
    ):
        merchant_id = seed_data["users"]["merchant"]
        topup = create_topup(merchant, "APPROVE-1", "15000")

        response = admin.post(
            f"/api/admin/topups/{topup['id']}/review",
            json={"decision": "approve", "reason": "  تم التحقق من التحويل  "},
        )
        assert response.status_code == 200, response.get_data(as_text=True)
        body = response.get_json()
        assert body["id"] == topup["id"]
        assert body["status"] == "approved"
        assert body["reason"] == "تم التحقق من التحويل"
        assert body["reviewed_at"] is not None
        assert body["wallet_balance"] == 215000.0
        assert body["amount"] == 15000.0
        assert body["username"] == "test_merchant"
        assert body["receipt_url"] == f"/api/receipts/{topup['id']}"

        assert wallet_balances(app, merchant_id) == (215000.0, 0.0)
        row = topup_rows(app)[0]
        assert row["status"] == "approved"
        assert row["reason"] == "تم التحقق من التحويل"
        assert row["reviewed_at"] is not None

        transactions = merchant_transactions(app, merchant_id)
        assert len(transactions) == 1
        tx = transactions[0]
        assert round(float(tx["amount"]), 2) == 15000.0
        assert tx["transaction_type"] == "Deposit"
        assert tx["payment_method"] == "topup"
        assert tx["status"] == "Completed"
        assert f"#{topup['id']}" in tx["description"]
        assert "test_admin" in tx["description"]
        assert "تم التحقق من التحويل" in tx["description"]

        wallet = merchant.get("/api/wallet").get_json()
        assert wallet == {"balance": 215000.0, "held": 0.0, "has_debt": False}
        history = merchant.get("/api/wallet/topups").get_json()
        assert history[0]["status"] == "approved"
        assert history[0]["reason"] == "تم التحقق من التحويل"
        latest_tx = merchant.get("/api/wallet/transactions").get_json()[0]
        assert latest_tx["type"] == "topup"
        assert latest_tx["amount"] == 15000.0

        approved = admin.get("/api/admin/topups?status=approved").get_json()
        assert [item["id"] for item in approved] == [topup["id"]]
        assert approved[0]["wallet_balance"] == 215000.0

        # A reviewed request cannot be reviewed twice or credited twice.
        again = admin.post(
            f"/api/admin/topups/{topup['id']}/review",
            json={"decision": "reject", "reason": "changed mind"},
        )
        assert again.status_code == 409
        assert again.get_json()["code"] == "ALREADY_REVIEWED"
        assert wallet_balances(app, merchant_id) == (215000.0, 0.0)
        assert len(merchant_transactions(app, merchant_id)) == 1

    def test_approve_without_reason(self, app, merchant, admin, seed_data):
        merchant_id = seed_data["users"]["merchant"]
        topup = create_topup(merchant, "APPROVE-2", "5000")

        response = admin.post(
            f"/api/admin/topups/{topup['id']}/review",
            json={"decision": "approve"},
        )
        assert response.status_code == 200
        body = response.get_json()
        assert body["status"] == "approved"
        assert body["reason"] == ""
        assert body["wallet_balance"] == 205000.0

        tx = merchant_transactions(app, merchant_id)[0]
        assert tx["transaction_type"] == "Deposit"
        assert tx["description"].rstrip().endswith("test_admin")

    def test_approve_wallet_missing(self, app, merchant2, admin, seed_data):
        merchant2_id = seed_data["users"]["merchant2"]
        topup = create_topup(merchant2, "APPROVE-MISSING", "5000")
        with app.app_context():
            db.session.execute(
                text("DELETE FROM wallets WHERE user_id = :uid"),
                {"uid": merchant2_id},
            )
            db.session.commit()

        response = admin.post(
            f"/api/admin/topups/{topup['id']}/review",
            json={"decision": "approve"},
        )
        assert response.status_code == 409
        assert response.get_json()["code"] == "WALLET_MISSING"
        assert topup_rows(app)[0]["status"] == "pending"
        assert topup_rows(app)[0]["reviewed_at"] is None
        assert len(merchant_transactions(app, merchant2_id)) == 0

        # Rejection does not require wallet access and still works.
        rejected = admin.post(
            f"/api/admin/topups/{topup['id']}/review",
            json={"decision": "reject", "reason": "المحفظة غير موجودة"},
        )
        assert rejected.status_code == 200
        assert rejected.get_json()["status"] == "rejected"


class TestRejectTopup:
    def test_reject_requires_reason_and_does_not_credit(
        self, app, merchant, admin, seed_data
    ):
        merchant_id = seed_data["users"]["merchant"]
        topup = create_topup(merchant, "REJECT-1", "8000")

        invalid = admin.post(
            f"/api/admin/topups/{topup['id']}/review",
            json={"decision": "reject", "reason": "   "},
        )
        assert invalid.status_code == 400
        assert invalid.get_json()["code"] == "REASON_REQUIRED"
        assert topup_rows(app)[0]["status"] == "pending"
        assert wallet_balances(app, merchant_id) == (200000.0, 0.0)

        rejected = admin.post(
            f"/api/admin/topups/{topup['id']}/review",
            json={"decision": "reject", "reason": "المبلغ غير مطابق للتحويل"},
        )
        assert rejected.status_code == 200, rejected.get_data(as_text=True)
        body = rejected.get_json()
        assert body["status"] == "rejected"
        assert body["reason"] == "المبلغ غير مطابق للتحويل"
        assert body["reviewed_at"] is not None
        assert body["wallet_balance"] == 200000.0

        assert wallet_balances(app, merchant_id) == (200000.0, 0.0)
        assert merchant_transactions(app, merchant_id) == []
        row = topup_rows(app)[0]
        assert row["status"] == "rejected"
        assert row["reason"] == "المبلغ غير مطابق للتحويل"
        assert row["reviewed_at"] is not None

        history = merchant.get("/api/wallet/topups").get_json()
        assert history == [{
            "id": topup["id"],
            "amount": 8000.0,
            "reference": "REJECT-1",
            "receipt_name": "receipt.pdf",
            "receipt_url": f"/api/receipts/{topup['id']}",
            "status": "rejected",
            "reason": "المبلغ غير مطابق للتحويل",
            "created_at": history[0]["created_at"],
            "reviewed_at": history[0]["reviewed_at"],
        }]
        assert history[0]["created_at"] is not None
        assert history[0]["reviewed_at"] is not None

        again = admin.post(
            f"/api/admin/topups/{topup['id']}/review",
            json={"decision": "approve"},
        )
        assert again.status_code == 409
        assert again.get_json()["code"] == "ALREADY_REVIEWED"
        assert wallet_balances(app, merchant_id) == (200000.0, 0.0)
