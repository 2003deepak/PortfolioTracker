"""
CSV export — generates current_stocks.csv and sold_stocks.csv.

Both files are written atomically (temp file → rename) to avoid
corrupt output if the process is interrupted mid-write.
"""

from __future__ import annotations

import csv
import logging
import os
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

# ── Column definitions ────────────────────────────────────────────────────────

CURRENT_STOCKS_COLUMNS = [
    "Stock Name",
    "Date",
    "Quantity",
    "Avg Price",
    "Current Price",
    "Invested Amount",
    "Current Amount",
    "Profit / Loss",
    "Percentage Return",
]

SOLD_STOCKS_COLUMNS = [
    "Stock Name",
    "Buy Date",
    "Sell Date",
    "Quantity",
    "Buy Price",
    "Sell Price",
    "Profit / Loss",
    "Percentage",
]


# ── Helpers ───────────────────────────────────────────────────────────────────

def _fmt_date(raw: str) -> str:
    """Convert YYYY-MM-DD → DD/MM/YYYY for display."""
    if not raw or len(raw) < 10:
        return raw or ""
    try:
        y, m, d = raw[:10].split("-")
        return f"{d}/{m}/{y}"
    except ValueError:
        return raw


def _fmt_num(value: float, decimals: int = 2) -> str:
    return f"{value:.{decimals}f}"


def _fmt_pct(value: float) -> str:
    return f"{value:.2f}%"


def _atomic_write(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    """Write CSV to a temp file then rename for atomic replacement."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=".tmp_", suffix=".csv")
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


# ── Public API ────────────────────────────────────────────────────────────────

def export_current_stocks(portfolio: list[dict], out_path: Path) -> None:
    """
    Write current_stocks.csv from the computed portfolio.
    One row per open position.
    """
    rows = []
    for p in sorted(portfolio, key=lambda r: r.get("stock_name", "")):
        rows.append({
            "Stock Name":        p.get("stock_name", p.get("trading_symbol", "")),
            "Date":              _fmt_date(p.get("date", "")),
            "Quantity":          _fmt_num(p.get("quantity", 0), 4).rstrip("0").rstrip("."),
            "Avg Price":         _fmt_num(p.get("avg_price", 0)),
            "Current Price":     _fmt_num(p.get("current_price", 0)),
            "Invested Amount":   _fmt_num(p.get("invested_amount", 0)),
            "Current Amount":    _fmt_num(p.get("current_amount", 0)),
            "Profit / Loss":     _fmt_num(p.get("profit_loss", 0)),
            "Percentage Return": _fmt_pct(p.get("percentage_return", 0)),
        })

    _atomic_write(out_path, rows, CURRENT_STOCKS_COLUMNS)
    logger.info("Exported current_stocks.csv → %s (%d row(s))", out_path, len(rows))


def export_sold_stocks(realised_sales: list[dict], out_path: Path) -> None:
    """
    Write sold_stocks.csv from all realised sale records.
    One row per distinct sell execution (consolidated, as required).
    Historical records are always preserved — file is fully regenerated
    from the transaction DB on each run.
    """
    rows = []
    for s in sorted(realised_sales, key=lambda r: (r.get("sell_date", ""), r.get("stock_name", ""))):
        rows.append({
            "Stock Name":    s.get("stock_name", s.get("trading_symbol", "")),
            "Buy Date":      _fmt_date(s.get("buy_date", "")),
            "Sell Date":     _fmt_date(s.get("sell_date", "")),
            "Quantity":      _fmt_num(s.get("quantity", 0), 4).rstrip("0").rstrip("."),
            "Buy Price":     _fmt_num(s.get("buy_price", 0)),
            "Sell Price":    _fmt_num(s.get("sell_price", 0)),
            "Profit / Loss": _fmt_num(s.get("net_profit_loss", 0)),
            "Percentage":    _fmt_pct(s.get("percentage", 0)),
        })

    _atomic_write(out_path, rows, SOLD_STOCKS_COLUMNS)
    logger.info("Exported sold_stocks.csv → %s (%d row(s))", out_path, len(rows))
