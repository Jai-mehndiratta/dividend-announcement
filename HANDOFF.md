# Dividend Announcement Tracker — Handoff Document

## 1. Project Overview

This project is an automated NSE dividend announcement tracker. It fetches corporate actions and announcements from the NSE India API, processes them, and presents upcoming dividends with current market prices and yield percentages on a web interface.

**Live URL:** https://dividend-announcement.onrender.com  
**Repository:** https://github.com/Jai-mehndiratta/dividend-announcement  
**Database:** SQLite (`dividends.db`) — tracked via Git LFS / force-add in GitHub Actions

---

## 2. System Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                    Render Deployment                         │
│  - Serves FastAPI app on Render URL                         │
│  - Primary data fetch via /api/fetch endpoint (background)  │
│  - Fetcher uses direct NSE connection (some Render IPs work, some don't)
│  - Single persistent curl_cffi session per fetch cycle      │
│  - Small date windows + bare-endpoint fallback              │
└─────────────────────────────────────────────────────────────┘

Data refresh:
- Recommended: external cron hitting /api/fetch 4x/day
- Fallback: GitHub Actions daily at 20:30 IST (may get 403 from NSE)
```

---

## 3. Tech Stack

| Layer | Technology | Version |
|-------|-----------|---------|
| Backend | FastAPI | 0.139.0 |
| ASGI Server | Uvicorn | 0.51.0 |
| Templates | Jinja2 | 3.1.6 |
| HTTP Client | curl_cffi | >=0.15.0 |
| Env Config | python-dotenv | 1.2.2 |
| Scheduler | APScheduler | 3.10.4 |
| Requests | requests | 2.32.3 |
| Database | SQLite | 3 |
| Frontend | Tailwind CSS (CDN) | latest |
| Hosting | Render | - |
| CI/CD | GitHub Actions | - |

---

## 4. Database Schema

**File:** `app/database.py`  
**Path:** `dividends.db`

### Tables

#### `companies`
```sql
CREATE TABLE companies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL
);
```

#### `dividend_events`
```sql
CREATE TABLE dividend_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company_id INTEGER NOT NULL,
    event_type TEXT DEFAULT NULL,
    status TEXT NOT NULL DEFAULT 'Active',
    announcement_date TEXT DEFAULT '',
    dividend_amount REAL DEFAULT NULL,
    dividend_percentage REAL DEFAULT NULL,
    face_value REAL DEFAULT NULL,
    record_date TEXT DEFAULT NULL,
    ex_date TEXT DEFAULT NULL,
    agm_date TEXT DEFAULT NULL,
    payment_date TEXT DEFAULT NULL,
    financial_year TEXT DEFAULT NULL,
    source TEXT DEFAULT 'corporate_actions',
    current_version INTEGER DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    first_seen TEXT DEFAULT '',
    fo_eligible INTEGER DEFAULT NULL,
    current_market_price REAL DEFAULT NULL,
    FOREIGN KEY (company_id) REFERENCES companies(id) ON DELETE CASCADE
);
```

#### `announcements`
```sql
CREATE TABLE announcements (
    id TEXT PRIMARY KEY,
    event_id INTEGER DEFAULT NULL,
    company_id INTEGER NOT NULL,
    exchange TEXT NOT NULL DEFAULT 'NSE',
    timestamp TEXT NOT NULL,
    headline TEXT NOT NULL,
    pdf_url TEXT DEFAULT '',
    raw_text TEXT DEFAULT '',
    extracted_fields TEXT DEFAULT '{}',
    parsing_confidence REAL DEFAULT 0.0,
    doc_type TEXT DEFAULT '',
    is_new_event INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (event_id) REFERENCES dividend_events(id) ON DELETE SET NULL,
    FOREIGN KEY (company_id) REFERENCES companies(id) ON DELETE CASCADE
);
```

#### `field_history`
```sql
CREATE TABLE field_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL,
    field_name TEXT NOT NULL,
    previous_value TEXT DEFAULT NULL,
    new_value TEXT DEFAULT NULL,
    announcement_id TEXT DEFAULT NULL,
    timestamp TEXT NOT NULL,
    FOREIGN KEY (event_id) REFERENCES dividend_events(id) ON DELETE CASCADE,
    FOREIGN KEY (announcement_id) REFERENCES announcements(id) ON DELETE SET NULL
);
```

#### `run_logs`
```sql
CREATE TABLE run_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_time TEXT NOT NULL,
    ca_fetched INTEGER DEFAULT 0,
    announcements_fetched INTEGER DEFAULT 0,
    events_created INTEGER DEFAULT 0,
    events_updated INTEGER DEFAULT 0,
    rows_written INTEGER DEFAULT 0,
    errors INTEGER DEFAULT 0,
    execution_time_s REAL DEFAULT 0
);
```

#### `price_history`
```sql
CREATE TABLE price_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    date TEXT NOT NULL,
    close_price REAL NOT NULL,
    UNIQUE(symbol, date)
);
```

#### `fo_symbols`
```sql
CREATE TABLE fo_symbols (
    symbol TEXT PRIMARY KEY
);
```

### Data Flow

1. **Corporate Actions API** → `process_corporate_actions()` → `dividend_events`
2. **Announcements API** → `process_announcements()` → `announcements` table
3. **F&O Bhavcopy** → `fetch_fo_symbols()` → `fo_symbols` table
4. **Yahoo Finance** → `_fetch_yahoo_prices()` → `price_history` + `dividend_events.current_market_price`
5. **Announcement-only companies** → `get_announcement_only_companies()` → placeholder rows in UI

---

## 5. Data Sources

### NSE India APIs
- **Corporate Actions:** `https://www.nseindia.com/api/corporates-corporateActions`
- **Announcements:** `https://www.nseindia.com/api/corporate-announcements`
- **Board Meetings:** `https://www.nseindia.com/api/corporate-board-meetings`
- **F&O Bhavcopy:** `https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{date}_F_0000.csv.zip`

