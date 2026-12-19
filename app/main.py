"""
Daily sync entry point — orchestrates the Groww -> Google Sheets sync:

  1. Fetch current holdings (source of truth for qty/avg price)
  2. Fetch today's executed orders (trusted as-is, no extra filtering)
  3. Read existing current_stock / processed_trades sheet state
  4. Replay not-yet-processed orders against a running position seeded from
     current_stock, appending one sold_stock row per SELL order
  5. Mirror current_stock from the latest holdings
  6. Persist newly-applied order IDs for same-day rerun idempotency
  7. Log the result

current_stock and sold_stock live in two SEPARATE spreadsheets, so two
SheetsClient instances are used (processed_trades is a tab inside the
sold_stock spreadsheet).

Any failure fetching from Groww or reading/authenticating with either
spreadsheet aborts the run before any sheet is written — current_stock and
sold_stock are never partially updated because of an upstream failure.
"""

from __future__ import annotations

import logging

from app import config
from app.core.google_sheets import SheetsClient, build_current_stock_client, build_sold_stock_client
from app.core.groww import GrowwClient, groww_client as default_groww_client
from app.sync import engine

logger = logging.getLogger(__name__)


def run_sync(
    groww_client_: GrowwClient | None = None,
    current_stock_client_: SheetsClient | None = None,
    sold_stock_client_: SheetsClient | None = None,
) -> None:
    gc = groww_client_ or default_groww_client
    logger.info("=== Daily portfolio sync starting ===")

    try:
        holdings = gc.get_holding()
    except Exception:
        logger.exception("Failed to fetch Groww holdings; aborting without touching sheets.")
        return

    try:
        orders = gc.get_order_list()
    except Exception:
        logger.exception("Failed to fetch Groww orders; aborting without touching sheets.")
        return

    try:
        current_sheet = current_stock_client_ or build_current_stock_client()
        sold_sheet = sold_stock_client_ or build_sold_stock_client()
    except Exception:
        logger.exception("Failed to authenticate with Google Sheets; aborting sync.")
        return

    try:
        pre_sync_current_stock = current_sheet.read_current_stock()
        processed_order_ids = sold_sheet.read_processed_order_ids()
    except Exception:
        logger.exception("Failed to read existing sheet state; aborting without writing anything.")
        return

    pre_sync_by_symbol = {
        str(r["Stock Name"]).strip().upper(): r
        for r in pre_sync_current_stock if str(r.get("Stock Name", "")).strip()
    }

    # STEP 2 — sold_stock (append-only, running position replay)
    positions = engine.build_initial_positions(pre_sync_current_stock)
    sold_rows, newly_processed, skipped, positions_after = engine.process_todays_orders(
        orders, positions, processed_order_ids,
    )

    if sold_rows:
        try:
            sold_sheet.append_sold_stock_rows(sold_rows)
        except Exception:
            logger.exception("Failed to write sold_stock; aborting before marking any order as processed.")
            return

    if newly_processed:
        try:
            sold_sheet.append_processed_orders(newly_processed)
        except Exception:
            logger.exception(
                "sold_stock was updated but recording processed order IDs failed — "
                "these orders may be re-applied next run. Investigate the processed_trades sheet."
            )

    # STEP 3 — current_stock (mirror of get_holding())
    current_entries = engine.build_current_stock_rows(holdings, pre_sync_by_symbol, positions_after)
    try:
        current_sheet.sync_current_stock(current_entries)
    except Exception:
        logger.exception("Failed to write current_stock.")
        return

    logger.info(
        "=== Daily portfolio sync complete: %d open position(s), %d sold row(s) appended, "
        "%d sell(s) skipped (unmatched) ===",
        len(current_entries), len(sold_rows), len(skipped),
    )


def run() -> None:
    """Manual entry point: python -m app.main"""
    config.setup_logging()
    run_sync()


if __name__ == "__main__":
    run()
