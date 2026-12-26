"""Order business logic: pricing, escrow into factory frozen balance, delivery."""
from decimal import Decimal, ROUND_CEILING

from sqlalchemy.exc import SQLAlchemyError

from ..extensions import db
from ..repositories.order_repository import OrderRepository
from ..repositories.wallet_repository import WalletRepository
from .errors import ServiceError

CENT = Decimal("0.01")
MAX_ORDER_MONEY = Decimal("9999999999.99")


def cents(amount):
    return int((amount * 100).to_integral_value())


def allocate_proportionally(group_totals, paid):
    """Split ``paid`` across groups proportionally, exact to the cent."""
    total = sum(group_totals, Decimal("0.00"))
    if paid <= 0:
        return [Decimal("0.00") for _ in group_totals]
    total_cents = cents(total)
    paid_cents = cents(paid)
    if paid_cents >= total_cents:
        return list(group_totals)

    bases = []
    remainders = []
    for index, group_total in enumerate(group_totals):
        group_cents = cents(group_total)
        exact = paid_cents * group_cents
        bases.append(exact // total_cents)
        remainders.append((exact % total_cents, index, group_cents))

    leftover = paid_cents - sum(bases)
    for _remainder, index, group_cents in sorted(
        remainders, key=lambda item: (-item[0], item[1])
    ):
        if leftover <= 0:
            break
        if bases[index] + 1 <= group_cents:
            bases[index] += 1
            leftover -= 1

    if leftover > 0:
        for _remainder, index, group_cents in sorted(
            remainders, key=lambda item: item[1]
        ):
            if leftover <= 0:
                break
            take = min(group_cents - bases[index], leftover)
            bases[index] += take
            leftover -= take

    return [Decimal(amount) / Decimal(100) for amount in bases]


class OrderService:
    """Apply order payments as escrow and release them on delivery acceptance."""

    def __init__(self, order_repository=None, wallet_repository=None):
        self.orders = order_repository or OrderRepository()
        self.wallets = wallet_repository or WalletRepository()

    def _pricing_groups(self, quantities):
        rows = self.orders.fetch_products(quantities.keys())
        if len(rows) != len(quantities) or any(
            not row["is_available"] or row["status"] != "active" for row in rows
        ):
            raise ServiceError(
                "بعض المنتجات لم تعد متوفرة. راجع السلة.",
                400,
                "PRODUCT_UNAVAILABLE",
            )

        groups = {}
        for row in rows:
            price = Decimal(str(row["price"])).quantize(CENT)
            quantity = quantities[row["id"]]
            group = groups.setdefault(
                row["manufacturer_id"],
                {
                    "factory_name": row["factory_name"],
                    "total": Decimal("0.00"),
                    "lines": [],
                },
            )
            group["total"] += price * quantity
            group["lines"].append(
                {
                    "product_id": row["id"],
                    "quantity": quantity,
                    "price": price,
                }
            )

        group_keys = sorted(groups)
        group_totals = [groups[key]["total"] for key in group_keys]
        total = sum(group_totals, Decimal("0.00"))
        if total > MAX_ORDER_MONEY:
            raise ServiceError(
                "إجمالي الطلب كبير جداً.", 400, "ORDER_TOO_LARGE"
            )
        return group_keys, groups, group_totals, total

    def create_order(self, merchant, payment, quantities):
        """Create one order per factory and hold paid money in factory frozen funds."""
        if payment not in ("full", "deferred"):
            raise ServiceError("طريقة الدفع غير صحيحة.", 400, "INVALID_PAYMENT")

        try:
            group_keys, groups, group_totals, total = self._pricing_groups(
                quantities
            )
            wallet = self.wallets.ensure_wallet(merchant["id"], lock=True)

            if payment == "deferred":
                if self.orders.merchant_has_open_debt(merchant["id"]):
                    raise ServiceError(
                        "لا يمكن الطلب بالآجل لوجود ديون سابقة. سدّد ديونك أولاً.",
                        400,
                        "HAS_DEBT",
                    )
                paid = (total / Decimal("2")).quantize(
                    CENT, rounding=ROUND_CEILING
                )
            else:
                paid = total

            if Decimal(str(wallet["balance"])) < paid:
                raise ServiceError(
                    "رصيد المحفظة لا يكفي.", 400, "INSUFFICIENT_BALANCE"
                )

            remaining = total - paid
            shares = allocate_proportionally(group_totals, paid)
            created_orders = []

            for group_key, share in zip(group_keys, shares):
                group = groups[group_key]
                order_total = group["total"]
                debt_amount = order_total - share
                payment_status = "Paid" if debt_amount <= 0 else "Pending"

                order_id = self.orders.insert_order(
                    merchant["id"],
                    group_key,
                    order_total,
                    payment_status,
                    share,
                )
                for line in group["lines"]:
                    self.orders.insert_order_item(
                        order_id,
                        line["product_id"],
                        line["quantity"],
                        line["price"],
                    )

                if debt_amount > 0:
                    self.orders.insert_debt(
                        order_id,
                        merchant["id"],
                        group_key,
                        debt_amount,
                    )

                if share > 0:
                    factory_wallet = self.wallets.ensure_wallet(
                        group_key, lock=True
                    )
                    # Paid order money is held as escrow until delivery is accepted.
                    self.wallets.add_frozen(factory_wallet["id"], share)
                    self.wallets.insert_transaction(
                        factory_wallet["id"],
                        share,
                        "Deposit",
                        payment_method="order_earning",
                        order_id=order_id,
                        description=(
                            f"إيراد طلب مجمّد #{order_id} · "
                            f"{merchant['username'] or 'تاجر'}"
                        ),
                    )
                    self.wallets.insert_transaction(
                        wallet["id"],
                        share,
                        "Payment",
                        payment_method="order",
                        order_id=order_id,
                        description=(
                            f"دفع طلب #{order_id} · {group['factory_name']}"
                        ),
                    )

                created_orders.append(
                    {
                        "id": order_id,
                        "factory_name": group["factory_name"],
                        "total": order_total,
                    }
                )

            self.wallets.subtract_available(wallet["id"], paid)
            db.session.commit()
            return {
                "orders": created_orders,
                "paid": paid,
                "remaining": remaining,
            }
        except ServiceError:
            db.session.rollback()
            raise
        except SQLAlchemyError:
            db.session.rollback()
            raise ServiceError(
                "تعذر إنشاء الطلب. حاول مرة أخرى.", 500, "ORDER_FAILED"
            ) from None

    def pay_debt(self, merchant, debt_id):
        """Pay a deferred balance; credit frozen pre-delivery or available after."""
        try:
            wallet = self.wallets.ensure_wallet(merchant["id"], lock=True)
            debt = self.orders.get_debt_for_update(debt_id, merchant["id"])
            if not debt or debt["paid_at"] is not None:
                raise ServiceError("هذا الدين غير موجود.", 404, "NOT_FOUND")

            amount = Decimal(str(debt["amount"]))
            if Decimal(str(wallet["balance"])) < amount:
                raise ServiceError(
                    "رصيدك لا يكفي لسداد هذا الدين. اشحن المحفظة أولاً.",
                    400,
                    "INSUFFICIENT_BALANCE",
                )

            order = self.orders.get_order_for_update(debt["order_id"])
            if not order:
                raise ServiceError("الطلب غير موجود.", 404, "NOT_FOUND")
            factory_name = (
                self.orders.factory_name(debt["manufacturer_id"]) or "مصنع"
            )

            self.wallets.subtract_available(wallet["id"], amount)
            self.orders.mark_debt_paid(debt_id)
            self.orders.mark_order_fully_paid(debt["order_id"])

            factory_wallet = self.wallets.ensure_wallet(
                debt["manufacturer_id"], lock=True
            )
            delivered = (
                order["delivered_at"] is not None
                or order["status"] == "completed"
            )
            if delivered:
                self.wallets.add_available(factory_wallet["id"], amount)
            else:
                self.wallets.add_frozen(factory_wallet["id"], amount)
                self.orders.increment_order_held(debt["order_id"], amount)

            self.wallets.insert_transaction(
                factory_wallet["id"],
                amount,
                "Deposit",
                payment_method="order_earning",
                order_id=debt["order_id"],
                description=(
                    f"سداد دين طلب #{debt['order_id']} · "
                    f"{merchant['username'] or 'تاجر'}"
                ),
            )
            self.wallets.insert_transaction(
                wallet["id"],
                amount,
                "Payment",
                payment_method="debt_payment",
                order_id=debt["order_id"],
                description=f"سداد دين طلب #{debt['order_id']} · {factory_name}",
            )
            db.session.commit()
            return {"ok": True}
        except ServiceError:
            db.session.rollback()
            raise
        except SQLAlchemyError:
            db.session.rollback()
            raise ServiceError(
                "تعذر سداد الدين. حاول مرة أخرى.",
                500,
                "DEBT_PAYMENT_FAILED",
            ) from None

    def accept_delivery(self, merchant, order_id):
        """Merchant confirms delivery; release that order's escrow to the factory."""
        try:
            order = self.orders.get_order_for_update(order_id)
            if not order or order["merchant_id"] != merchant["id"]:
                raise ServiceError("الطلب غير موجود.", 404, "NOT_FOUND")
            if order["status"] == "cancelled":
                raise ServiceError(
                    "لا يمكن استلام طلب ملغى.", 409, "ORDER_CANCELLED"
                )
            if order["status"] == "completed" or order["delivered_at"] is not None:
                raise ServiceError(
                    "تم استلام هذا الطلب بالفعل.", 409, "ALREADY_DELIVERED"
                )

            held_amount = Decimal(str(order["held_amount"] or "0"))
            if held_amount > 0:
                factory_wallet = self.wallets.find_wallet(
                    order["manufacturer_id"], lock=True
                )
                if not factory_wallet:
                    raise ServiceError(
                        "محفظة المصنع غير موجودة.", 409, "WALLET_MISSING"
                    )
                if Decimal(str(factory_wallet["frozen_balance"])) < held_amount:
                    raise ServiceError(
                        "الرصيد المجمّد للمصنع لا يكفي لتحرير مستحقات الطلب.",
                        409,
                        "INSUFFICIENT_FROZEN_BALANCE",
                    )
                if not self.wallets.release_frozen(
                    factory_wallet["id"], held_amount
                ):
                    raise ServiceError(
                        "الرصيد المجمّد للمصنع لا يكفي لتحرير مستحقات الطلب.",
                        409,
                        "INSUFFICIENT_FROZEN_BALANCE",
                    )

            self.orders.mark_order_delivered(order_id)
            row = self.orders.get_order_detail(order_id)
            db.session.commit()
            return row
        except ServiceError:
            db.session.rollback()
            raise
        except SQLAlchemyError:
            db.session.rollback()
            raise ServiceError(
                "تعذر تأكيد استلام الطلب. حاول مرة أخرى.",
                500,
                "DELIVERY_FAILED",
            ) from None

    def list_orders_for_merchant(self, merchant_id):
        return self.orders.list_orders_for_merchant(merchant_id)

    def list_orders_for_manufacturer(self, manufacturer_id):
        return self.orders.list_orders_for_manufacturer(manufacturer_id)


order_service = OrderService()
