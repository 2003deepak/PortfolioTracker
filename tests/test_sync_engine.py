"""
Unit tests for app/sync/engine.py.

Pure logic only: no network, no Groww client, no Google Sheets client, so
these run offline and fast. Orders are shaped exactly like
groww_client.get_order_list() output — filled_quantity, average_fill_price,
transaction_type, trading_symbol, trade_date, exchange_time, groww_order_id.
"""

from datetime import datetime, timedelta

import pytz

from app.sync import engine

IST = pytz.timezone("Asia/Kolkata")


def ts(hour=10, minute=0, days_ago=0):
    dt = datetime.now(IST) - timedelta(days=days_ago)
    return dt.replace(hour=hour, minute=minute, second=0, microsecond=0).isoformat()


def make_order(order_id, symbol, txn_type, filled, price, when=None, exchange_time=None):
    when = when or ts()
    return {
        "groww_order_id": order_id,
        "trading_symbol": symbol,
        "transaction_type": txn_type,
        "filled_quantity": filled,
        "average_fill_price": price,
        "trade_date": when,
        "exchange_time": exchange_time or when,
    }


def today_ddmmyyyy() -> str:
    return engine.today_str()


# ---------------------------------------------------------------------------
# New buy: no pre-sync position, no prior orders today
# ---------------------------------------------------------------------------

def test_new_buy_opens_position_with_order_trade_date():
    positions = engine.build_initial_positions([])
    orders = [make_order("O1", "TCS", "BUY", 10, 3500, when=ts(10, 0))]

    sold_rows, processed, skipped, positions_after = engine.process_todays_orders(orders, positions, set())

    assert sold_rows == []
    assert skipped == []
    assert [p["order_id"] for p in processed] == ["O1"]
    pos = positions_after["TCS"]
    assert pos["qty"] == 10
    assert pos["avg_price"] == 3500
    assert pos["buy_date"] == today_ddmmyyyy()

    holdings = [{"trading_symbol": "TCS", "quantity": 10, "average_price": 3500}]
    rows = engine.build_current_stock_rows(holdings, {}, positions_after)
    row = rows["TCS"]
    assert row["date"] == today_ddmmyyyy()  # no pre-sync row -> falls back to this run's buy date
    assert row["quantity"] == 10.0
    assert row["avg_price"] == 3500.0
    assert row["invested_amount"] == 35000.0


# ---------------------------------------------------------------------------
# Top-up of an existing position: Date must never change
# ---------------------------------------------------------------------------

def test_top_up_updates_avg_price_but_keeps_original_date():
    pre_sync = [{"Stock Name": "INFY", "Date": "01/01/2024", "Quantity": "20", "Avg Price": "1500"}]
    positions = engine.build_initial_positions(pre_sync)

    orders = [make_order("O1", "INFY", "BUY", 10, 1800, when=ts(11, 0))]
    sold_rows, processed, skipped, positions_after = engine.process_todays_orders(orders, positions, set())

    assert sold_rows == []
    pos = positions_after["INFY"]
    assert pos["qty"] == 30
    assert pos["avg_price"] == 1600  # (20*1500 + 10*1800) / 30
    assert pos["buy_date"] == "01/01/2024"  # unchanged by the top-up

    pre_sync_by_symbol = {"INFY": pre_sync[0]}
    holdings = [{"trading_symbol": "INFY", "quantity": 30, "average_price": 1600}]
    rows = engine.build_current_stock_rows(holdings, pre_sync_by_symbol, positions_after)
    assert rows["INFY"]["date"] == "01/01/2024"


# ---------------------------------------------------------------------------
# Partial sell
# ---------------------------------------------------------------------------

def test_partial_sell_reduces_position_and_appends_one_row():
    pre_sync = [{"Stock Name": "INFY", "Date": "01/01/2024", "Quantity": "15", "Avg Price": "1500"}]
    positions = engine.build_initial_positions(pre_sync)

    orders = [make_order("O1", "INFY", "SELL", 5, 1700, when=ts(12, 0))]
    sold_rows, processed, skipped, positions_after = engine.process_todays_orders(orders, positions, set())

    assert skipped == []
    assert len(sold_rows) == 1
    row = sold_rows[0]
    # Stock Name, Buy Date, Sell Date, Quantity, Buy Price, Sell Price, P/L, %, Days Held
    assert row[0] == "INFY"
    assert row[1] == "01/01/2024"
    assert row[3] == 5.0
    assert row[4] == 1500.0
    assert row[5] == 1700.0
    assert row[6] == 1000.0  # 5 * (1700 - 1500)
    assert row[8] > 0  # Days Held computed from the (older) buy date to today

    pos = positions_after["INFY"]
    assert pos["qty"] == 10
    assert pos["avg_price"] == 1500  # cost basis of the remaining lot is unchanged
    assert pos["buy_date"] == "01/01/2024"


# ---------------------------------------------------------------------------
# Full sell: position closes and drops out of current_stock
# ---------------------------------------------------------------------------

def test_full_sell_closes_position_and_drops_from_current_stock():
    pre_sync = [{"Stock Name": "BANDHANBNK", "Date": "15/03/2023", "Quantity": "20", "Avg Price": "200"}]
    positions = engine.build_initial_positions(pre_sync)

    orders = [make_order("O1", "BANDHANBNK", "SELL", 20, 250, when=ts(13, 0))]
    sold_rows, processed, skipped, positions_after = engine.process_todays_orders(orders, positions, set())

    assert len(sold_rows) == 1
    row = sold_rows[0]
    assert row[1] == "15/03/2023"
    assert row[3] == 20.0
    assert row[6] == 1000.0  # 20 * (250 - 200)
    assert "BANDHANBNK" not in positions_after  # position fully closed

    # No longer in holdings -> excluded from current_stock entirely
    rows = engine.build_current_stock_rows([], {"BANDHANBNK": pre_sync[0]}, positions_after)
    assert rows == {}


