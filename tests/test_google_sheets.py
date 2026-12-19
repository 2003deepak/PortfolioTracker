"""
Unit tests for app/core/google_sheets.py's current_stock formula handling.

A minimal in-memory fake stands in for the Sheets v4 API resource
(`spreadsheets()`), so these run offline without any Google credentials or
network access.
"""

import re

from app.core import google_sheets
from app.core.google_sheets import SheetsClient

HEADER = google_sheets.CURRENT_STOCK_HEADERS


class _Exec:
    def __init__(self, result):
        self._result = result

    def execute(self):
        return self._result


def _parse_cell(cell: str) -> tuple[int, int]:
    m = re.match(r"([A-Z]+)(\d+)", cell)
    col_letters, row = m.group(1), int(m.group(2))
    col = 0
    for ch in col_letters:
        col = col * 26 + (ord(ch) - ord("A") + 1)
    return row - 1, col - 1


def _ensure_row(grid: list[list], row_idx: int) -> None:
    while len(grid) <= row_idx:
        grid.append([])


def _set_cell(row: list, col_idx: int, value) -> None:
    while len(row) <= col_idx:
        row.append("")
    row[col_idx] = value


class _FakeValues:
    def __init__(self, sheet_data: dict) -> None:
        self.sheet_data = sheet_data
        self.updates = []

    def get(self, spreadsheetId, range, valueRenderOption="FORMATTED_VALUE"):
        title = range.split("'!")[0].strip("'")
        data = self.sheet_data.get(title, {"values": [], "formulas": []})
        grid = data["formulas"] if valueRenderOption == "FORMULA" else data["values"]
        return _Exec({"values": [list(r) for r in grid]})

    def update(self, spreadsheetId, range, valueInputOption, body):
        self.updates.append((range, body["values"]))
        title, cell = range.split("'!")
        title = title.strip("'")
        row0, col0 = _parse_cell(cell)
        data = self.sheet_data.setdefault(title, {"values": [], "formulas": []})
        for r, row_vals in enumerate(body["values"]):
            row_idx = row0 + r
            _ensure_row(data["values"], row_idx)
            _ensure_row(data["formulas"], row_idx)
            for c, val in enumerate(row_vals):
                col_idx = col0 + c
                _set_cell(data["values"][row_idx], col_idx, val)
                _set_cell(data["formulas"][row_idx], col_idx, val)
        return _Exec({})

    def append(self, spreadsheetId, range, valueInputOption, insertDataOption, body):
        title = range.split("'!")[0].strip("'")
        data = self.sheet_data.setdefault(title, {"values": [], "formulas": []})
        for row in body["values"]:
            data["values"].append(list(row))
            data["formulas"].append(list(row))
        return _Exec({})


class _FakeSpreadsheets:
    def __init__(self, sheet_data: dict) -> None:
        self._values_api = _FakeValues(sheet_data)
        self.batch_updates = []

    def values(self):
        return self._values_api

    def batchUpdate(self, spreadsheetId, body):
        self.batch_updates.append(body)
        return _Exec({})


def make_client(sheet_data: dict) -> SheetsClient:
    client = SheetsClient.__new__(SheetsClient)
    client._sheets = _FakeSpreadsheets(sheet_data)
    client._sid = "test-sheet"
    client._sheet_titles = {"current_stock"}
    client._sheet_ids = {"current_stock": 111}
    return client


def test_new_buy_gets_googlefinance_formula_and_retargeted_amount_formulas():
    sheet_data = {
        "current_stock": {
            "values": [HEADER, ["INFY", "01/01/2024", 20, 1500, 1600, 30000, 32000, 2000, "6.67%"]],
            "formulas": [HEADER, [
                "INFY", "01/01/2024", 20, 1500,
                '=GOOGLEFINANCE("NSE:INFY", "price")',
                30000, "=C2*E2", "=G2-F2", "=H2/F2",
            ]],
        }
    }
    client = make_client(sheet_data)

    entries = {
        "TCS": {"symbol": "TCS", "date": "10/12/2026", "quantity": 10.0, "avg_price": 3500.0, "invested_amount": 35000.0},
        "INFY": {"symbol": "INFY", "date": "01/01/2024", "quantity": 20.0, "avg_price": 1500.0, "invested_amount": 30000.0},
    }
    client.sync_current_stock(entries)

    formulas = sheet_data["current_stock"]["formulas"]
    values = sheet_data["current_stock"]["values"]

    new_formula_row = formulas[2]
    assert new_formula_row[0] == "TCS"
    assert new_formula_row[4] == '=GOOGLEFINANCE("NSE:TCS", "price")'
    assert new_formula_row[6] == "=C3*E3"
    assert new_formula_row[7] == "=G3-F3"
    assert new_formula_row[8] == "=H3/F3"

    new_values_row = values[2]
    assert new_values_row[1] == "10/12/2026"
    assert new_values_row[2] == 10.0
    assert new_values_row[3] == 3500.0
    assert new_values_row[5] == 35000.0

    # Existing row's formula columns are untouched — correct price formula is
    # left alone, Current Amount / P&L / % are never rewritten for existing rows.
    infy_formula_row = formulas[1]
    assert infy_formula_row[4] == '=GOOGLEFINANCE("NSE:INFY", "price")'
    assert infy_formula_row[6] == "=C2*E2"
    assert infy_formula_row[7] == "=G2-F2"
    assert infy_formula_row[8] == "=H2/F2"


