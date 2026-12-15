# MandiMitra

AI-powered mandi price advisor for Indian farmers. It helps decide whether to sell a crop today or wait, using mandi prices, nearby markets, weather, and stated uncertainty.

## Layout

- `backend/` — FastAPI API (Python 3.12)
- `frontend/` — Next.js app
- `bot/` — Telegram bot
- `eval/` — recommendation evaluation
- `docs/` — project notes

Copy `.env.example` to `.env` and fill in the keys. Do not commit `.env`.

## Telegram bot

Async polling bot in `bot/` (`python-telegram-bot`). It posts farmer questions to `POST /chat` with the user’s saved language (SQLite by chat ID, default Hindi). Voice notes are transcribed with the same `LLM_API_KEY` (Gemini) before calling `/chat`.

```bash
# 1) API running on BACKEND_URL (default http://127.0.0.1:8000)
# 2) Repo .env has TELEGRAM_BOT_TOKEN, BACKEND_URL, LLM_API_KEY
cd bot
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m app
pytest -q   # fake backend; no live Telegram
```

See `bot/README.md` for commands (`/start`, `/language`, `/help`) and voice behaviour.

## Frontend

Next.js App Router app with Tailwind. Design tokens match the mandi rate board: cream, sand, ink, green, turmeric, up, and down. Headings use Fraunces; body uses Mukta with a Devanagari subset. Shared UI lives in `frontend/components/ui` (Button, Card, PriceTag, Badge, Select). Top nav: Home, Compare, Ask, Alerts, plus हिंदी/English (choice saved in `localStorage`). UI strings live in `frontend/locales/en.json` and `hi.json`; crop selectors show both scripts (e.g. `Soyabean / सोयाबीन`).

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

Open http://127.0.0.1:8000/docs for the interactive API. The health check is http://127.0.0.1:8000/health (`sample_mode` is included when `SAMPLE_MODE=true`).

`POST /chat` is rate-limited (10 requests/minute per client IP, plus a global 60/minute cap). Behind Render, the client key is the **last** `X-Forwarded-For` hop (appended by the trusted proxy); spoofed left-hand values are ignored. If the header is missing, the direct socket peer is used. Identical questions are cached for 5 minutes (same message, language, and latest market data date). On Gemini HTTP 429 the primary model is retried once, then `LLM_FALLBACK_MODEL`. If both fail, the API returns a friendly busy message in the user’s language. Logs include status code and model name only — never API keys.

Local development uses SQLite at `backend/mandimitra.db` when `DATABASE_URL` is empty. A PostgreSQL `DATABASE_URL` selects the hosted database instead. Tables are created when the API starts. Changing `DATABASE_URL` does not copy rows out of the SQLite file.

`SAMPLE_MODE=true` forces `backend/sample.db` and shows a **SAMPLE DATA** banner in the frontend. The API refuses to start if `SAMPLE_MODE` is on while `DATABASE_URL` still points at live Postgres. Seed fake practice rows with:

```bash
cd backend
source .venv/bin/activate
# Unset live DATABASE_URL for the seed command only — it writes sample.db only.
env -u DATABASE_URL python scripts/seed_sample.py
```

Fill missing mandi coordinates (Open-Meteo; labels `exact` or `district_centre`):

```bash
cd backend
source .venv/bin/activate
python scripts/fill_mandi_coords.py
```

Price routes read stored rows. `crop` is the commodity and `mandi` is the market. List responses include `data_date`, the latest market date in that response. A single price includes its own `date`.

- `GET /crops`
- `GET /mandis?state=`
- `GET /prices/latest?crop=&mandi=`
- `GET /prices/history?crop=&mandi=&days=30`
- `GET /compare?crop=&district=`
- `GET /signal?crop=&mandi=` — Sell / Wait / Watch with reasons and a 7-day price range (informational only)
- `POST /chat` — Ask the tool-using agent (`{"message":"…"}`). Needs `LLM_API_KEY` (Gemini). Questions and tool calls are stored in `chat_logs` for evaluation.

The Ask page is a chat UI with suggested questions and a “How I found this” section listing tools used.

```bash
cd backend
source .venv/bin/activate
python scripts/eval_forecast.py
# optional: python scripts/eval_forecast.py --crop Wheat --mandi "Indore APMC"
```

Eval prints baseline vs model MAE on held-out days. LightGBM is used when history is long enough; otherwise moving averages + trend.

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

