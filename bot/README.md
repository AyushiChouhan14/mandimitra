# MandiMitra Telegram bot

Async polling bot (`python-telegram-bot`) that asks the FastAPI agent via `POST /chat`.

## Setup

1. Create a bot with [@BotFather](https://t.me/BotFather) and copy the token.
2. In the **repo-root** `.env` (see `.env.example`):

```env
TELEGRAM_BOT_TOKEN=123456:ABC...
BACKEND_URL=http://127.0.0.1:8000
LLM_API_KEY=...          # same Gemini key as the API; needed for voice notes
# LLM_MODEL=gemini-3.8-flash
```

3. Start the API (from `backend/`) so `/chat` is reachable.
4. Install and run the bot:

```bash
cd bot
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m app
```

User languages are stored in `bot/data/bot_languages.sqlite3` (default **Hindi**). Never commit tokens or `.env`.

## Behaviour

| Input | Action |
| --- | --- |
| `/start` | Welcome (hi/en examples) + हिंदी / English buttons |
| `/language` | Language buttons again |
| `/help` | Short command help |
| Text | `POST {BACKEND_URL}/chat` with `{"message","language"}` |
| Voice | Gemini transcription (`LLM_API_KEY`) → “I heard: …” → `/chat` |
| Other | Polite “send text or voice” |

Shows typing while waiting. Backend errors get a friendly “please try again” in the user’s language; the process does not crash. Tokens and keys are never logged.

Voice uses the same Gemini key as the backend (`google-genai`). If `LLM_API_KEY` is empty, voice notes get a short “type your question” reply.

## Production (always-on worker)

Run as a **Background Worker** (polling), not a web service:

- **Start:** `python -m app` (root directory `bot/`)
- **Env:** `TELEGRAM_BOT_TOKEN`, `BACKEND_URL` (public FastAPI URL), `LLM_API_KEY`
- **Region:** Singapore on Render/Railway (closest to India)

Polling needs a process that **stays awake**. Free web tiers that sleep will drop Telegram updates or fail `/chat` while the API is cold. Use a paid/starter worker plan and an always-on API. **Check the host’s current free-tier limits** before relying on free compute.

Language prefs default to a local SQLite file under `bot/data/` — ephemeral disks reset that file on redeploy (users fall back to Hindi until they pick again).

See the root `README.md` Deploy section for the full checklist.

## Tests

```bash
cd bot
source .venv/bin/activate
pytest -q
```

Tests use a fake `/chat` client and mocked Telegram updates — no live Telegram or Gemini calls.
