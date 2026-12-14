# MandiMitra

AI-powered mandi price advisor for Indian farmers. It helps decide whether to sell a crop today or wait, using mandi prices, nearby markets, weather, and stated uncertainty.

## Layout

- `backend/` — FastAPI API (Python 3.12)
- `frontend/` — Next.js app
- `bot/` — Telegram bot
- `eval/` — recommendation evaluation
- `docs/` — project notes

Copy `.env.example` to `.env` and fill in the keys. Do not commit `.env`.

## Frontend

Next.js App Router app with Tailwind. Design tokens match the mandi rate board: cream, sand, ink, green, turmeric, up, and down. Headings use Fraunces; body uses Mukta with a Devanagari subset. Shared UI lives in `frontend/components/ui` (Button, Card, PriceTag, Badge, Select). Top nav: Home, Compare, Ask, Alerts, plus हिंदी/English.

```bash
cd frontend
cp .env.example .env.local
npm install
npm run dev
```

Open http://127.0.0.1:3000. Set `NEXT_PUBLIC_API_BASE_URL` in `frontend/.env.local` (default `http://127.0.0.1:8000`). The Home page loads crops, mandis, latest modal price, a min–max bar, and a 30-day chart from the FastAPI backend. Compare lists district mandis by modal price with haversine distance from a home mandi (coordinates from the `mandis` table), arrival volume, and a net-profit calculator; the best net option gets a turmeric badge. Start the API first so those requests succeed.

## Backend

```bash
cd backend
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000/docs for the interactive API. The health check is http://127.0.0.1:8000/health.

Local development uses SQLite at `backend/mandimitra.db` when `DATABASE_URL` is empty. A PostgreSQL `DATABASE_URL` selects the hosted database instead. Tables are created when the API starts. Changing `DATABASE_URL` does not copy rows out of the SQLite file.

Price routes read stored rows. `crop` is the commodity and `mandi` is the market. List responses include `data_date`, the latest market date in that response. A single price includes its own `date`.

- `GET /crops`
- `GET /mandis?state=`
- `GET /prices/latest?crop=&mandi=`
- `GET /prices/history?crop=&mandi=&days=30`
- `GET /compare?crop=&district=`

```bash
cd backend
source .venv/bin/activate
pytest
```

## AGMARKNET

`backend/app/services/agmarknet.py` reads `DATA_GOV_API_KEY` and `AGMARKNET_RESOURCE_ID`. This probe calls the government API and does not write the database:

```bash
cd backend
source .venv/bin/activate
python -m app.services.agmarknet
```

A live success response has `"status": "ok"` and `"source": "agmarknet"`. A failure has `"status": "error"`. The current daily resource does not accept a date filter. Arrival quantity is not in the price feed, so `arrival_tonnes` stays empty until the API sends it. `store_records` is what writes normalized rows into `prices`.

`backend/scripts/ingest.py` pages through that resource and upserts the returned rows. By default it only requests states listed in `INGEST_STATES` (comma-separated, default `Madhya Pradesh`) using the API `filters[state]` parameter, one page series per state. `--all-states` ignores that filter. It prints one progress line per page, then a JSON summary. It does not invent prices. A blank price on a later page leaves an existing stored price in place.

Optional env vars:

- `AGMARKNET_PAGE_SIZE` — rows per request (default `200`, max `1000`)
- `AGMARKNET_TIMEOUT_SECONDS` — HTTP read timeout (default `300`)
- `AGMARKNET_MAX_RETRIES` — attempts per page (default `5`), with exponential backoff and jitter
- `INGEST_STATES` — comma-separated state names (default `Madhya Pradesh`)

`--max-pages 2` stops after two pages for a short test and reports `"status": "partial"` with exit code 0. Real failures exit 1. An empty page before the reported total logs a warning, retries with backoff, and stores that outcome on the ingest run. Failed attempts add a secret-safe `last_error` field (exception type and HTTP status when present).

```bash
cd backend
source .venv/bin/activate
python scripts/ingest.py
python scripts/ingest.py --max-pages 2
python scripts/ingest.py --all-states
```

## Hosted PostgreSQL

Use the same hosted database for the API process and for scheduled ingestion. GitHub-hosted runners are ephemeral, so a SQLite file created during a workflow run disappears when the job ends.

Supabase: create a project, open Project Settings → Database, and copy the URI connection string. Prefer the session connection, or the transaction pooler on port 6543. Neon: create a project and copy the connection string from the dashboard. Both providers expect SSL. A remote URL without `sslmode` is connected with `sslmode=require`. `postgres://` and `postgresql://` URLs are loaded with the psycopg driver.

