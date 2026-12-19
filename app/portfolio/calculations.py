"""
Core portfolio calculations.

All monetary arithmetic uses Python's Decimal type to avoid floating-point
errors that would silently corrupt rupee amounts.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from app.storage import repository

logger = logging.getLogger(__name__)

TWO_PLACES = Decimal("0.01")
FOUR_PLACES = Decimal("0.0001")


@dataclass
class _FifoLot:
    date: str
    qty: Decimal
    price: Decimal


def _d(value) -> Decimal:
    return Decimal(str(value))


# ---------------------------------------------------------------------------
# Current portfolio (one consolidated row per symbol)
# ---------------------------------------------------------------------------

def compute_current_portfolio(
    db_path: Path,
    current_prices: dict[str, float] | None = None,
) -> list[dict]:
    """
    Build the current portfolio by replaying all BUY and SELL trades stored
    in SQLite and calculating weighted-average positions.

    Returns a list of dicts — one per symbol with an open position:
      trading_symbol, isin, stock_name, earliest_buy_date,
      quantity, avg_price, current_price,
      invested_amount, current_amount, profit_loss, percentage_return
    """
    symbols = repository.get_distinct_symbols(db_path)
    portfolio: list[dict] = []

    for symbol in symbols:
        trades = repository.get_trades_for_symbol(db_path, symbol)
        if not trades:
            continue

        # Replay trades using true FIFO lot tracking so the remaining cost
        # basis reflects the actual unmatched lots (not a weighted-average
        # reduction, which would give a different number).
        from collections import deque

        lot_queue: deque[_FifoLot] = deque()
        stock_name = ""
        isin = ""

        for t in trades:
            qty = _d(t["quantity"])
            price = _d(t["execution_price"])
            txn_type = t["transaction_type"]

            if not stock_name:
                stock_name = t["stock_name"] or symbol
            if not isin:
                isin = t["isin"] or ""

            if txn_type == "BUY":
                lot_queue.append(_FifoLot(date=t["execution_date"], qty=qty, price=price))
            elif txn_type == "SELL":
                remaining_sell = qty
                while remaining_sell > 0 and lot_queue:
                    lot = lot_queue[0]
                    take = min(lot.qty, remaining_sell)
                    lot.qty -= take
                    remaining_sell -= take
                    if lot.qty <= 0:
                        lot_queue.popleft()

        # Aggregate remaining lots
        total_qty = Decimal("0")
        total_cost = Decimal("0")
        earliest_buy_date: str | None = None

        for lot in lot_queue:
            if lot.qty > 0:
                total_qty += lot.qty
                total_cost += lot.qty * lot.price
                if earliest_buy_date is None:
                    earliest_buy_date = lot.date

        total_qty = total_qty.quantize(FOUR_PLACES, ROUND_HALF_UP)
        if total_qty <= 0:
            continue  # fully sold

        avg_price = (total_cost / total_qty).quantize(TWO_PLACES, ROUND_HALF_UP)
        invested_amount = (total_qty * avg_price).quantize(TWO_PLACES, ROUND_HALF_UP)

        # Market price
        ltp: Decimal | None = None
        if current_prices and symbol in current_prices:
            ltp = _d(current_prices[symbol]).quantize(TWO_PLACES, ROUND_HALF_UP)
        elif current_prices and isin in current_prices:
            ltp = _d(current_prices[isin]).quantize(TWO_PLACES, ROUND_HALF_UP)

        if ltp is None or ltp == 0:
            ltp = avg_price  # fallback: no loss, no gain shown

        current_amount = (total_qty * ltp).quantize(TWO_PLACES, ROUND_HALF_UP)
        profit_loss = (current_amount - invested_amount).quantize(TWO_PLACES, ROUND_HALF_UP)
        pct = (
            (profit_loss / invested_amount * 100).quantize(TWO_PLACES, ROUND_HALF_UP)
            if invested_amount != 0 else Decimal("0")
        )

        portfolio.append({
            "trading_symbol": symbol,
            "isin": isin,
            "stock_name": stock_name,
            "date": earliest_buy_date or "",
            "quantity": float(total_qty),
            "avg_price": float(avg_price),
            "current_price": float(ltp),
            "invested_amount": float(invested_amount),
            "current_amount": float(current_amount),
            "profit_loss": float(profit_loss),
            "percentage_return": float(pct),
        })

    portfolio.sort(key=lambda r: r["stock_name"])
    logger.info("Current portfolio: %d open position(s)", len(portfolio))
    return portfolio


# ---------------------------------------------------------------------------
# Dashboard summary
# ---------------------------------------------------------------------------

def compute_dashboard_summary(
    portfolio: list[dict],
    realised_sales: list[dict],
) -> dict:
    """Aggregate dashboard KPIs from current portfolio and all historical sales."""
    total_invested = Decimal("0")
    total_current = Decimal("0")
    total_realised_pl = Decimal("0")

    for row in portfolio:
        total_invested += _d(row["invested_amount"])
        total_current += _d(row["current_amount"])

    for sale in realised_sales:
        total_realised_pl += _d(sale.get("net_profit_loss", 0))

    total_unrealised_pl = total_current - total_invested
    overall_pl = total_unrealised_pl + total_realised_pl

    pct_overall = (
        (overall_pl / (total_invested) * 100).quantize(TWO_PLACES, ROUND_HALF_UP)
        if total_invested != 0 else Decimal("0")
    )

    best = max(portfolio, key=lambda r: r["percentage_return"], default=None)
    worst = min(portfolio, key=lambda r: r["percentage_return"], default=None)

    return {
        "total_invested": float(total_invested.quantize(TWO_PLACES, ROUND_HALF_UP)),
        "current_value": float(total_current.quantize(TWO_PLACES, ROUND_HALF_UP)),
        "total_unrealised_pl": float(total_unrealised_pl.quantize(TWO_PLACES, ROUND_HALF_UP)),
        "total_realised_pl": float(total_realised_pl.quantize(TWO_PLACES, ROUND_HALF_UP)),
        "overall_pl": float(overall_pl.quantize(TWO_PLACES, ROUND_HALF_UP)),
        "overall_pct": float(pct_overall),
        "stocks_held": len(portfolio),
        "stocks_sold": len({s.get("trading_symbol") for s in realised_sales}),
        "best_stock": best["stock_name"] if best else "—",
        "best_pct": best["percentage_return"] if best else 0.0,
        "worst_stock": worst["stock_name"] if worst else "—",
        "worst_pct": worst["percentage_return"] if worst else 0.0,
    }