`backend/scripts/ingest.py` pages through that resource and upserts the returned rows. By default it only requests states listed in `INGEST_STATES` (comma-separated, default `Madhya Pradesh`) using the API `filters[state]` parameter, one full page series per state (no shared page budget — one slow state does not stop the others). Retries keep the same offset (including HTTP 504). Each `(date, state)` is recorded in `ingest_state_days` as `complete` or `partial`. `--all-states` ignores the state filter. It prints progress lines, then a JSON summary (including per-state results). It does not invent prices. A blank price on a later page leaves an existing stored price in place. Forecast/signal ignore dates marked `partial` for the mandi's state.

Read-only coverage:

```bash
cd backend
source .venv/bin/activate
python scripts/coverage_report.py
```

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

### Historical backfill

`backend/scripts/backfill.py` fills past days from the historical AGMARKNET resource (`35985678-0d79-46b4-9ed6-6f13308a1d24`), which honors `filters[Arrival_Date]`. It reuses the same cleaning and name normalisation as ingest. New rows always have `is_sample=false`. If a row already exists for the same date, market, commodity, and variety, that row is kept (never updated).

**Dry-run by default** — no database writes unless you pass `--commit`. Before any write plan, it compares one overlapping day against the current daily resource (row counts, matching market+commodity+variety keys, average modal difference, and flags for unit/column mismatch; units must be rupees per quintal).

Default window is the last 30 days; default states come from `INGEST_STATES`. Use a **local** `DATABASE_URL` for the first dry run — do not point at hosted Postgres until you have reviewed the comparison and summary.

```bash
cd backend
source .venv/bin/activate
# Dry-run (fetch + report only) against a throwaway local SQLite file:
DATABASE_URL=sqlite:///./backfill-dryrun.db python scripts/backfill.py

# Narrow window / states, still dry-run:
DATABASE_URL=sqlite:///./backfill-dryrun.db python scripts/backfill.py \
  --start 2026-11-15 --end 2026-12-14 --states "Madhya Pradesh"

# Write only after reviewing the comparison + summary:
DATABASE_URL=sqlite:///./backfill-dryrun.db python scripts/backfill.py \
  --start 2026-11-15 --end 2026-12-14 --commit
```

### Mandi coordinates

`backend/scripts/geocode_mandis.py` fills `mandis.latitude` / `longitude` for markets seen in `prices`. It never invents coordinates.

1. Optional hand fixes in `backend/data/manual_coords.csv` (`market,district,state,latitude,longitude`) are applied first (`coord_source=manual`).
2. Otherwise it queries the free Open-Meteo Geocoding API (`countryCode=IN`), trying `market, district, state`, then the district name. A result whose `admin1` matches the state is preferred.
3. `coord_source` is `market` or `district_fallback`. `coord_checked` is set after an attempt. Rows that already have coordinates are skipped.

