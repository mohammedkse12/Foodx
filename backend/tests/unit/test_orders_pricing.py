"""Unit tests for order pricing and proportional payment allocation."""
from decimal import Decimal

import pytest

from app.routes.orders import _allocate_proportionally, _cents


class TestCents:
    @pytest.mark.parametrize("amount,expected", [
        (Decimal("0.00"), 0),
        (Decimal("0.01"), 1),
        (Decimal("10.50"), 1050),
        (Decimal("9999999999.99"), 999999999999),
    ])
    def test_cents(self, amount, expected):
        assert _cents(amount) == expected


class TestAllocateProportionally:
    def test_zero_paid(self):
        assert _allocate_proportionally(
            [Decimal("100.00"), Decimal("200.00")], Decimal("0.00")
        ) == [Decimal("0.00"), Decimal("0.00")]

    def test_negative_paid(self):
        assert _allocate_proportionally(
            [Decimal("100.00")], Decimal("-5.00")
        ) == [Decimal("0.00")]

    def test_paid_exceeds_total_returns_group_totals(self):
        groups = [Decimal("100.00"), Decimal("200.00")]
        assert _allocate_proportionally(groups, Decimal("500.00")) == groups
        assert _allocate_proportionally(groups, Decimal("300.00")) == groups

    def test_all_zero_groups(self):
        assert _allocate_proportionally(
            [Decimal("0.00"), Decimal("0.00")], Decimal("10.00")
        ) == [Decimal("0.00"), Decimal("0.00")]

    def test_equal_split(self):
        assert _allocate_proportionally(
            [Decimal("100.00"), Decimal("100.00")], Decimal("100.00")
        ) == [Decimal("50.00"), Decimal("50.00")]

    def test_proportional_split(self):
        assert _allocate_proportionally(
            [Decimal("100.00"), Decimal("200.00")], Decimal("150.00")
        ) == [Decimal("50.00"), Decimal("100.00")]

    def test_rounding_remainder_assigned_by_index(self):
        result = _allocate_proportionally(
            [Decimal("0.01"), Decimal("0.01"), Decimal("0.01")], Decimal("0.02")
        )
        assert result == [Decimal("0.01"), Decimal("0.01"), Decimal("0.00")]
        assert sum(result) == Decimal("0.02")

    def test_single_group_partial(self):
        assert _allocate_proportionally(
            [Decimal("300.00")], Decimal("150.00")
        ) == [Decimal("150.00")]

    @pytest.mark.parametrize("groups,paid", [
        ([Decimal("10.00"), Decimal("20.00"), Decimal("30.00")], Decimal("30.00")),
        ([Decimal("33.33"), Decimal("66.67")], Decimal("50.00")),
        ([Decimal("0.01"), Decimal("0.02"), Decimal("0.03")], Decimal("0.03")),
        ([Decimal("1.11"), Decimal("2.22"), Decimal("3.33")], Decimal("3.33")),
        ([Decimal("100.00"), Decimal("0.00"), Decimal("50.00")], Decimal("75.00")),
        ([Decimal("12.34"), Decimal("56.78")], Decimal("0.01")),
    ])
    def test_invariants(self, groups, paid):
        result = _allocate_proportionally(groups, paid)
        assert len(result) == len(groups)
        assert sum(result) == paid
        for share, total in zip(result, groups):
            assert Decimal("0.00") <= share <= total
            assert share == share.quantize(Decimal("0.01"))
