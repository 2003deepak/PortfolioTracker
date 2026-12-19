# Portfolio Tracker

Automatically syncs a Groww portfolio to Google Sheets. The application uses
Google Sheets as its persistent store; it does not create a local database or
export CSV files.

## What it does

- Fetches holdings and executed orders from Groww.
- Reads the existing `current_stock` and `processed_trades` sheet data.
- Applies unprocessed orders to a running position, appending one `sold_stock`
  row for each matched sell.
- Records processed Groww order IDs in `processed_trades` to avoid applying
  the same order again on later runs.
- Refreshes `current_stock` from Groww holdings. Google Sheets formulas handle
  live prices and portfolio totals.
- Can run once on demand or on a daily schedule, skipping weekends and the
  built-in NSE holiday list.

The current-stock and sold-stock data are stored in **two separate Google
spreadsheets**. The `processed_trades` tab is created in the sold-stock
spreadsheet when needed.

## Requirements

- Python 3.10 or later
- A Groww API key and TOTP secret
- A Google Cloud service account with the Google Sheets API enabled
- Two Google spreadsheets shared with the service account as an editor

## Setup

Run these commands from the project directory in PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

Create a `.env` file in the project directory:

```dotenv
GROWW_TOTP_TOKEN=your_groww_api_key
GROWW_TOTP_SECRET=your_groww_totp_secret
GOOGLE_SERVICE_ACCOUNT_JSON=service_account.json
GOOGLE_SPREADSHEET_ID_CURRENT_STOCK=your_current_stock_spreadsheet_id
GOOGLE_SPREADSHEET_ID_SOLD_STOCK=your_sold_stock_spreadsheet_id
```

The spreadsheet ID is the value between `/d/` and `/edit` in its URL. The
optional `GOOGLE_SERVICE_ACCOUNT_JSON` setting defaults to `service_account.json`
in the project directory. Optional settings include:

| Variable | Default | Description |
| --- | --- | --- |
| `SHEET_CURRENT_STOCK` | `current_stock` | Current holdings tab name |
| `SHEET_SOLD_STOCK` | `sold_stock` | Sold holdings tab name |
| `SHEET_PROCESSED_TRADES` | `processed_trades` | Processed order IDs tab name |
| `TIMEZONE` | `Asia/Kolkata` | Scheduler timezone |
| `SYNC_TIME` | `16:30` | Daily scheduled sync time, 24-hour format |
| `NSE_HOLIDAYS_FILE` | unset | Optional text file with one ISO date (`YYYY-MM-DD`) per line |

### Google Sheets access

1. Enable the Google Sheets API in the Google Cloud project for the service
   account.
2. Create and download a service-account JSON key.
3. Place the key at the configured path.
4. Share both spreadsheets with the service account's email address and grant
   Editor access.

The application can create missing tabs and headers. Existing tabs should keep
their expected names and column layouts:

| Tab | Columns |
| --- | --- |
| `current_stock` | Stock Name, Date, Quantity, Avg Price, Current Price, Invested Amount, Current Amount, Profit / Loss, Percentage Return |
| `sold_stock` | Stock Name, Buy Date, Sell Date, Quantity, Buy Price, Sell Price, Profit / Loss, Percentage, Days Held |
| `processed_trades` | Order ID, Trading Symbol, Transaction Type, Filled Quantity, Average Fill Price, Trade Date |

## Running

Run one sync:

```powershell
python -m app.main
```

Start the scheduler, which stays running and triggers the sync at `SYNC_TIME`
on trading days:

```powershell
python -m app.scheduler
```

Trigger the scheduler's sync immediately (useful for a manual run):

```powershell
python -m app.scheduler --now
```

For unattended operation on Windows, run `python -m app.scheduler` through
Windows Task Scheduler with the project directory as the working directory.
Application logs are written to the console.

## Tests

```powershell
python -m pytest -q
```

## Credentials and data safety

Never commit `.env` or the service-account JSON key. Keep them out of source
control, restrict access to them, and rotate any key that has been exposed.
The service-account key selected in the editor should be considered
compromised: revoke that key in Google Cloud IAM and create a replacement
before the next sync.