**Important:** NSE can block date-filtered API requests from some cloud IPs. The fetcher uses `curl_cffi` with Chrome impersonation, a **single persistent session** per fetch cycle, **small date windows**, and **bare-endpoint fallback** to maximize data collection from Render.

### Yahoo Finance
- **URL:** `https://query1.finance.yahoo.com/v8/finance/chart/{SYMBOL}.NS`
- **Purpose:** Current market prices for dividend yield calculation
- **Fallback:** Used when database prices are missing
- **Note:** No API key required

---

## 6. API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/` | GET | Home page with stats |
| `/dividends` | GET | Dividends dashboard with filters, sorting, prices |
| `/api/dividends` | GET | JSON API for dividends data |
| `/api/health` | GET | Health check with dividend count |

### Query Parameters for `/dividends` and `/api/dividends`
- `sort`: `ex_date`, `symbol`, `company_name`, `dividend_amount`, `dividend_yield_pct`, `announcement_date`, `fo_eligible`, `current_market_price`
- `order`: `asc` or `desc`
- `fo_only`: `true` / `false` — filter to F&O eligible only
- `search`: search by symbol or company name
- `min_yield`: minimum dividend yield percentage
- `new_today`: `true` / `false` — show only newly added today

### Environment Variables

| Variable | Required | Description |
|----------|----------|-------------|
| `DATABASE_PATH` | No | Path to SQLite DB (default: `dividends.db`) |
| `FETCH_TOKEN` | No | Token for manual fetch trigger via `/api/fetch` |
| `FETCH_CYCLES` | No | Number of fetch cycles per invocation. Default: `1`. Use `2` or `3` to accumulate more data from bare-endpoint caps. |
| `NSE_PROXY` | No | Optional HTTP proxy URL for NSE fetch. Leave empty unless you have a residential proxy that works from Render. |

**Note:** Angel One credentials were removed. The app no longer uses `ANGEL_API_KEY`, `ANGEL_CLIENT_ID`, `ANGEL_MPIN`, `ANGEL_TOTP_SECRET`, or `BROKER_CLIENT_TYPE`.

---

## 7. Frontend

### Templates
- `app/templates/base.html` — Base layout with Tailwind CSS, navigation, footer
- `app/templates/home.html` — Home page with stats cards
- `app/templates/dividends.html` — Main dividends table with filters

### Features
- **Sortable columns:** Click any column header to sort
- **Filters:** Search, min yield %, F&O only, New Today
- **Fixed-width table:** No horizontal scroll; columns truncated with ellipsis
- **Yield coloring:** Green for ≥3%, yellow for ≥1%, gray for <1%
- **F&O badges:** Blue badge for F&O eligible, gray "No" for non-eligible
- **PDF links:** Direct links to NSE announcement PDFs
- **Responsive:** Works on mobile and desktop

