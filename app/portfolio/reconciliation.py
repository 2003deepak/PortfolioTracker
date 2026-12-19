"""
Reconcile calculated holdings against Groww API holdings.

Detects quantity mismatches that may indicate:
  - Missing historical trade imports
  - Corporate actions not yet recorded
  - API data issues
"""

from __future__ import annotations

import logging
from datetime import date
from decimal import Decimal
from pathlib import Path

from app.storage import repository

logger = logging.getLogger(__name__)


def reconcile(
    db_path: Path,
    calculated_portfolio: list[dict],
    groww_holdings: list[dict],
) -> list[dict]:
    """
    Compare calculated positions with Groww-reported holdings.

    Returns a list of reconciliation records (one per symbol where data exists).
    Mismatches are logged as warnings.
    """
    today = date.today().isoformat()

    # Build lookup maps
    calc_map = {r["trading_symbol"]: r["quantity"] for r in calculated_portfolio}
    groww_map = {h["trading_symbol"]: h["quantity"] for h in groww_holdings}

    all_symbols = set(calc_map) | set(groww_map)
    records: list[dict] = []

    for symbol in sorted(all_symbols):
        calc_qty = Decimal(str(calc_map.get(symbol, 0)))
        groww_qty = Decimal(str(groww_map.get(symbol, 0)))
        diff = calc_qty - groww_qty

        tolerance = Decimal("0.001")
        if abs(diff) <= tolerance:
            status = "matched"
        else:
            status = "mismatch"
            logger.warning(
                "Reconciliation MISMATCH: %s | calculated=%.4f | groww=%.4f | diff=%.4f",
                symbol, calc_qty, groww_qty, diff,
            )

        record = {
            "reconcile_date": today,
            "trading_symbol": symbol,
            "calculated_quantity": float(calc_qty),
            "groww_quantity": float(groww_qty),
            "difference": float(diff),
            "status": status,
            "notes": (
                "Possible missing historical trade import or unapplied corporate action."
                if status == "mismatch" else None
            ),
        }
        records.append(record)
        repository.insert_reconciliation_record(db_path, record)

    matched = sum(1 for r in records if r["status"] == "matched")
    mismatched = len(records) - matched
    logger.info(
        "Reconciliation complete: %d matched, %d mismatched", matched, mismatched
    )
    return records
