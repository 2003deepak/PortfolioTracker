"""
Google Sheets synchronisation.

Manages:
  - Service-account authentication
  - Spreadsheet / worksheet creation
  - UPSERT behaviour for Current Stocks (one row per symbol)
  - Append-only for Transaction Ledger
  - Full regeneration for Sold Stocks (from DB, no duplicates)
  - Dashboard KPI refresh

Uses the trading_symbol (not display name) as the unique row key for
Current Stocks to handle name changes without creating duplicates.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

try:
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    _GOOGLE_AVAILABLE = True
except ImportError:
    _GOOGLE_AVAILABLE = False
    logger.warning(
        "google-api-python-client not installed. "
        "Google Sheets sync will be skipped."
    )

from app import config

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

# Column headers (must match spec exactly)
_CURRENT_STOCKS_HEADERS = [
    "Stock Name", "Date", "Quantity", "Avg Price", "Current Price",
    "Invested Amount", "Current Amount", "Profit / Loss", "Percentage Return",
    "Trading Symbol",  # hidden helper column — used as UPSERT key
]

_SOLD_STOCKS_HEADERS = [
    "Stock Name", "Buy Date", "Sell Date", "Quantity",
    "Buy Price", "Sell Price", "Profit / Loss", "Percentage",
]

_LEDGER_HEADERS = [
    "Trade ID", "Order ID", "Stock Name", "Trading Symbol", "ISIN",
    "Exchange", "Transaction Type", "Execution Date", "Execution Time",
    "Quantity", "Execution Price", "Transaction Charges", "Total Transaction Value",
]

_DASHBOARD_HEADERS = ["Metric", "Value"]


class SheetsClient:
    """Wraps the Google Sheets v4 API with retry and formatting helpers."""

    def __init__(self, service_account_path: Path, spreadsheet_id: str) -> None:
        if not _GOOGLE_AVAILABLE:
            raise RuntimeError(
                "Google API libraries are not installed. "
                "Run: pip install google-api-python-client google-auth"
            )
        creds = service_account.Credentials.from_service_account_file(
            str(service_account_path), scopes=SCOPES
        )
        self._service = build("sheets", "v4", credentials=creds, cache_discovery=False)
        self._sheets = self._service.spreadsheets()
        self._sid = spreadsheet_id
        self._sheet_ids: dict[str, int] = {}  # title → gid
        logger.info("Google Sheets client ready (spreadsheet=%s)", spreadsheet_id)

    # ── Low-level helpers ─────────────────────────────────────────────────────

    def _execute(self, request, retries: int = 3) -> Any:
        for attempt in range(1, retries + 1):
            try:
                return request.execute()
            except HttpError as exc:
                if exc.resp.status in {429, 500, 503} and attempt < retries:
                    wait = 2 ** attempt
                    logger.warning(
                        "Sheets API error %s; retrying in %ds …", exc.resp.status, wait
                    )
                    time.sleep(wait)
                else:
                    raise

    def _get_all_sheets(self) -> None:
        meta = self._execute(self._sheets.get(spreadsheetId=self._sid))
        for sheet in meta.get("sheets", []):
            props = sheet["properties"]
            self._sheet_ids[props["title"]] = props["sheetId"]

    def _ensure_sheet(self, title: str, headers: list[str]) -> int:
        """Create worksheet if missing; returns its gid."""
        if not self._sheet_ids:
            self._get_all_sheets()

        if title not in self._sheet_ids:
            body = {
                "requests": [
                    {
                        "addSheet": {
                            "properties": {
                                "title": title,
                                "gridProperties": {"frozenRowCount": 1},
                            }
                        }
                    }
                ]
            }
            resp = self._execute(
                self._sheets.batchUpdate(spreadsheetId=self._sid, body=body)
            )
            gid = resp["replies"][0]["addSheet"]["properties"]["sheetId"]
            self._sheet_ids[title] = gid
            # Write header row
            self._write_range(title, "A1", [headers])
            logger.info("Created sheet '%s'", title)
        return self._sheet_ids[title]

    def _write_range(self, sheet: str, start_cell: str, values: list[list]) -> None:
        rng = f"'{sheet}'!{start_cell}"
        self._execute(
            self._sheets.values().update(
                spreadsheetId=self._sid,
                range=rng,
                valueInputOption="USER_ENTERED",
                body={"values": values},
            )
        )

    def _clear_sheet_data(self, sheet: str, skip_header_row: bool = True) -> None:
        """Clear all data rows (optionally keeping header)."""
        start_row = 2 if skip_header_row else 1
        rng = f"'{sheet}'!A{start_row}:ZZ"
        self._execute(
            self._sheets.values().clear(spreadsheetId=self._sid, range=rng, body={})
        )

    def _read_column(self, sheet: str, col: str) -> list[str]:
        """Read a single column (excluding header). Returns list of cell values."""
        rng = f"'{sheet}'!{col}2:{col}"
        resp = self._execute(
            self._sheets.values().get(spreadsheetId=self._sid, range=rng)
        )
        return [row[0] if row else "" for row in resp.get("values", [])]

    def _apply_conditional_formatting(self, sheet: str, gid: int) -> None:
        """Green for positive P&L, red for negative — applied to Profit/Loss column."""
        # Profit/Loss is column H (index 7) in both Current Stocks and Sold Stocks
        requests = [
            {
                "addConditionalFormatRule": {
                    "rule": {
                        "ranges": [
                            {
                                "sheetId": gid,
                                "startRowIndex": 1,
                                "startColumnIndex": 7,
                                "endColumnIndex": 8,
                            }
                        ],
                        "booleanRule": {
                            "condition": {
                                "type": "NUMBER_GREATER",
                                "values": [{"userEnteredValue": "0"}],
                            },
                            "format": {
                                "backgroundColor": {"red": 0.714, "green": 0.843, "blue": 0.659}
                            },
                        },
                    },
                    "index": 0,
                }
            },
            {
                "addConditionalFormatRule": {
                    "rule": {
                        "ranges": [
                            {
                                "sheetId": gid,
                                "startRowIndex": 1,
                                "startColumnIndex": 7,
                                "endColumnIndex": 8,
                            }
                        ],
                        "booleanRule": {
                            "condition": {
                                "type": "NUMBER_LESS",
                                "values": [{"userEnteredValue": "0"}],
                            },
                            "format": {
                                "backgroundColor": {"red": 0.918, "green": 0.600, "blue": 0.600}
                            },
                        },
                    },
                    "index": 1,
                }
            },
        ]
        try:
            self._execute(
                self._sheets.batchUpdate(
                    spreadsheetId=self._sid, body={"requests": requests}
                )
            )
        except HttpError as exc:
            # Formatting failures are non-fatal
            logger.warning("Conditional formatting failed: %s", exc)

    # ── Public sync methods ───────────────────────────────────────────────────

    def sync_current_stocks(self, portfolio: list[dict]) -> None:
        """UPSERT current holdings: update existing rows, add new rows, remove zero-qty rows."""
        sheet = config.SHEET_CURRENT_STOCKS
        gid = self._ensure_sheet(sheet, _CURRENT_STOCKS_HEADERS)

        # Read existing symbol keys (column J = index 9, "Trading Symbol")
        existing_keys = self._read_column(sheet, "J")
        symbol_to_row: dict[str, int] = {}
        for i, key in enumerate(existing_keys):
            if key.strip():
                symbol_to_row[key.strip().upper()] = i + 2  # +2: 1-indexed + header

        rows_to_write: list[tuple[int | None, list]] = []  # (row_num or None for append, row_data)

        for p in portfolio:
            symbol = p.get("trading_symbol", "").upper()
            row_data = [
                p.get("stock_name", symbol),
                _fmt_date(p.get("date", "")),
                p.get("quantity", 0),
                round(p.get("avg_price", 0), 2),
                round(p.get("current_price", 0), 2),
                round(p.get("invested_amount", 0), 2),
                round(p.get("current_amount", 0), 2),
                round(p.get("profit_loss", 0), 2),
                f"{p.get('percentage_return', 0):.2f}%",
                symbol,  # hidden key column
            ]
            if symbol in symbol_to_row:
                rows_to_write.append((symbol_to_row[symbol], row_data))
                del symbol_to_row[symbol]  # mark as processed
            else:
                rows_to_write.append((None, row_data))  # append

        # Write updates
        for row_num, row_data in rows_to_write:
            if row_num is not None:
                self._write_range(sheet, f"A{row_num}", [row_data])
            else:
                self._execute(
                    self._sheets.values().append(
                        spreadsheetId=self._sid,
                        range=f"'{sheet}'!A1",
                        valueInputOption="USER_ENTERED",
                        insertDataOption="INSERT_ROWS",
                        body={"values": [row_data]},
                    )
                )

        # Clear rows for symbols that are no longer held (fully sold)
        for symbol, row_num in symbol_to_row.items():
            rng = f"'{sheet}'!A{row_num}:J{row_num}"
            self._execute(
                self._sheets.values().clear(spreadsheetId=self._sid, range=rng, body={})
            )
            logger.info("Removed fully sold stock from sheet: %s (row %d)", symbol, row_num)

        self._apply_conditional_formatting(sheet, gid)
        logger.info("Current Stocks sheet synced: %d position(s)", len(portfolio))

    def sync_sold_stocks(self, realised_sales: list[dict]) -> None:
        """Fully regenerate the Sold Stocks sheet from DB records (idempotent)."""
        sheet = config.SHEET_SOLD_STOCKS
        gid = self._ensure_sheet(sheet, _SOLD_STOCKS_HEADERS)
        self._clear_sheet_data(sheet)

        rows = []
        for s in sorted(realised_sales,
                         key=lambda r: (r.get("sell_date", ""), r.get("stock_name", ""))):
            rows.append([
                s.get("stock_name", s.get("trading_symbol", "")),
                _fmt_date(s.get("buy_date", "")),
                _fmt_date(s.get("sell_date", "")),
                s.get("quantity", 0),
                round(s.get("buy_price", 0), 2),
                round(s.get("sell_price", 0), 2),
                round(s.get("net_profit_loss", 0), 2),
                f"{s.get('percentage', 0):.2f}%",
            ])

        if rows:
            self._write_range(sheet, "A2", rows)

        self._apply_conditional_formatting(sheet, gid)
        logger.info("Sold Stocks sheet synced: %d row(s)", len(rows))

    def sync_transaction_ledger(self, trades: list[dict]) -> None:
        """
        Append new trades to the Transaction Ledger.
        Existing rows are NEVER overwritten (ledger is append-only).
        Dedup by reading existing Trade IDs in column A.
        """
        sheet = config.SHEET_TRANSACTION_LEDGER
        self._ensure_sheet(sheet, _LEDGER_HEADERS)

        existing_ids: set[str] = set(self._read_column(sheet, "A"))
        new_rows = []
        for t in trades:
            tid = str(t.get("trade_id", ""))
            if tid and tid not in existing_ids:
                new_rows.append([
                    tid,
                    t.get("order_id", ""),
                    t.get("stock_name", ""),
                    t.get("trading_symbol", ""),
                    t.get("isin", ""),
                    t.get("exchange", ""),
                    t.get("transaction_type", ""),
                    _fmt_date(t.get("execution_date", "")),
                    t.get("execution_time", ""),
                    t.get("quantity", 0),
                    round(t.get("execution_price", 0), 2),
                    round(t.get("transaction_charges", 0), 2),
                    round(t.get("total_value", 0), 2),
                ])
                existing_ids.add(tid)

        if new_rows:
            self._execute(
                self._sheets.values().append(
                    spreadsheetId=self._sid,
                    range=f"'{sheet}'!A1",
                    valueInputOption="USER_ENTERED",
                    insertDataOption="INSERT_ROWS",
                    body={"values": new_rows},
                )
            )
        logger.info(
            "Transaction Ledger synced: %d new trade(s) appended", len(new_rows)
        )

    def sync_dashboard(self, summary: dict, portfolio: list[dict],
                        realised_sales: list[dict]) -> None:
        """Refresh the Dashboard sheet with KPIs and stock-wise P&L."""
        sheet = config.SHEET_DASHBOARD
        self._ensure_sheet(sheet, _DASHBOARD_HEADERS)
        self._clear_sheet_data(sheet, skip_header_row=False)

        rows: list[list] = [["Metric", "Value"]]

        # ── KPI section ───────────────────────────────────────────────────────
        rows += [
            ["", ""],
            ["=== PORTFOLIO SUMMARY ===", ""],
            ["Total Invested Amount (₹)", round(summary.get("total_invested", 0), 2)],
            ["Current Portfolio Value (₹)", round(summary.get("current_value", 0), 2)],
            ["Total Unrealised P/L (₹)", round(summary.get("total_unrealised_pl", 0), 2)],
            ["Total Realised P/L (₹)", round(summary.get("total_realised_pl", 0), 2)],
            ["Overall P/L (₹)", round(summary.get("overall_pl", 0), 2)],
            ["Overall Return (%)", f"{summary.get('overall_pct', 0):.2f}%"],
            ["Stocks Currently Held", summary.get("stocks_held", 0)],
            ["Stocks Sold (historical)", summary.get("stocks_sold", 0)],
            ["Best Performing Stock", f"{summary.get('best_stock', '—')} ({summary.get('best_pct', 0):.2f}%)"],
            ["Worst Performing Stock", f"{summary.get('worst_stock', '—')} ({summary.get('worst_pct', 0):.2f}%)"],
        ]

        # ── Current holdings table ─────────────────────────────────────────────
        rows += [
            ["", ""],
            ["=== CURRENT HOLDINGS ===", ""],
            ["Stock", "Qty", "Avg Price", "Current Price", "Invested", "Current Value", "P/L", "Return %"],
        ]
        for p in sorted(portfolio, key=lambda r: -r.get("profit_loss", 0)):
            rows.append([
                p.get("stock_name", p.get("trading_symbol", "")),
                p.get("quantity", 0),
                round(p.get("avg_price", 0), 2),
                round(p.get("current_price", 0), 2),
                round(p.get("invested_amount", 0), 2),
                round(p.get("current_amount", 0), 2),
                round(p.get("profit_loss", 0), 2),
                f"{p.get('percentage_return', 0):.2f}%",
            ])

        # ── Monthly realised P/L ───────────────────────────────────────────────
        monthly: dict[str, float] = {}
        for s in realised_sales:
            sd = s.get("sell_date", "")
            month_key = sd[:7] if sd else "unknown"  # YYYY-MM
            monthly[month_key] = monthly.get(month_key, 0) + float(s.get("net_profit_loss", 0))

        rows += [
            ["", ""],
            ["=== MONTHLY REALISED P/L ===", ""],
            ["Month", "Realised P/L (₹)"],
        ]
        for month in sorted(monthly):
            rows.append([month, round(monthly[month], 2)])

        self._write_range(sheet, "A1", rows)
        logger.info("Dashboard sheet refreshed")


# ── Pure helper (also used by csv_export) ────────────────────────────────────

def _fmt_date(raw: str) -> str:
    if not raw or len(raw) < 10:
        return raw or ""
    try:
        y, m, d = raw[:10].split("-")
        return f"{d}/{m}/{y}"
    except ValueError:
        return raw


# ── Factory ───────────────────────────────────────────────────────────────────

def build_sheets_client() -> SheetsClient:
    """Convenience factory that reads credentials from config."""
    return SheetsClient(
        service_account_path=config.GOOGLE_SERVICE_ACCOUNT_JSON,
        spreadsheet_id=config.GOOGLE_SPREADSHEET_ID,
    )