### Table Columns
1. # (row number)
2. Symbol (fixed width, truncated)
3. Company (truncated with full title on hover)
4. Type (Interim/Final/Special/Dividend badge)
5. Ann Date (announcement date)
6. Attach (PDF link or —)
7. Details (attachment text preview)
8. Amount (dividend amount, right-aligned)
9. Price (current market price, right-aligned)
10. Ex-Date (ex-date, default sort)
11. Rec Date (record date)
12. Yield (dividend yield %, right-aligned, colored)
13. F&O (F&O eligible badge)

---

## 8. Local Development

### Prerequisites
- Python 3.11+
- pip

### Setup
```bash
cd dividend-tracker
pip install -r requirements.txt
```

### Environment
Create `.env` file:
```env
FETCH_TOKEN=your-secure-token-here
DATABASE_PATH=dividends.db
```

**Note:** No Angel One credentials needed anymore.

### Run Locally
```bash
# Option 1: Direct uvicorn
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

# Option 2: Using the environment command
python nse_results_bot.py  # if applicable
```

### Fetch Data Locally
```bash
python quick_build.py
```

This will:
1. Fetch NSE corporate actions, announcements, board meetings, and F&O symbols
2. Process and insert into `dividends.db`
3. Auto-complete past events
4. Insert run log

**Important:** This must be run from a non-cloud network (your local machine works).

### Database Location
- Default: `dividends.db` in project root
- Configurable via `DATABASE_PATH` env var
- **Not** in `.gitignore` for GitHub Actions, but ignored locally

---

## 9. GitHub Actions Workflow (Optional Fallback)

**File:** `.github/workflows/fetch.yml`

### Schedule
- **Daily at 20:30 IST** (15:00 UTC)
- Manual trigger available via `workflow_dispatch`

**Note:** NSE may return **403** from some GitHub Actions runner IPs. If the workflow fails with 403s, use the Render `/api/fetch` endpoint instead.

### Steps
1. Checkout repository with full history
2. Set up Python 3.11
3. Install dependencies from `requirements.txt`
4. Run `python quick_build.py`
5. Force-add `dividends.db` to git
6. Commit and push if changes exist

### Secrets
**Currently no secrets required** (Angel One secrets removed).

If you add any future secrets (e.g., for a paid data provider), add them in:
- GitHub repo → Settings → Secrets and variables → Actions

### Important Notes
- `GITHUB_TOKEN` has read-only permissions by default
- The workflow uses `git add -f dividends.db` because it's in `.gitignore`
- The commit message includes `[skip ci]` to prevent infinite workflow loops
- **Preferred fetch method:** Render `/api/fetch` endpoint (direct NSE connection works from Render)

---

## 10. Render Deployment

**Config:** `render.yaml`

### Service
- **Type:** Web service
- **Name:** dividend-tracker
- **Environment:** Python
- **Build:** `pip install -r requirements.txt`
- **Start:** `uvicorn app.main:app --host 0.0.0.0 --port $PORT`

### Primary Data Fetch (Render)
- **Method:** `GET /api/fetch?token=FETCH_TOKEN`
- This triggers `quick_build.py` in the background on Render
- Fetcher uses single persistent session + small date windows + bare-endpoint fallback
- Database is updated in-place on Render's filesystem

### Recommended Cron Schedule
Use an external cron service to hit `/api/fetch` once per day:

| Time IST | Purpose |
|----------|---------|
| 12:00 PM | Daily data refresh |

**Setup options:**
- **cron-job.org** (free): Add URL `https://dividend-announcement.onrender.com/api/fetch?token=sjksf727`
- **GitHub Actions** (not recommended for NSE): runner IPs often get 403
- **Render Cron Jobs**: check if available on your plan

### Environment Variables
| Key | Value |
|-----|-------|
| `DATABASE_PATH` | `dividends.db` |
| `FETCH_TOKEN` | Set a secure random string for `/api/fetch` access |
| `FETCH_CYCLES` | Optional. Number of fetch cycles per invocation. Default: `1`. Use `2` or `3` to accumulate more data from bare-endpoint caps. |
| `NSE_PROXY` | Optional. Leave empty unless you have a residential proxy that works from Render. |

**No Angel One credentials needed.**

### Auto-Deploy
Render auto-deploys when:
1. Code is pushed to `main` branch
2. `dividends.db` is updated via GitHub Actions push

### Important Notes
- Render uses **free tier** — app sleeps after inactivity
- First request after sleep takes ~30 seconds to wake up
- Some Render IPs can reach NSE directly; some date-filtered endpoints may hang
- The fetcher uses bare-endpoint fallback to get ~20 items per endpoint when date params hang
- The app is **read-only** on Render — it only serves from the database
- Use `/api/fetch` or external cron to update data