# ---------------------------------------------------------------------------
# Two sell orders of the same stock on the same day -> two separate rows
# ---------------------------------------------------------------------------

def test_two_sells_same_day_produce_two_rows():
    pre_sync = [{"Stock Name": "INFY", "Date": "01/01/2024", "Quantity": "20", "Avg Price": "1500"}]
    positions = engine.build_initial_positions(pre_sync)

    orders = [
        make_order("O1", "INFY", "SELL", 5, 1700, when=ts(10, 0)),
        make_order("O2", "INFY", "SELL", 5, 1800, when=ts(11, 0)),
    ]
    sold_rows, processed, skipped, positions_after = engine.process_todays_orders(orders, positions, set())

    assert len(sold_rows) == 2
    assert sold_rows[0][5] == 1700.0
    assert sold_rows[1][5] == 1800.0
    assert positions_after["INFY"]["qty"] == 10
    assert {p["order_id"] for p in processed} == {"O1", "O2"}


# ---------------------------------------------------------------------------
# Intraday buy then sell of the same stock
# ---------------------------------------------------------------------------

def test_intraday_buy_then_sell_uses_todays_buy_as_cost_basis():
    positions = engine.build_initial_positions([])  # no pre-sync holding

    orders = [
        make_order("O1", "DMART", "BUY", 10, 4000, when=ts(9, 30)),
        make_order("O2", "DMART", "SELL", 4, 4200, when=ts(14, 0)),
    ]
    sold_rows, processed, skipped, positions_after = engine.process_todays_orders(orders, positions, set())

    assert skipped == []
    assert len(sold_rows) == 1
    row = sold_rows[0]
    assert row[1] == today_ddmmyyyy()  # buy date == today
    assert row[4] == 4000.0  # bought today at 4000
    assert row[5] == 4200.0
    assert row[8] == 0  # bought and sold same day

    pos = positions_after["DMART"]
    assert pos["qty"] == 6
    assert pos["avg_price"] == 4000


# ---------------------------------------------------------------------------
# Re-buy after a full sell starts a brand-new position with a new date
# ---------------------------------------------------------------------------

def test_rebuy_after_full_sell_gets_a_new_buy_date():
    pre_sync = [{"Stock Name": "DMART", "Date": "01/01/2020", "Quantity": "10", "Avg Price": "3000"}]
    positions = engine.build_initial_positions(pre_sync)

    orders = [
        make_order("O1", "DMART", "SELL", 10, 3500, when=ts(10, 0)),
        make_order("O2", "DMART", "BUY", 5, 4000, when=ts(14, 0)),
    ]
    sold_rows, processed, skipped, positions_after = engine.process_todays_orders(orders, positions, set())

    assert len(sold_rows) == 1
    assert sold_rows[0][1] == "01/01/2020"  # the closed position's original buy date

    pos = positions_after["DMART"]
    assert pos["qty"] == 5
    assert pos["avg_price"] == 4000
    assert pos["buy_date"] == today_ddmmyyyy()  # new position, new date — not 01/01/2020


# ---------------------------------------------------------------------------
# Rerun idempotency: orders already in processed_trades are not re-applied
# ---------------------------------------------------------------------------

def test_rerun_idempotency_skips_already_processed_orders():
    pre_sync = [{"Stock Name": "INFY", "Date": "01/01/2024", "Quantity": "20", "Avg Price": "1500"}]
    positions = engine.build_initial_positions(pre_sync)
    orders = [make_order("O1", "INFY", "SELL", 5, 1700, when=ts(10, 0))]

    sold_rows_1, processed_1, _, positions_after_1 = engine.process_todays_orders(orders, positions, set())
    assert len(sold_rows_1) == 1
    processed_ids = {p["order_id"] for p in processed_1}

    # Simulate a same-day rerun: same orders fetched again, but O1 is now in processed_trades,
    # and current_stock/positions baseline already reflects the first run's effect.
    sold_rows_2, processed_2, skipped_2, _ = engine.process_todays_orders(orders, positions_after_1, processed_ids)
    assert sold_rows_2 == []
    assert processed_2 == []
    assert skipped_2 == []


# ---------------------------------------------------------------------------
# Unmatched sell (no pre-sync position, no earlier buy today) is skipped
# ---------------------------------------------------------------------------

def test_unmatched_sell_is_skipped_and_not_marked_processed():
    positions = engine.build_initial_positions([])  # nothing held
    orders = [make_order("O1", "GHOST", "SELL", 5, 100, when=ts(10, 0))]

    sold_rows, processed, skipped, positions_after = engine.process_todays_orders(orders, positions, set())

    assert sold_rows == []
    assert processed == []
    assert skipped == [{"order_id": "O1", "symbol": "GHOST"}]
    assert positions_after == {}


# ---------------------------------------------------------------------------
# build_current_stock_rows: blank pre-sync Date falls back to today
# ---------------------------------------------------------------------------

def test_blank_existing_date_falls_back_to_today():
    pre_sync_by_symbol = {"TCS": {"Stock Name": "TCS", "Date": ""}}
    holdings = [{"trading_symbol": "TCS", "quantity": 10, "average_price": 3500}]
    rows = engine.build_current_stock_rows(holdings, pre_sync_by_symbol, {})
    assert rows["TCS"]["date"] == today_ddmmyyyy()
