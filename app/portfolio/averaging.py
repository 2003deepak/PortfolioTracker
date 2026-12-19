"""
Weighted-average price helper.

The calculations.py module already does full replay; this module exposes
the pure averaging formula as a standalone utility used in tests and
anywhere a one-shot calculation is needed without DB access.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

TWO = Decimal("0.01")
FOUR = Decimal("0.0001")


def weighted_average_price(
    old_qty: float | Decimal,
    old_avg: float | Decimal,
    new_qty: float | Decimal,
    new_price: float | Decimal,
) -> Decimal:
    """
    Return the new weighted-average purchase price after averaging.

    Formula:
        new_avg = (old_qty * old_avg + new_qty * new_price) / (old_qty + new_qty)
    """
    old_qty = Decimal(str(old_qty))
    old_avg = Decimal(str(old_avg))
    new_qty = Decimal(str(new_qty))
    new_price = Decimal(str(new_price))

    total_qty = old_qty + new_qty
    if total_qty == 0:
        return Decimal("0")

    total_cost = old_qty * old_avg + new_qty * new_price
    return (total_cost / total_qty).quantize(TWO, ROUND_HALF_UP)


def new_avg_after_partial_sell(
    current_qty: float | Decimal,
    current_avg: float | Decimal,
    sell_qty: float | Decimal,
) -> tuple[Decimal, Decimal]:
    """
    Return (remaining_quantity, remaining_avg_price) after a partial sell.
    The weighted-average cost of the remaining lot is unchanged.
    """
    current_qty = Decimal(str(current_qty))
    current_avg = Decimal(str(current_avg))
    sell_qty = Decimal(str(sell_qty))

    remaining = current_qty - sell_qty
    if remaining < 0:
        raise ValueError(
            f"Cannot sell {sell_qty} from a position of only {current_qty}"
        )
    return remaining.quantize(FOUR, ROUND_HALF_UP), current_avg