---

## 11. Key Features

### Dividend Tracking
- Upcoming dividends with ex-date, record date, and amount
- Dividend yield % calculated from current market price
- F&O eligibility flag
- Event types: Interim, Final, Special, Dividend

### Price Fetching
- **On app startup:** Fetches prices for all active symbols via Yahoo Finance
- **On each API request:** Backfills missing prices for announcement-only companies
- **Price history:** Stored in `price_history` table with date
- **Database update:** `current_market_price` updated in `dividend_events`

### Announcement Integration
- Shows latest announcement PDF link and text for each company
- Announcement-only companies (not yet in CA feed) shown as placeholder rows
- Auto-backfills prices for announcement-only companies

### Filtering & Sorting
- Search by symbol or company name
- Filter by minimum yield %
- Filter by F&O eligibility
- Filter by "New Today" (companies added today)
- Sort by any column (ex-date, amount, yield, symbol, etc.)

### UI Features
- Fixed-width table with no horizontal scroll
- Truncated text with hover tooltips
- Color-coded yield percentages
- Responsive design with Tailwind CSS
- Sticky navigation header

---

## 12. Known Issues & Limitations

### 1. NSE API Blocking
- **Issue:** NSE can block or hang on date-filtered API requests from some cloud IPs
- **Impact:** Full historical data requires residential IP or local fetch
- **Workaround:** Fetcher uses bare-endpoint fallback (~20 items per endpoint) and multi-cycle accumulation
- **Future fix:** Residential proxy or alternative data provider

### 2. GitHub Actions Push Permissions
- **Issue:** `GITHUB_TOKEN` has read-only permissions
- **Impact:** Workflow cannot push commits
- **Workaround:** None implemented yet — currently uses local fetch + manual push
- **Future fix:** Create a PAT with `repo` scope and store as repository secret

### 3. Angel One API Blocking
- **Issue:** Angel One market data endpoints reject requests
- **Impact:** Cannot fetch prices via Angel One
- **Workaround:** Switched to Yahoo Finance for prices
- **Status:** Resolved — Yahoo Finance works reliably

### 4. Render Free Tier Limitations
- **Issue:** App sleeps after inactivity
- **Impact:** First request takes ~30 seconds
- **Workaround:** None needed for occasional use
- **Future fix:** Upgrade to paid Render plan

### 5. Yahoo Finance Rate Limits
- **Issue:** Too many requests may trigger rate limits
- **Impact:** Slow price loading for many symbols
- **Workaround:** Sequential fetching with 15s timeout per symbol
- **Future fix:** Add caching or batch requests

---

## 13. Project Structure

```
dividend-tracker/
├── .env                          # Local environment variables (gitignored)
├── .gitignore                    # Git ignore rules
├── .github/
│   └── workflows/
│       └── fetch.yml             # GitHub Actions workflow for daily fetch
├── app/
│   ├── __init__.py
│   ├── main.py                   # FastAPI app, routes, lifespan
│   ├── fetcher.py                # NSE/Yahoo Finance data fetchers
│   ├── processor.py              # Corporate action and announcement processing
│   ├── database.py               # SQLite database layer
│   └── templates/
│       ├── base.html             # Base template with Tailwind CSS
│       ├── home.html             # Home page
│       └── dividends.html        # Dividends dashboard
├── dividends.db                  # SQLite database (gitignored locally, force-added in CI)
├── quick_build.py                # One-time database builder
├── render.yaml                   # Render deployment config
└── requirements.txt              # Python dependencies
```

---

## 14. How to Run the Project

### Local Development
```bash
# 1. Clone repo
git clone https://github.com/Jai-mehndiratta/dividend-announcement.git
cd dividend-announcement

# 2. Install dependencies
pip install -r requirements.txt

# 3. Set up environment
echo "FETCH_TOKEN=your-token-here" > .env

# 4. Fetch data (from local network)
python quick_build.py

# 5. Run app
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

# 6. Visit http://localhost:8000/dividends
```

### Production (Render)
1. Connect repo to Render
2. Render auto-deploys from `main` branch
3. `dividends.db` must be committed to repo before deployment
4. Visit Render URL

### Updating Data
```bash
# Option 1: Run locally and push
python quick_build.py
git add -f dividends.db
git commit -m "chore: update dividends database"
git push

# Option 2: GitHub Actions (if NSE accessible from GitHub IPs)
# Trigger manually from Actions tab
```

