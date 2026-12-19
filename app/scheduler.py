"""
Daily scheduler — runs the sync once after market close (default 4:00 PM IST)
on NSE trading days only.

Usage:
    python -m app.scheduler            # run the daemon
    python -m app.scheduler --now      # trigger sync immediately (for testing)

The scheduler is built on APScheduler with a BlockingScheduler so it can be
kept alive as a background service or a systemd / Windows Task Scheduler job.
"""

from __future__ import annotations

import logging
import sys
from datetime import date

import pytz
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from app import config
from app.main import run_sync

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# NSE holiday list — extend annually or point NSE_HOLIDAYS_FILE to a text file
# with one ISO date per line.
# ---------------------------------------------------------------------------

_NSE_HOLIDAYS_2025 = {
    "2025-01-14",  # Makar Sankranti
    "2025-02-19",  # Chhatrapati Shivaji Maharaj Jayanti
    "2025-02-26",  # Mahashivratri
    "2025-03-14",  # Holi
    "2025-03-31",  # Id-ul-Fitr (Ramzan Id)
    "2025-04-10",  # Shri Ram Navami
    "2025-04-14",  # Dr. Baba Saheb Ambedkar Jayanti
    "2025-04-18",  # Good Friday
    "2025-05-01",  # Maharashtra Day
    "2025-08-15",  # Independence Day
    "2025-08-27",  # Ganesh Chaturthi
    "2025-10-02",  # Gandhi Jayanti
    "2025-10-21",  # Dussehra
    "2025-10-23",  # Diwali Laxmi Pujan
    "2025-10-24",  # Diwali-Balipratipada
    "2025-11-05",  # Prakash Gurpurb Sri Guru Nanak Dev Ji
    "2025-12-25",  # Christmas
}

_NSE_HOLIDAYS_2026 = {
    "2026-01-26",  # Republic Day
    "2026-03-19",  # Holi
    "2026-04-02",  # Ram Navami
    "2026-04-03",  # Good Friday
    "2026-04-14",  # Dr. Ambedkar Jayanti
    "2026-05-01",  # Maharashtra Day
    "2026-08-15",  # Independence Day
    "2026-09-19",  # Ganesh Chaturthi
    "2026-10-02",  # Gandhi Jayanti / Dussehra
    "2026-11-14",  # Diwali Laxmi Pujan
    "2026-11-25",  # Guru Nanak Jayanti (approximate)
    "2026-12-25",  # Christmas
}

_BUILTIN_HOLIDAYS: set[str] = _NSE_HOLIDAYS_2025 | _NSE_HOLIDAYS_2026


def _load_holidays() -> set[str]:
    holidays = set(_BUILTIN_HOLIDAYS)
    path = config.NSE_HOLIDAYS_FILE
    if path:
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#"):
                        holidays.add(line)
            logger.debug("Loaded %d holidays from %s", len(holidays), path)
        except FileNotFoundError:
            logger.warning("NSE_HOLIDAYS_FILE '%s' not found; using built-in list", path)
    return holidays


def is_trading_day(check_date: date | None = None) -> bool:
    """Return True if check_date (defaults to today) is an NSE trading day."""
    check_date = check_date or date.today()
    if check_date.weekday() >= 5:  # Saturday=5, Sunday=6
        return False
    holidays = _load_holidays()
    return check_date.isoformat() not in holidays


def scheduled_job() -> None:
    """The function called by APScheduler at the configured time each day."""
    today = date.today()
    if not is_trading_day(today):
        logger.info(
            "Skipping sync on %s — not a trading day", today.isoformat()
        )
        return
    logger.info("Scheduled sync triggered for %s", today.isoformat())
    run_sync()


def start_scheduler() -> None:
    """Start the blocking scheduler daemon."""
    config.setup_logging()
    hour, minute = config.SYNC_TIME.split(":")

    scheduler = BlockingScheduler(timezone=config.TIMEZONE)
    scheduler.add_job(
        scheduled_job,
        trigger=CronTrigger(
            hour=int(hour),
            minute=int(minute),
            timezone=config.TIMEZONE,
        ),
        id="daily_portfolio_sync",
        name="Groww Portfolio Daily Sync",
        misfire_grace_time=3600,  # allow up to 1 h late start
        coalesce=True,
    )

    logger.info(
        "Scheduler started. Sync will run at %s IST on trading days.",
        config.SYNC_TIME,
    )
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Scheduler stopped.")


if __name__ == "__main__":
    config.setup_logging()
    if "--now" in sys.argv:
        logger.info("Manual trigger requested via --now flag")
        run_sync()
    else:
        start_scheduler()