def test_existing_row_with_wrong_price_formula_is_corrected():
    sheet_data = {
        "current_stock": {
            "values": [HEADER, ["TCS", "01/01/2024", 10, 3000, 3100, 30000, 31000, 1000, "3.33%"]],
            "formulas": [HEADER, [
                "TCS", "01/01/2024", 10, 3000,
                '=GOOGLEFINANCE("NSE:WRONGSYMBOL", "price")',
                30000, "=C2*E2", "=G2-F2", "=H2/F2",
            ]],
        }
    }
    client = make_client(sheet_data)

    entries = {"TCS": {"symbol": "TCS", "date": "01/01/2024", "quantity": 10.0, "avg_price": 3000.0, "invested_amount": 30000.0}}
    client.sync_current_stock(entries)

    assert sheet_data["current_stock"]["formulas"][1][4] == '=GOOGLEFINANCE("NSE:TCS", "price")'


def test_existing_row_blank_price_formula_is_filled_in():
    sheet_data = {
        "current_stock": {
            "values": [HEADER, ["TCS", "01/01/2024", 10, 3000, "", 30000, "", "", ""]],
            "formulas": [HEADER, ["TCS", "01/01/2024", 10, 3000, "", 30000, "", "", ""]],
        }
    }
    client = make_client(sheet_data)

    entries = {"TCS": {"symbol": "TCS", "date": "01/01/2024", "quantity": 10.0, "avg_price": 3000.0, "invested_amount": 30000.0}}
    client.sync_current_stock(entries)

    assert sheet_data["current_stock"]["formulas"][1][4] == '=GOOGLEFINANCE("NSE:TCS", "price")'


def test_date_only_set_when_existing_date_is_blank():
    sheet_data = {
        "current_stock": {
            "values": [HEADER, ["TCS", "", 10, 3000, 3100, 30000, 31000, 1000, "3.33%"]],
            "formulas": [HEADER, [
                "TCS", "", 10, 3000, '=GOOGLEFINANCE("NSE:TCS", "price")',
                30000, "=C2*E2", "=G2-F2", "=H2/F2",
            ]],
        }
    }
    client = make_client(sheet_data)

    entries = {"TCS": {"symbol": "TCS", "date": "10/12/2026", "quantity": 10.0, "avg_price": 3000.0, "invested_amount": 30000.0}}
    client.sync_current_stock(entries)

    assert sheet_data["current_stock"]["values"][1][1] == "10/12/2026"


def test_existing_date_is_not_rewritten_and_return_is_formatted_as_percent():
    sheet_data = {
        "current_stock": {
            "values": [HEADER, ["TCS", 46315, 10, 3000, 3100, 30000, 31000, 1000, 0.0333]],
            "formulas": [HEADER, [
                "TCS", 46315, 10, 3000,
                '=GOOGLEFINANCE("NSE:TCS", "price")',
                30000, "=C2*E2", "=G2-F2", "=H2/F2",
            ]],
        }
    }
    client = make_client(sheet_data)

    entries = {
        "TCS": {
            "symbol": "TCS",
            "date": "19/12/2026",
            "quantity": 10.0,
            "avg_price": 3000.0,
            "invested_amount": 30000.0,
        }
    }
    client.sync_current_stock(entries)

    assert sheet_data["current_stock"]["values"][1][1] == 46315
    update_ranges = [range for range, _ in client._sheets._values_api.updates]
    assert "'current_stock'!B2" not in update_ranges
    percent_request = client._sheets.batch_updates[-1]["requests"][0]["repeatCell"]
    assert percent_request["range"]["startColumnIndex"] == 8
    assert percent_request["cell"]["userEnteredFormat"]["numberFormat"] == {
        "type": "PERCENT",
        "pattern": "0.00%",
    }