```bash
cd backend
source .venv/bin/activate
python scripts/geocode_mandis.py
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

### GitHub Actions (daily schedule + manual)

The workflow `.github/workflows/daily-ingest.yml` runs on a **schedule** (`30 13 * * *` UTC = 19:00 IST) and on **workflow_dispatch** (manual). GitHub-hosted runners are often in the US and sometimes cannot reach `data.gov.in`; re-run manually or ingest from a machine that can if ConnectTimeout appears.

Create repository secrets: **Settings → Secrets and variables → Actions → Secrets → New repository secret**:

- `DATABASE_URL`
- `DATA_GOV_API_KEY`
- `AGMARKNET_RESOURCE_ID`

Optional repository variable: **Settings → Secrets and variables → Actions → Variables → New repository variable**:

- `INGEST_STATES` (e.g. `Madhya Pradesh`)

`SAMPLE_MODE` is set to `false` in the workflow. `DATABASE_URL` must be the hosted PostgreSQL URL. The job prints only a row-count summary (status, received, inserted, updated, rejected, pages, data_date) — never secret values.

Manual run: Actions → Daily AGMARKNET ingestion → Run workflow.

The job uses Python 3.12, installs `backend/requirements.txt`, and runs `python scripts/ingest.py` from `backend/`. Timeouts are 60 minutes. Non-zero ingest exit fails the job.

## Deploy (Render + Vercel + Neon)

Do **not** paste secrets into chat or commit them. Enter values only in each host’s Environment settings.

### Database (existing Neon Postgres)

1. In the Neon console, copy the **pooled** connection string (`…-pooler…`, with `sslmode=require`).
2. Set that as `DATABASE_URL` on the API, ingest cron, and (if used) GitHub Actions — same database everywhere.
3. On first API start, `init_db()` runs `Base.metadata.create_all` and creates any missing tables, including `ingest_state_days`. No separate migration step is required for a new empty Neon database.
4. Keep `SAMPLE_MODE=false` in production.

### Backend (Render — recommended)

Blueprint file: `render.yaml` (region **Singapore**, closest Render region to India).

| Service | Type | Build | Start |
| --- | --- | --- | --- |
| `mandimitra-api` | Web | `pip install -r requirements.txt` (rootDir `backend`) | `uvicorn app.main:app --host 0.0.0.0 --port $PORT` |
| `mandimitra-telegram` | Background Worker | `pip install -r requirements.txt` (rootDir `bot`) | `python -m app` |

Daily ingest is **not** in `render.yaml` (avoids a paid Render Cron). Use GitHub Actions instead. A Render Cron Job remains optional if you add one manually later.

**Health check:** `GET /health` → `{"status":"ok","sample_mode":false}` (Render path `/health`).

**API / cron environment variables** (set in the dashboard; never commit):

| Variable | Notes |
| --- | --- |
| `DATABASE_URL` | Neon pooled URL |
| `DATA_GOV_API_KEY` | data.gov.in key |
| `AGMARKNET_RESOURCE_ID` | Current daily resource: `9ef84268-d588-465a-a308-a864a43d0070` |
| `LLM_API_KEY` | Gemini key (Ask + voice) |
| `LLM_PROVIDER` | `gemini` (optional) |
| `INGEST_STATES` | e.g. `Madhya Pradesh` |
| `CORS_ORIGINS` | Local origins **plus** your Vercel URL, comma-separated |
| `AGMARKNET_PAGE_SIZE` | optional, default `200` |
| `AGMARKNET_TIMEOUT_SECONDS` | optional, default `300` |
| `AGMARKNET_MAX_RETRIES` | optional, default `5` |
| `SAMPLE_MODE` | must be `false` |

**Telegram worker env:** `TELEGRAM_BOT_TOKEN`, `BACKEND_URL` (public API URL, no trailing slash), `LLM_API_KEY`.

**Railway alternative:** create three services (web, cron-scheduled service, worker) in region **Southeast Asia (Singapore)** with the same build/start commands and env vars. Railway also has no India region; Singapore is closest.

**Plans / sleep:** Render **free** web services sleep after idle traffic; Cron Jobs and Background Workers are **not** free. Use a paid/starter plan for the API if you need it always awake, and for the cron + Telegram worker. **Check Render’s (or Railway’s) current free-tier limits and pricing in their dashboards** before you rely on them — limits change.

If the free web tier sleeps: the first request after idle is slow; Telegram `BACKEND_URL` calls may time out until the API wakes. Prefer a non-sleeping plan for production.

### Frontend (Vercel)

1. Import the Git repo → set **Root Directory** to `frontend`.
2. Framework: Next.js (see `frontend/vercel.json`, region `sin1`).
3. Env: `NEXT_PUBLIC_API_BASE_URL` = your Render/Railway API origin (e.g. `https://mandimitra-api.onrender.com`) — no trailing slash.
4. Deploy, copy the `*.vercel.app` URL (and custom domain if any).
5. Append that origin to the API’s `CORS_ORIGINS`, then redeploy/restart the API.

### Numbered click checklist

1. Neon → confirm pooled `DATABASE_URL` (do not paste it into chat).
2. Render → New → Blueprint → connect repo → apply `render.yaml` **or** create Web + Cron + Worker manually (Singapore).
3. Render → each service → Environment → set the variables in the table above (secrets only in the UI).
4. Render → `mandimitra-api` → note the public URL; open `/health`.
5. Vercel → Add New Project → repo → Root Directory `frontend` → set `NEXT_PUBLIC_API_BASE_URL` → Deploy.
6. Copy the Vercel URL → Render API → add it to `CORS_ORIGINS` → save / redeploy API.
7. Render → `mandimitra-telegram` → set `BACKEND_URL` to the API URL + `TELEGRAM_BOT_TOKEN` + `LLM_API_KEY` → deploy worker.
8. GitHub → Settings → Secrets and variables → Actions → add `DATABASE_URL`, `DATA_GOV_API_KEY`, `AGMARKNET_RESOURCE_ID` (and optional variable `INGEST_STATES`).
9. GitHub → Actions → Daily AGMARKNET ingestion → Run workflow once to verify.

### Smoke test

1. `curl -sS https://YOUR-API-HOST/health` → `"status":"ok"`.
2. Open the Vercel site → Home → pick a crop and mandi → confirm a price (and last-updated date) loads.
3. Ask → ask a short price question in Hindi or English → expect a grounded answer (not a CORS or network error).
4. Telegram → message your bot `/start`, then a price question → expect a reply (API must be awake).

## Deployed links

Fill these in after you deploy (do not put secrets here):

| What | URL |
| --- | --- |
| Frontend (Vercel) | _TBD_ |
| API (Render/Railway) | _TBD_ |
| API health | _TBD_/health |
| API docs | _TBD_/docs |
| Telegram bot | _TBD_ (BotFather username) |