---

## 15. Important Implementation Details

### Price Fetching
- **Startup:** `lifespan()` in `main.py` fetches prices for all active symbols
- **Request time:** `_backfill_missing_prices()` fetches prices for announcement-only companies on each API request
- **Storage:** Prices stored in `price_history` table and `dividend_events.current_market_price`
- **Source:** Yahoo Finance chart API (`query1.finance.yahoo.com/v8/finance/chart/{SYMBOL}.NS`)

### Corporate Action Processing
- Filters for dividend-related actions only
- Extracts: amount, face value, ex-date, record date, AGM date, payment date
- Determines financial year based on ex-date (April-March FY)
- Detects dividend type: Interim, Final, Special
- Updates existing events if data changes
- Tracks field history in `field_history` table

### Fetcher Implementation Details
- **Single session per cycle:** `fetch_all()` creates one `curl_cffi` session per cycle, warms cookies, reuses it for all endpoints
- **Multi-cycle support:** Set `FETCH_CYCLES` env var to run multiple fetch cycles per invocation. Each cycle uses a fresh session and accumulates unique items. Useful for working around bare-endpoint caps.
- **User-Agent rotation:** Random UA chosen from 5 Chrome/Firefox profiles per session
- **Connectivity probe:** Tests `nseindia.com` homepage first; if unreachable, all NSE fetches will fail
- **Date windows:** Expanded for full data coverage via residential proxy:
  - Corporate actions: 180 days back, 120 days forward
  - Announcements: 60 days back, 30 days forward
  - Board meetings: 90 days back, 30 days forward
  - F&O bhavcopy: latest available trading day
- **Timeout:** 30s per request (up from 20s)
- **Retries:** 2 per request (down from 3)
- **Fallback:** If date-filtered fetch fails, fetcher retries without date params (NSE returns ~20 items)
- **Proxy:** Residential HTTP proxy via `NSE_PROXY` env var (e.g., 1024Proxy). Required for reliable date-filtered API access from cloud environments.
- **Multi-cycle accumulation:** Set `FETCH_CYCLES` env var to run multiple fetch cycles per invocation. Each cycle uses a fresh session and accumulates unique items. Useful for working around bare-endpoint caps.

### Announcement Processing
- Filters 90,000+ announcements to ~3,600 dividend-related ones
- Blocks IEPF, TDS, unclaimed dividend announcements
- Stores PDF URLs and raw text for display
- Creates placeholder rows for companies with announcements but no CA data yet

### F&O Eligibility
- Parsed from NSE F&O bhavcopy CSV
- Stored in `dividend_events.fo_eligible` (0 or 1)
- Used for filtering and display

### Auto-Completion
- Events with past ex-dates are marked as `Completed`
- Happens during `quick_build.py` and can be triggered manually

---

## 16. Testing

### Local Tests
```bash
# Test database
python -c "from app.database import init_db, get_event_count; init_db(); print(get_event_count())"

# Test fetcher
python -c "from app.fetcher import fetch_all; print(fetch_all())"

# Test prices
python -c "from app.fetcher import fetch_current_prices; print(fetch_current_prices(['RELIANCE', 'TCS']))"

# Test API
curl http://localhost:8000/api/health
curl http://localhost:8000/api/dividends?sort=ex_date&order=asc
```

### Database Checks
```bash
# Check active events
python -c "from app.database import get_active_events; print(len(get_active_events(include_incomplete=True)))"

# Check prices
python -c "from app.database import get_latest_prices; prices = get_latest_prices(['RELIANCE', 'TCS']); print(prices)"
```

---

## 17. Future Improvements

1. **Fix NSE fetch from cloud:**
   - Set up a proxy/VPN for NSE requests
   - Or switch to a different data provider (e.g., Alpha Vantage, Google Finance)

2. **Fix GitHub Actions push:**
   - Create PAT with `repo` scope
   - Store as repository secret
   - Use in workflow for pushing commits

3. **Add more data sources:**
   - BSE corporate actions as fallback
   - Alternative price providers (Google Finance, etc.)

4. **Improve UI:**
   - Add charts for price history
   - Add email/Telegram alerts for new dividends
   - Add portfolio tracking

5. **Performance:**
   - Cache Yahoo Finance responses
   - Batch price fetching
   - Add pagination for large datasets

6. **Testing:**
   - Add unit tests for processor and database
   - Add integration tests for API endpoints

---

## 18. Troubleshooting