Local API:

```bash
DATABASE_URL=postgresql://USER:PASSWORD@HOST:5432/DBNAME?sslmode=require
```

Put that value in `.env` as `DATABASE_URL` for local runs against the hosted database. Do not commit `.env`.

## Automation

GitHub-hosted runners are often in the US and may not reach `data.gov.in` (`ConnectError`). Prefer a daily ingest on your Mac when that Mac can reach the API. Keep the same hosted Postgres `DATABASE_URL` in `.env` so rows accumulate in one database. Keys stay in `.env`; do not put secrets in shell scripts or launchd plists.

### Daily ingest on macOS (launchd)

1. Confirm a manual ingest works once:

```bash
cd ~/Desktop/mandimitra
source backend/.venv/bin/activate
python backend/scripts/ingest.py --max-pages 1
```

2. Make the wrapper executable:

```bash
chmod +x ~/Desktop/mandimitra/scripts/run_daily_ingest.sh
```

`scripts/run_daily_ingest.sh` activates `backend/.venv`, runs `backend/scripts/ingest.py`, and appends timestamped output to `logs/ingest.log`. The `logs/` folder is gitignored.

3. Copy the plist template and edit the three absolute paths (`WorkingDirectory`, the script path under `ProgramArguments`, and the two log paths). Replace `YOUR_USERNAME` with your macOS username (for this machine that is often `ayush`):

```bash
cp ~/Desktop/mandimitra/scripts/com.mandimitra.ingest.plist ~/Library/LaunchAgents/com.mandimitra.ingest.plist
open -e ~/Library/LaunchAgents/com.mandimitra.ingest.plist
```

The template runs at **19:00 local time** every day (`StartCalendarInterval` hour 19, minute 0).

4. Load the job, then start it once to test without waiting until 7 PM:

```bash
launchctl load ~/Library/LaunchAgents/com.mandimitra.ingest.plist
launchctl start com.mandimitra.ingest
```

5. Check the log:

```bash
tail -n 80 ~/Desktop/mandimitra/logs/ingest.log
```

You should see a timestamp line, progress lines, and a JSON summary.

6. To uninstall:

```bash
launchctl unload ~/Library/LaunchAgents/com.mandimitra.ingest.plist
rm ~/Library/LaunchAgents/com.mandimitra.ingest.plist
```

If the Mac is **asleep** at 7 PM, launchd usually runs the job when it **wakes**. If the Mac is **fully powered off** at 7 PM, that day’s run is **missed** (launchd does not backfill missed calendar times after a cold boot in this setup).

### GitHub Actions

The workflow `.github/workflows/daily-ingest.yml` is optional backup. It runs every day at 13:30 UTC (7:00 PM IST) and supports a manual run. Use it only if the runner can reach `data.gov.in`.

Create repository secrets: Settings → Secrets and variables → Actions → New repository secret:

- `DATA_GOV_API_KEY`
- `AGMARKNET_RESOURCE_ID`
- `DATABASE_URL`

`DATABASE_URL` must be the hosted PostgreSQL URL. The workflow reads only those secrets and does not contain credential values.

Manual run: Actions → Daily AGMARKNET ingestion → Run workflow.

The job installs `backend/requirements.txt` with Python 3.11 and runs `python backend/scripts/ingest.py` from the repository root. Job and step timeouts are 60 minutes. Exit 0 for `"ok"`, `"ok_unverified"`, or `"partial"`; `"error"` exits 1.
