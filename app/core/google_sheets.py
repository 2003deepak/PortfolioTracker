from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Any

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from app import config

logger = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

CURRENT_STOCK_HEADERS = [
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

SOLD_STOCK_HEADERS = [
    "Stock Name",
    "Buy Date",
    "Sell Date",
    "Quantity",
    "Buy Price",
    "Sell Price",
    "Profit / Loss",
    "Percentage",
    "Days Held",
]

PROCESSED_TRADES_HEADERS = [
    "Order ID", "Trading Symbol", "Transaction Type",
    "Filled Quantity", "Average Fill Price", "Trade Date",
]


def _retarget_formula(formula: str, old_row: int, new_row: int) -> str:
    """Rewrite column-row references (e.g. C5) in a copied formula to a new row number."""
    if not formula or old_row == new_row:
        return formula
    return re.sub(rf"(?<=[A-Za-z]){old_row}(?!\d)", str(new_row), formula)


class SheetsClient:
    """Thin wrapper around the Sheets v4 API with retry + upsert helpers."""

    def __init__(self, service_account_path: Path, spreadsheet_id: str) -> None:
        creds = service_account.Credentials.from_service_account_file(
            str(service_account_path), scopes=SCOPES
        )
        self._service = build("sheets", "v4", credentials=creds, cache_discovery=False)
        self._sheets = self._service.spreadsheets()
        self._sid = spreadsheet_id
        self._sheet_titles: set[str] = set()
        self._sheet_ids: dict[str, int] = {}
        logger.info("Google Sheets client ready (spreadsheet=%s)", spreadsheet_id)

    # ── low-level helpers ────────────────────────────────────────────────

    def _execute(self, request, retries: int = 3) -> Any:
        for attempt in range(1, retries + 1):
            try:
                return request.execute()
            except HttpError as exc:
                if exc.resp.status in {429, 500, 503} and attempt < retries:
                    wait = 2 ** attempt
                    logger.warning("Sheets API error %s; retrying in %ds", exc.resp.status, wait)
                    time.sleep(wait)
                else:
                    raise

    def _load_sheet_titles(self) -> None:
        meta = self._execute(self._sheets.get(spreadsheetId=self._sid))
        sheets = meta.get("sheets", [])
        self._sheet_titles = {s["properties"]["title"] for s in sheets}
        self._sheet_ids = {s["properties"]["title"]: s["properties"]["sheetId"] for s in sheets}

    def _sheet_id(self, title: str) -> int:
        if title not in self._sheet_ids:
            self._load_sheet_titles()
        return self._sheet_ids[title]

    def _ensure_sheet(self, title: str, headers: list[str]) -> None:
        """Create the sheet with a header row if it doesn't already exist. Never touches an existing sheet's headers."""
        if not self._sheet_titles:
            self._load_sheet_titles()
        if title in self._sheet_titles:
            return
        self._execute(
            self._sheets.batchUpdate(
                spreadsheetId=self._sid,
                body={"requests": [{"addSheet": {"properties": {"title": title}}}]},
            )
        )
        self._load_sheet_titles()
        self._write_range(title, "A1", [headers])
        logger.info("Created sheet '%s'", title)

    def _read_raw(self, sheet: str, value_render_option: str) -> list[list]:
        rng = f"'{sheet}'!A1:ZZ"
        resp = self._execute(
            self._sheets.values().get(spreadsheetId=self._sid, range=rng, valueRenderOption=value_render_option)
        )
        return resp.get("values", [])

    def _read_all_values(self, sheet: str) -> list[list]:
        return self._read_raw(sheet, "UNFORMATTED_VALUE")

    def _read_all_formulas(self, sheet: str) -> list[list]:
        return self._read_raw(sheet, "FORMULA")

    def _write_range(self, sheet: str, start_cell: str, values: list[list]) -> None:
        self._execute(
            self._sheets.values().update(
                spreadsheetId=self._sid,
                range=f"'{sheet}'!{start_cell}",
                valueInputOption="USER_ENTERED",
                body={"values": values},
            )
        )

    def _append(self, sheet: str, rows: list[list]) -> None:
        if not rows:
            return
        self._execute(
            self._sheets.values().append(
                spreadsheetId=self._sid,
                range=f"'{sheet}'!A1",
                valueInputOption="USER_ENTERED",
                insertDataOption="INSERT_ROWS",
                body={"values": rows},
            )
        )

    def _delete_rows(self, sheet: str, row_numbers: list[int]) -> None:
        if not row_numbers:
            return
        sheet_id = self._sheet_id(sheet)
        requests = [
            {
                "deleteDimension": {
                    "range": {
                        "sheetId": sheet_id,
                        "dimension": "ROWS",
                        "startIndex": row_num - 1,
                        "endIndex": row_num,
                    }
                }
            }
            for row_num in sorted(row_numbers, reverse=True)
        ]
        self._execute(self._sheets.batchUpdate(spreadsheetId=self._sid, body={"requests": requests}))

    @staticmethod
    def _rows_to_dicts(values: list[list], headers: list[str]) -> list[dict]:
        if not values:
            return []
        out = []
        for i, row in enumerate(values[1:], start=2):  # skip header, 1-indexed + header
            padded = list(row) + [""] * (len(headers) - len(row))
            d = dict(zip(headers, padded))
            d["_row"] = i
            out.append(d)
        return out

    # ── current_stock ────────────────────────────────────────────────────

    def read_current_stock(self) -> list[dict]:
        """Values (not formulas) — used for the Step 1 Date/Quantity/Avg Price baseline."""
        self._ensure_sheet(config.SHEET_CURRENT_STOCK, CURRENT_STOCK_HEADERS)
        return self._rows_to_dicts(self._read_all_values(config.SHEET_CURRENT_STOCK), CURRENT_STOCK_HEADERS)

    def sync_current_stock(self, entries: dict[str, dict]) -> None:
        """
        entries: {trading_symbol: {symbol, date, quantity, avg_price,
        invested_amount}} for every symbol currently held.

        - Existing row -> update Date (only if blank), Quantity, Avg Price,
          Invested Amount. Current Price formula rewritten only if missing
          or pointing at the wrong symbol. Current Amount / Profit / Loss /
          Percentage Return are never touched.
        - New symbol -> appended with the GOOGLEFINANCE formula and, for
          the three amount/formula columns, the existing sheet's formula
          pattern retargeted to the new row (or a sane default if the
          sheet has no rows yet).
        - Symbol no longer in `entries` -> row deleted outright (Sheets
          auto-adjusts other rows' relative formula references).
        """
        self._ensure_sheet(config.SHEET_CURRENT_STOCK, CURRENT_STOCK_HEADERS)
        value_rows = self._rows_to_dicts(self._read_all_values(config.SHEET_CURRENT_STOCK), CURRENT_STOCK_HEADERS)
        formula_rows = self._rows_to_dicts(self._read_all_formulas(config.SHEET_CURRENT_STOCK), CURRENT_STOCK_HEADERS)
        formula_by_row = {r["_row"]: r for r in formula_rows}

        existing_by_key = {
            str(r["Stock Name"]).strip().upper(): r for r in value_rows if str(r.get("Stock Name", "")).strip()
        }

        template = next(
            (r for r in formula_rows if str(r.get("Current Amount", "")).startswith("=")), None
        )

        next_row = (max((r["_row"] for r in value_rows), default=1)) + 1
        held_keys = {symbol.upper() for symbol in entries}

        for symbol, data in entries.items():
            key = symbol.upper()
            price_formula = f'=GOOGLEFINANCE("NSE:{symbol}", "price")'

            if key in existing_by_key:
                row_num = existing_by_key[key]["_row"]
                existing_date = str(existing_by_key[key].get("Date", "")).strip()
                if not existing_date:
                    self._write_range(config.SHEET_CURRENT_STOCK, f"B{row_num}", [[data["date"]]])
                self._write_range(
                    config.SHEET_CURRENT_STOCK, f"C{row_num}",
                    [[data["quantity"], data["avg_price"]]],
                )
                self._write_range(config.SHEET_CURRENT_STOCK, f"F{row_num}", [[data["invested_amount"]]])

                existing_price_formula = str(formula_by_row.get(row_num, {}).get("Current Price", "")).strip()
                if existing_price_formula.upper() != price_formula.upper():
                    self._write_range(config.SHEET_CURRENT_STOCK, f"E{row_num}", [[price_formula]])
            else:
                row_num = next_row
                next_row += 1
                if template:
                    amount_f = _retarget_formula(str(template["Current Amount"]), template["_row"], row_num)
                    pl_f = _retarget_formula(str(template["Profit / Loss"]), template["_row"], row_num)
                    pct_f = _retarget_formula(str(template["Percentage Return"]), template["_row"], row_num)
                else:
                    amount_f = f"=C{row_num}*E{row_num}"
                    pl_f = f"=G{row_num}-F{row_num}"
                    pct_f = f"=H{row_num}/F{row_num}"

                row_values = [
                    symbol, data["date"], data["quantity"], data["avg_price"],
                    price_formula, data["invested_amount"], amount_f, pl_f, pct_f,
                ]
                self._append(config.SHEET_CURRENT_STOCK, [row_values])
                logger.info("current_stock: added new position %s", symbol)

        rows_to_delete = [row["_row"] for key, row in existing_by_key.items() if key not in held_keys]
        if rows_to_delete:
            self._delete_rows(config.SHEET_CURRENT_STOCK, rows_to_delete)
            for row_num in rows_to_delete:
                logger.info("current_stock: removed fully-sold position (was row %d)", row_num)

        self._execute(
            self._sheets.batchUpdate(
                spreadsheetId=self._sid,
                body={
                    "requests": [{
                        "repeatCell": {
                            "range": {
                                "sheetId": self._sheet_id(config.SHEET_CURRENT_STOCK),
                                "startRowIndex": 1,
                                "startColumnIndex": 8,
                                "endColumnIndex": 9,
                            },
                            "cell": {
                                "userEnteredFormat": {
                                    "numberFormat": {"type": "PERCENT", "pattern": "0.00%"}
                                }
                            },
                            "fields": "userEnteredFormat.numberFormat",
                        }
                    }]
                },
            )
        )

        logger.info("current_stock synced: %d open position(s)", len(entries))

    # ── sold_stock (append-only — never merged or edited) ───────────────

    def read_sold_stock(self) -> list[dict]:
        self._ensure_sheet(config.SHEET_SOLD_STOCK, SOLD_STOCK_HEADERS)
        return self._rows_to_dicts(self._read_all_values(config.SHEET_SOLD_STOCK), SOLD_STOCK_HEADERS)

    def append_sold_stock_rows(self, rows: list[list]) -> None:
        if not rows:
            return
        self._ensure_sheet(config.SHEET_SOLD_STOCK, SOLD_STOCK_HEADERS)
        self._append(config.SHEET_SOLD_STOCK, rows)
        logger.info("sold_stock: appended %d row(s)", len(rows))

    # ── processed_trades (dedup ledger, keyed by groww_order_id) ────────

    def read_processed_order_ids(self) -> set[str]:
        self._ensure_sheet(config.SHEET_PROCESSED_TRADES, PROCESSED_TRADES_HEADERS)
        rows = self._rows_to_dicts(self._read_all_values(config.SHEET_PROCESSED_TRADES), PROCESSED_TRADES_HEADERS)
        return {str(r["Order ID"]) for r in rows if str(r.get("Order ID", "")).strip()}

    def append_processed_orders(self, orders: list[dict]) -> None:
        if not orders:
            return
        rows = [
            [o["order_id"], o.get("trading_symbol", ""), o.get("transaction_type", ""),
             o.get("filled_quantity", ""), o.get("average_fill_price", ""), o.get("trade_date", "")]
            for o in orders
        ]
        self._append(config.SHEET_PROCESSED_TRADES, rows)
        logger.info("processed_trades: recorded %d new order(s)", len(rows))


def build_current_stock_client() -> SheetsClient:
    """Client for the spreadsheet holding the current_stock tab."""
    return SheetsClient(
        service_account_path=config.GOOGLE_SERVICE_ACCOUNT_JSON,
        spreadsheet_id=config.GOOGLE_SPREADSHEET_ID_CURRENT_STOCK,
    )


def build_sold_stock_client() -> SheetsClient:
    """Client for the spreadsheet holding the sold_stock and processed_trades tabs."""
    return SheetsClient(
        service_account_path=config.GOOGLE_SERVICE_ACCOUNT_JSON,
        spreadsheet_id=config.GOOGLE_SPREADSHEET_ID_SOLD_STOCK,
    )
