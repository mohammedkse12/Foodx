"""Wallet business logic: top-up review, withdrawals and transaction ledger."""
from decimal import Decimal

from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from ..extensions import db
from ..repositories.wallet_repository import WalletRepository
from .errors import ServiceError

REVIEW_STATUSES = ("pending", "approved", "rejected")


class WalletService:
    """Coordinate wallet balances and money-request workflows in one transaction."""

    def __init__(self, repository=None):
        self.wallet_repository = repository or WalletRepository()

    # Top-ups -----------------------------------------------------------------
    def create_topup(self, user_id, amount, reference, upload):
        repo = self.wallet_repository
        try:
            if repo.reference_exists(reference):
                raise ServiceError(
                    "رقم العملية هذا مستخدم في طلب سابق.",
                    409,
                    "DUPLICATE_REFERENCE",
                )
            topup_id = repo.create_topup(user_id, amount, reference, upload)
            row = repo.get_topup(topup_id)
            db.session.commit()
            return row
        except ServiceError:
            db.session.rollback()
            raise
        except IntegrityError:
            db.session.rollback()
            raise ServiceError(
                "رقم العملية هذا مستخدم في طلب سابق.",
                409,
                "DUPLICATE_REFERENCE",
            ) from None
        except SQLAlchemyError:
            db.session.rollback()
            raise ServiceError(
                "تعذر حفظ طلب الشحن. حاول مرة أخرى.", 500, "TOPUP_FAILED"
            ) from None

    def list_topups_for_merchant(self, user_id):
        return self.wallet_repository.list_topups_for_user(user_id)

    def list_admin_topups(self, status=None):
        normalized = (status or "").strip().lower()
        if normalized and normalized not in REVIEW_STATUSES:
            raise ServiceError("حالة الطلب غير صالحة.", 400, "INVALID_STATUS")
        return self.wallet_repository.list_admin_topups(normalized or None)

    def review_topup(self, admin, topup_id, decision, reason):
        """Approve (credit available balance) or reject a merchant top-up."""
        normalized_decision = (decision or "").strip().lower()
        if normalized_decision not in ("approve", "reject"):
            raise ServiceError(
                "القرار يجب أن يكون approve أو reject.", 400, "INVALID_DECISION"
            )
        normalized_reason = (reason or "").strip()
        if len(normalized_reason) > 500:
            raise ServiceError("السبب طويل جداً.", 400, "INVALID_REASON")
        if normalized_decision == "reject" and not normalized_reason:
            raise ServiceError(
                "أدخل سبب رفض طلب الشحن.", 400, "REASON_REQUIRED"
            )

        repo = self.wallet_repository
        try:
            topup = repo.get_topup_for_review(topup_id, lock=True)
            if not topup:
                raise ServiceError("طلب الشحن غير موجود.", 404, "NOT_FOUND")
            if topup["status"] != "pending":
                raise ServiceError(
                    "تمت مراجعة هذا الطلب بالفعل.", 409, "ALREADY_REVIEWED"
                )

            if normalized_decision == "reject":
                repo.mark_topup_reviewed(
                    topup_id, "rejected", normalized_reason
                )
            else:
                wallet = repo.find_wallet(topup["user_id"], lock=True)
                if not wallet:
                    raise ServiceError(
                        "محفظة التاجر غير موجودة.", 409, "WALLET_MISSING"
                    )
                amount = Decimal(str(topup["amount"]))
                repo.add_available(wallet["id"], amount)
                description = (
                    f"شحن محفظة معتمد #{topup_id} · "
                    f"اعتماد {admin['username'] or 'الإدارة'}"
                )
                if normalized_reason:
                    description += f" · {normalized_reason}"
                repo.insert_transaction(
                    wallet["id"],
                    amount,
                    "Deposit",
                    payment_method="topup",
                    description=description,
                )
                repo.mark_topup_reviewed(
                    topup_id, "approved", normalized_reason or None
                )

            row = repo.get_admin_topup(topup_id)
            db.session.commit()
            return row
        except ServiceError:
            db.session.rollback()
            raise
        except SQLAlchemyError:
            db.session.rollback()
            raise ServiceError(
                "تعذر مراجعة طلب الشحن. حاول مرة أخرى.", 500, "REVIEW_FAILED"
            ) from None

    # Withdrawals -------------------------------------------------------------
    def list_withdrawals_for_manufacturer(self, manufacturer_id):
        return self.wallet_repository.list_withdrawals_for_manufacturer(
            manufacturer_id
        )

    def list_admin_withdrawals(self, status=None):
        normalized = (status or "").strip().lower()
        if normalized and normalized not in REVIEW_STATUSES:
            raise ServiceError("حالة الطلب غير صالحة.", 400, "INVALID_STATUS")
        return self.wallet_repository.list_admin_withdrawals(normalized or None)

    def create_withdrawal(self, manufacturer_id, amount, note):
        """Reserve part of the manufacturer's available (non-frozen) balance."""
        repo = self.wallet_repository
        try:
            profile = repo.get_manufacturer_bank_profile(manufacturer_id)
            if (
                not profile
                or not (profile["bank_account_name"] or "").strip()
                or not (profile["account_number"] or "").strip()
            ):
                raise ServiceError(
                    "بيانات الحساب البنكي غير مكتملة في الملف الشخصي.",
                    400,
                    "BANK_INCOMPLETE",
                )

            wallet = repo.ensure_wallet(manufacturer_id, lock=True)
            pending = repo.pending_withdrawal_total(manufacturer_id)
            available = Decimal(str(wallet["balance"])) - Decimal(str(pending))
            if Decimal(amount) > available:
                raise ServiceError(
                    "المبلغ أكبر من الرصيد المتاح بعد احتساب الطلبات المعلقة.",
                    400,
                    "INSUFFICIENT_BALANCE",
                )

            withdrawal_id = repo.create_withdrawal(
                manufacturer_id, amount, note
            )
            row = repo.get_withdrawal(withdrawal_id)
            db.session.commit()
            return row
        except ServiceError:
            db.session.rollback()
            raise
        except SQLAlchemyError:
            db.session.rollback()
            raise ServiceError(
                "تعذر حفظ طلب السحب. حاول مرة أخرى.",
                500,
                "WITHDRAWAL_FAILED",
            ) from None

    def review_withdrawal(self, admin, withdrawal_id, decision, reason):
        """Admin approves a bank payout or rejects it, releasing the reservation."""
        normalized_decision = (decision or "").strip().lower()
        if normalized_decision not in ("approve", "reject"):
            raise ServiceError(
                "القرار يجب أن يكون approve أو reject.", 400, "INVALID_DECISION"
            )
        normalized_reason = (reason or "").strip()
        if len(normalized_reason) > 500:
            raise ServiceError("السبب طويل جداً.", 400, "INVALID_REASON")
        if normalized_decision == "reject" and not normalized_reason:
            raise ServiceError(
                "أدخل سبب رفض طلب السحب.", 400, "REASON_REQUIRED"
            )

        repo = self.wallet_repository
        try:
            request_row = repo.get_withdrawal_for_review(
                withdrawal_id, lock=True
            )
            if not request_row:
                raise ServiceError("طلب السحب غير موجود.", 404, "NOT_FOUND")
            if request_row["status"] != "pending":
                raise ServiceError(
                    "تمت مراجعة هذا الطلب بالفعل.", 409, "ALREADY_REVIEWED"
                )

            if normalized_decision == "reject":
                repo.mark_withdrawal_reviewed(
                    withdrawal_id, "rejected", normalized_reason
                )
            else:
                wallet = repo.find_wallet(
                    request_row["manufacturer_id"], lock=True
                )
                if not wallet:
                    raise ServiceError(
                        "محفظة المصنع غير موجودة.", 409, "WALLET_MISSING"
                    )
                amount = Decimal(str(request_row["amount"]))
                if Decimal(str(wallet["balance"])) < amount:
                    raise ServiceError(
                        "رصيد محفظة المصنع لا يكفي لتنفيذ السحب.",
                        400,
                        "INSUFFICIENT_BALANCE",
                    )

                repo.subtract_available(wallet["id"], amount)
                description = (
                    f"سحب أرباح معتمد #{withdrawal_id} · "
                    f"اعتماد {admin['username'] or 'الإدارة'}"
                )
                if normalized_reason:
                    description += f" · {normalized_reason}"
                repo.insert_transaction(
                    wallet["id"],
                    amount,
                    "Withdrawal",
                    payment_method="bank_withdrawal",
                    description=description,
                )
                repo.mark_withdrawal_reviewed(
                    withdrawal_id, "approved", normalized_reason or None
                )

            row = repo.get_admin_withdrawal(withdrawal_id)
            db.session.commit()
            return row
        except ServiceError:
            db.session.rollback()
            raise
        except SQLAlchemyError:
            db.session.rollback()
            raise ServiceError(
                "تعذر مراجعة طلب السحب. حاول مرة أخرى.",
                500,
                "REVIEW_FAILED",
            ) from None


wallet_service = WalletService()
