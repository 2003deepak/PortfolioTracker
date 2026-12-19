import logging
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    # Groww API Settings
    GROWW_TOTP_TOKEN: str = Field(..., env="GROWW_TOTP_TOKEN")
    GROWW_TOTP_SECRET: str = Field(..., env="GROWW_TOTP_SECRET")

    # Google Sheets settings
    GOOGLE_SERVICE_ACCOUNT_JSON: str = Field("service_account.json", env="GOOGLE_SERVICE_ACCOUNT_JSON")

    # current_stock and sold_stock live in two separate spreadsheets (not just
    # separate tabs in one spreadsheet) — each gets its own SheetsClient.
    # processed_trades is a tab inside the sold_stock spreadsheet.
    GOOGLE_SPREADSHEET_ID_CURRENT_STOCK: str = Field("", env="GOOGLE_SPREADSHEET_ID_CURRENT_STOCK")
    GOOGLE_SPREADSHEET_ID_SOLD_STOCK: str = Field("", env="GOOGLE_SPREADSHEET_ID_SOLD_STOCK")

    # Sheet tab names — current_stock / sold_stock are the user's existing
    # tabs and must keep their exact names and column layout. processed_trades
    # is a small supporting tab used only for same-day rerun idempotency.
    SHEET_CURRENT_STOCK: str = "current_stock"
    SHEET_SOLD_STOCK: str = "sold_stock"
    SHEET_PROCESSED_TRADES: str = "processed_trades"

    # Scheduling
    TIMEZONE: str = "Asia/Kolkata"
    SYNC_TIME: str = "16:30"
    NSE_HOLIDAYS_FILE: str | None = None

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        case_sensitive = False


# Create a global instance
settings = Settings()

# Module-level aliases — app/scheduler.py (and other modules) read these
# directly off `app.config` rather than through `settings`.
GOOGLE_SERVICE_ACCOUNT_JSON = Path(settings.GOOGLE_SERVICE_ACCOUNT_JSON)
GOOGLE_SPREADSHEET_ID_CURRENT_STOCK = settings.GOOGLE_SPREADSHEET_ID_CURRENT_STOCK
GOOGLE_SPREADSHEET_ID_SOLD_STOCK = settings.GOOGLE_SPREADSHEET_ID_SOLD_STOCK
SHEET_CURRENT_STOCK = settings.SHEET_CURRENT_STOCK
SHEET_SOLD_STOCK = settings.SHEET_SOLD_STOCK
SHEET_PROCESSED_TRADES = settings.SHEET_PROCESSED_TRADES
TIMEZONE = settings.TIMEZONE
SYNC_TIME = settings.SYNC_TIME
NSE_HOLIDAYS_FILE = settings.NSE_HOLIDAYS_FILE


def setup_logging(level: int = logging.INFO) -> None:
    """Configure root logging once for the whole app (console only)."""
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