### NSE fetch times out
- **Cause:** Date-filtered endpoints hang on some Render IPs
- **Solution:** Fetcher automatically falls back to bare endpoints; use `FETCH_CYCLES=2` or `3` to accumulate more data

### Prices not showing
- **Cause:** Yahoo Finance API blocked or rate limited
- **Solution:** Wait and retry, or check internet connection
- **Debug:** Check server logs for `[fetcher] Yahoo Finance request failed`

### Database not updating
- **Cause:** `.gitignore` blocking `dividends.db`
- **Solution:** Use `git add -f dividends.db` to force-add

### GitHub Actions workflow failing
- **Cause:** NSE blocking or missing dependencies
- **Solution:** Check workflow logs for specific errors
- **Debug:** Trigger manually and review logs

### Render app sleeping
- **Cause:** Free tier sleeps after inactivity
- **Solution:** Wait 30 seconds for first request
- **Future fix:** Upgrade to paid plan

---

## 19. Contact & Support

**Repository:** https://github.com/Jai-mehndiratta/dividend-announcement  
**Live App:** https://dividend-announcement.onrender.com  
**Render Dashboard:** https://dashboard.render.com/

---

## 20. Recent Changes (as of 2026-07-19)

- Replaced Angel One with Yahoo Finance for prices
- Removed Angel One dependencies (`app/angelone.py`, `pyotp`, `.env` credentials)
- Added Yahoo Finance price backfill for announcement-only companies
- Fixed UI horizontal scroll issue with fixed-width table columns
- Removed live NSE fetch from web app — app is now read-only
- Set up GitHub Actions workflow for daily data fetch
- All 186 companies now show prices on the website

## 21. Recent Updates (as of 2026-07-20)

- **Default Ex-Date Sorting**: Set ex-dates to sort in descending order (`desc`) by default on page load/refresh, ensuring users instantly see upcoming dividends first.
- **Scraper Runtime Display Fix**: Modified the "Last Updated" timestamp query in `app/database.py` to query the latest log timestamp from the `run_logs` table instead of using `dividend_events`. This ensures the dashboard reflects the correct execution date even if a fetch run returns 0 new dividend events.
- **IST Timezone Auto-Conversion**: Updated the "Last Updated" parsing logic to parse UTC timestamps (the runner default) and automatically convert them to the IST (+5:30) timezone before display.
- **Type-Safe Sorting & Null Handling**: Fixed a critical crash where sorting float columns (like Yield and Amount) when `None` was present raised a `TypeError`. None values now cleanly fall back to the bottom of the table in both ascending and descending states.
- **Inline SVG Favicon**: Replaced the missing `stock.png` link with a lightweight, inline SVG graph icon (📈).
- **Background `/api/fetch` Endpoint**: Implemented a token-secured `/api/fetch` route that triggers the fetch script in the background of the Render server without timing out the browser request.
- **NSE Cloud Blocking Analysis**: Confirmed that some Render IPs can reach NSE homepage but date-filtered endpoints may hang. GitHub Actions IPs get 403. Direct connection works from Render for bare endpoints with ~20 item cap.
- **Multi-Cycle Fetching**: Added `FETCH_CYCLES` support to run multiple fetch cycles per invocation, accumulating unique items across cycles to work around bare-endpoint caps. Default is `1`; increase only if needed.
- **Recommended Cron Schedule**: 1x/day external cron hitting `/api/fetch` (12 PM IST) for daily data refresh.

---

## 22. Recent Updates (as of 2026-07-21)

- **Residential Proxy Integration**: Configured 1024Proxy residential HTTP proxy (`NSE_PROXY` env var) for reliable NSE API access from Render. Reduced bandwidth usage with 2 retries (down from 3) and 30s timeout (up from 20s).
- **Expanded Date Windows**: Increased fetch windows for full historical data coverage:
  - Corporate actions: 180 days back, 120 days forward (was 7 back, 1 forward)
  - Announcements: 60 days back, 30 days forward (was 1 back, 0 forward)
  - Board meetings: 90 days back, 30 days forward (was 3 back, 1 forward)
- **Reduced Fetch Frequency**: Changed from 4x/day to 1x/day (12 PM IST) with `FETCH_CYCLES=1`.
- **Bandwidth Optimization**: Lowered retries from 3 to 2 to reduce proxy bandwidth consumption. Current proxy traffic: ~490 MB remaining on plan.

*Document generated: 2026-07-19*  
*Last updated: 2026-07-21*
