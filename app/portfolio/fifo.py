"""
FIFO sale matching engine.

For each SELL trade of a symbol, this module matches it against BUY lots
in chronological order and produces one consolidated SaleRecord per
distinct sell execution.

Internal calculations use Decimal for precision.
Final output is serialised back to float for JSON/CSV/DB compatibility.
"""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import NamedTuple

from app.storage import repository

logger = logging.getLogger(__name__)

TWO = Decimal("0.01")
FOUR = Decimal("0.0001")


def _d(v) -> Decimal:
    return Decimal(str(v))


@dataclass
class _Lot:
    """An open BUY lot — mutable as SELL trades drain it."""
    trade_id: str
    execution_date: str
    execution_time: str
    quantity: Decimal          # remaining quantity
    price: Decimal
    charges: Decimal = Decimal("0")


@dataclass
class SaleRecord:
    """One consolidated sale — one row in sold_stocks.csv / Google Sheets."""
    sale_id: str
    stock_name: str
    trading_symbol: str
    isin: str
    buy_date: str              # earliest matched lot date
    sell_date: str
    quantity: float
    buy_price: float           # weighted avg of matched lots
    sell_price: float          # weighted avg sell price
    gross_profit_loss: float
    charges: float
    net_profit_loss: float
    percentage: float


def compute_realised_sales(db_path: Path) -> list[SaleRecord]:
    """
    Run FIFO matching for every symbol that has SELL trades.
    Returns all SaleRecords across all symbols.
    """
    all_records: list[SaleRecord] = []
    symbols = repository.get_distinct_symbols(db_path)

    for symbol in symbols:
        trades = repository.get_trades_for_symbol(db_path, symbol)
        buys = [t for t in trades if t["transaction_type"] == "BUY"]
        sells = [t for t in trades if t["transaction_type"] == "SELL"]
        if not sells:
            continue

        records = _fifo_match(symbol, buys, sells)
        all_records.extend(records)

    logger.info("FIFO matching produced %d realised sale record(s)", len(all_records))
    return all_records


def _fifo_match(
    symbol: str,
    buys: list,
    sells: list,
) -> list[SaleRecord]:
    """
    Match sells against buys in FIFO order for one symbol.
    buys / sells are sqlite3.Row objects (chronologically ordered).
    """
    # Build a deque of open lots
    lot_queue: deque[_Lot] = deque()
    for b in buys:
        lot_queue.append(
            _Lot(
                trade_id=b["trade_id"],
                execution_date=b["execution_date"],
                execution_time=b["execution_time"],
                quantity=_d(b["quantity"]),
                price=_d(b["execution_price"]),
                charges=_d(b["transaction_charges"]),
            )
        )

    # Grab common metadata from first record
    first = buys[0] if buys else sells[0]
    stock_name = first["stock_name"] or symbol
    isin = first["isin"] or ""

    records: list[SaleRecord] = []
    sell_seq = 0

    for sell in sells:
        sell_qty_remaining = _d(sell["quantity"])
        sell_price = _d(sell["execution_price"])
        sell_date = sell["execution_date"]
        sell_charges = _d(sell["transaction_charges"])

        matched_lots: list[tuple[str, Decimal, Decimal]] = []  # (date, qty, price)
        buy_charges_matched = Decimal("0")

        while sell_qty_remaining > 0 and lot_queue:
            lot = lot_queue[0]
            take = min(lot.quantity, sell_qty_remaining)

            # Charge attribution: pro-rata fraction of this lot's buy charges
            lot_charge_share = (take / lot.quantity) * lot.charges

            matched_lots.append((lot.execution_date, take, lot.price))
            buy_charges_matched += lot_charge_share

            lot.quantity -= take
            sell_qty_remaining -= take

            if lot.quantity <= 0:
                lot_queue.popleft()

        if not matched_lots:
            # Sell without a matching buy (e.g. historical data gap)
            logger.warning(
                "SELL of %s qty=%s on %s has no matching BUY lots (data gap)",
                symbol, sell["quantity"], sell_date,
            )
            continue

        # Consolidate matched lots
        total_matched_qty = sum(q for _, q, _ in matched_lots)
        total_buy_cost = sum(q * p for _, q, p in matched_lots)
        weighted_buy_price = (total_buy_cost / total_matched_qty).quantize(TWO, ROUND_HALF_UP)
        earliest_buy_date = min(d for d, _, _ in matched_lots)

        actual_sell_qty = _d(sell["quantity"]) - sell_qty_remaining  # what was actually matched
        gross_sell_proceeds = actual_sell_qty * sell_price
        gross_buy_cost = actual_sell_qty * weighted_buy_price
        gross_pl = gross_sell_proceeds - gross_buy_cost
        total_charges = buy_charges_matched + sell_charges
        net_pl = gross_pl - total_charges

        pct = (net_pl / gross_buy_cost * 100).quantize(TWO, ROUND_HALF_UP) if gross_buy_cost else Decimal("0")

        sell_seq += 1
        sale_id = f"{symbol}_{sell_date}_{sell_seq:04d}"

        records.append(
            SaleRecord(
                sale_id=sale_id,
                stock_name=stock_name,
                trading_symbol=symbol,
                isin=isin,
                buy_date=earliest_buy_date,
                sell_date=sell_date,
                quantity=float(actual_sell_qty.quantize(FOUR, ROUND_HALF_UP)),
                buy_price=float(weighted_buy_price),
                sell_price=float(sell_price.quantize(TWO, ROUND_HALF_UP)),
                gross_profit_loss=float(gross_pl.quantize(TWO, ROUND_HALF_UP)),
                charges=float(total_charges.quantize(TWO, ROUND_HALF_UP)),
                net_profit_loss=float(net_pl.quantize(TWO, ROUND_HALF_UP)),
                percentage=float(pct),
            )
        )

    return records


def persist_realised_sales(db_path: Path, sales: list[SaleRecord]) -> None:
    """
    Replace all calculated sale records per symbol in the DB.
    Uses DELETE + INSERT per symbol to stay idempotent.
    """
    from app.storage import repository

    # Group by symbol
    by_symbol: dict[str, list[dict]] = {}
    for s in sales:
        by_symbol.setdefault(s.trading_symbol, []).append(vars(s))

    for symbol, sale_dicts in by_symbol.items():
        repository.replace_realised_sales_for_symbol(db_path, symbol, sale_dicts)

    logger.info("Persisted %d realised sale record(s) across %d symbol(s)",
                len(sales), len(by_symbol))
