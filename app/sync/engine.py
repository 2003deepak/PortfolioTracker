"""
Pure reconciliation logic for the daily Groww -> Google Sheets sync.

No network calls happen in this module — callers pass in already-fetched
Groww data (holdings, today's executed orders) and already-read sheet
state, and get back the rows to write. This keeps the core business rules
unit-testable without mocking HTTP or the Sheets API.

Trust boundary: `orders` is assumed to already be today's successfully
executed orders (as returned by groww_client.get_order_list()) — no date
or status filtering happens here. Each order's own fields are used as-is:
filled_quantity, average_fill_price, transaction_type, trading_symbol,
trade_date, exchange_time, groww_order_id.
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

import pytz

from app.portfolio.averaging import weighted_average_price

logger = logging.getLogger(__name__)

TWO = Decimal("0.01")
FOUR = Decimal("0.0001")

IST = pytz.timezone("Asia/Kolkata")


def _d(value) -> Decimal:
    return Decimal(str(value)) if value not in (None, "") else Decimal("0")


def _parse_ts(raw) -> datetime | None:
    if not raw:
        return None
    try:
        raw = str(raw).replace("Z", "+00:00")
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = pytz.utc.localize(dt)
        return dt.astimezone(IST)
    except ValueError:
        return None


def _fmt_date(raw) -> str:
    """Normalize an ISO date/timestamp to DD/MM/YYYY; pass through anything else untouched."""
    if not raw:
        return ""
    dt = _parse_ts(raw)
    if dt:
        return dt.strftime("%d/%m/%Y")
    return str(raw)


def _parse_display_date(raw: str) -> date | None:
    if not raw:
        return None
    try:
        return datetime.strptime(raw.strip(), "%d/%m/%Y").date()
    except ValueError:
        return None


def _days_held(buy_date: str, sell_date: str):
    b = _parse_display_date(buy_date)
    s = _parse_display_date(sell_date)
    if b is None or s is None:
        return ""
    return (s - b).days


def today_str() -> str:
    return datetime.now(IST).strftime("%d/%m/%Y")


def _order_sort_key(order: dict):
    ts = order.get("exchange_time") or order.get("trade_date")
    dt = _parse_ts(ts)
    return dt or datetime.min.replace(tzinfo=pytz.utc)


# ---------------------------------------------------------------------------
# STEP 1 — baseline positions from pre-sync current_stock
# ---------------------------------------------------------------------------

def build_initial_positions(pre_sync_current_stock: list[dict]) -> dict[str, dict]:
    """
    Keyed by uppercased Stock Name (== trading symbol). Only open positions
    (Quantity > 0) seed a starting position.
    """
    positions: dict[str, dict] = {}
    for row in pre_sync_current_stock:
        symbol = str(row.get("Stock Name", "")).strip()
        if not symbol:
            continue
        qty = _d(row.get("Quantity"))
        if qty <= 0:
            continue
        positions[symbol.upper()] = {
            "qty": qty,
            "avg_price": _d(row.get("Avg Price")),
            "buy_date": str(row.get("Date", "")).strip(),
            "symbol": symbol,
        }
    return positions


# ---------------------------------------------------------------------------
# STEP 2 — replay today's orders against the running position
# ---------------------------------------------------------------------------

def process_todays_orders(
    orders: list[dict],
    positions: dict[str, dict],
    processed_order_ids: set[str],
) -> tuple[list[list], list[dict], list[dict], dict[str, dict]]:
    """
    Replay not-yet-processed orders (sorted by exchange_time/trade_date
    ascending) against `positions`, a running {SYMBOL: {qty, avg_price,
    buy_date, symbol}} map initialised from pre-sync current_stock.

    Returns:
      sold_rows          - [Stock Name, Buy Date, Sell Date, Quantity, Buy
                            Price, Sell Price, Profit / Loss, Percentage,
                            Days Held] rows, one per SELL order, append-only.
      newly_processed     - [{order_id, trading_symbol, transaction_type,
                            filled_quantity, average_fill_price, trade_date}]
                            for every BUY and SELL order actually applied.
      skipped_sells       - [{order_id, symbol}] for SELL orders with no
                            matching open position — left unprocessed so
                            they are retried next run.
      positions           - the resulting position map after replay.
    """
    positions = dict(positions)
    sold_rows: list[list] = []
    newly_processed: list[dict] = []
    skipped_sells: list[dict] = []

    for order in sorted(orders, key=_order_sort_key):
        order_id = order.get("groww_order_id")
        if not order_id or order_id in processed_order_ids:
            continue

        symbol = str(order.get("trading_symbol") or "").strip()
        if not symbol:
            continue
        key = symbol.upper()

        txn = order.get("transaction_type")
        filled_qty = _d(order.get("filled_quantity"))
        if filled_qty <= 0:
            continue
        fill_price = _d(order.get("average_fill_price"))
        trade_date = _fmt_date(order.get("trade_date"))

        if txn == "BUY":
            pos = positions.get(key)
            if pos and pos["qty"] > 0:
                new_qty = pos["qty"] + filled_qty
                new_avg = weighted_average_price(pos["qty"], pos["avg_price"], filled_qty, fill_price)
                positions[key] = {
                    "qty": new_qty, "avg_price": new_avg,
                    "buy_date": pos["buy_date"], "symbol": symbol,
                }
            else:
                positions[key] = {
                    "qty": filled_qty,
                    "avg_price": fill_price.quantize(TWO, ROUND_HALF_UP),
                    "buy_date": trade_date,
                    "symbol": symbol,
                }
            newly_processed.append({
                "order_id": order_id, "trading_symbol": symbol, "transaction_type": "BUY",
                "filled_quantity": float(filled_qty), "average_fill_price": float(fill_price),
                "trade_date": trade_date,
            })

        elif txn == "SELL":
            pos = positions.get(key)
            if not pos or pos["qty"] <= 0:
                logger.warning(
                    "SELL order %s for %s has no matching open position (no pre-sync "
                    "holding and no earlier BUY today); skipping, will retry next run.",
                    order_id, symbol,
                )
                skipped_sells.append({"order_id": order_id, "symbol": symbol})
                continue

            sell_qty = filled_qty
            if sell_qty > pos["qty"]:
                logger.warning(
                    "SELL order %s for %s sells %s but only %s is held; capping at held quantity.",
                    order_id, symbol, sell_qty, pos["qty"],
                )
                sell_qty = pos["qty"]

            buy_date = pos["buy_date"]
            buy_price = pos["avg_price"]
            sell_price = fill_price
            sell_date = trade_date

            cost = buy_price * sell_qty
            proceeds = sell_price * sell_qty
            profit_loss = (proceeds - cost).quantize(TWO, ROUND_HALF_UP)
            pct = (profit_loss / cost * 100).quantize(TWO, ROUND_HALF_UP) if cost else Decimal("0")
            days_held = _days_held(buy_date, sell_date)

            sold_rows.append([
                symbol,
                buy_date,
                sell_date,
                float(sell_qty.quantize(FOUR, ROUND_HALF_UP)),
                float(buy_price),
                float(sell_price.quantize(TWO, ROUND_HALF_UP)),
                float(profit_loss),
                f"{pct:.2f}%",
                days_held,
            ])

            remaining = pos["qty"] - sell_qty
            if remaining <= 0:
                positions.pop(key, None)
            else:
                positions[key] = {
                    "qty": remaining, "avg_price": buy_price,
                    "buy_date": buy_date, "symbol": symbol,
                }

            newly_processed.append({
                "order_id": order_id, "trading_symbol": symbol, "transaction_type": "SELL",
                "filled_quantity": float(filled_qty), "average_fill_price": float(fill_price),
                "trade_date": trade_date,
            })

    return sold_rows, newly_processed, skipped_sells, positions


# ---------------------------------------------------------------------------
# STEP 3 — current_stock mirrors get_holding() (source of truth for qty/avg)
# ---------------------------------------------------------------------------

def build_current_stock_rows(
    holdings: list[dict],
    pre_sync_by_symbol: dict[str, dict],
    positions_after_step2: dict[str, dict],
) -> dict[str, dict]:
    """
    Returns {trading_symbol: {symbol, date, quantity, avg_price,
    invested_amount}} for every symbol currently held (qty > 0). Current
    Price / Current Amount / Profit / Loss / Percentage Return are sheet
    formulas constructed by the Sheets layer, not computed here.
    """
    rows: dict[str, dict] = {}
    for h in holdings:
        symbol = str(h.get("trading_symbol") or "").strip()
        qty = _d(h.get("quantity"))
        if not symbol or qty <= 0:
            continue
        key = symbol.upper()

        avg_price = _d(h.get("average_price"))
        invested = (qty * avg_price).quantize(TWO, ROUND_HALF_UP)

        existing = pre_sync_by_symbol.get(key)
        existing_date = str(existing.get("Date", "")).strip() if existing else ""
        if existing_date:
            row_date = existing_date
        else:
            pos = positions_after_step2.get(key)
            row_date = (pos.get("buy_date") if pos else "") or today_str()

        rows[symbol] = {
            "symbol": symbol,
            "date": row_date,
            "quantity": float(qty),
            "avg_price": float(avg_price.quantize(TWO, ROUND_HALF_UP)),
            "invested_amount": float(invested),
        }

    return rows
