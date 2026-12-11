# Human-in-the-Loop Meeting Assistant

An AI agent that checks your Google Calendar, books meetings and emails people about them,
but **pauses for your approval** before it does anything that can't be undone.

| Tool | What it does | Needs approval? |
|---|---|---|
| `get_available_slots` | Reads free/busy from Google Calendar | No |
| `create_calendar_event` | Creates an event (and invites guests) | **Yes** |
| `create_email_draft` | Creates a Gmail draft | No |
| `send_email` | Sends the draft | **Yes** |

When the agent reaches a gated tool, the run is paused and saved to SQLite. The UI shows an
approval card where you can **approve**, **edit** (change the time or the email text) or **reject**.
The run then continues from exactly where it stopped.

**Stack:** LangChain `create_agent` + `HumanInTheLoopMiddleware` · LangGraph SQLite checkpointer ·
FastAPI · Streamlit · Google Calendar & Gmail APIs · any tool-calling LLM via OpenRouter.

For the full architecture, the API reference and the **step-by-step Google Cloud setup**, see
[documentation.md](documentation.md).

---

## Prerequisites

- Python **3.11+** (3.10 is the minimum)
- A Google account (Gmail + Google Calendar)
- A Google Cloud project with an OAuth **Desktop** client, saved as `credentials.json`.
  See [documentation.md, Section 8](documentation.md#8-google-cloud-setup-step-by-step).
- An [OpenRouter API key](https://openrouter.ai/keys)

---

## 1. Install

```bash
python3 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## 2. Configure

```bash
cp .env.example .env
```

Edit `.env`:

| Variable | Description | Default |
|---|---|---|
| `OPENROUTER_API_KEY` | Your OpenRouter key | *(required)* |
| `MODEL` | Any OpenRouter model that supports tool calling | `deepseek/deepseek-v4.1-flash` |
| `MAX_TOKENS` | Max tokens per LLM reply (caps OpenRouter's credit reservation) | `4096` |
| `TIMEZONE` | IANA time zone for all dates and times | `Asia/Kolkata` |
| `GOOGLE_CREDENTIALS_FILE` | OAuth client file, relative to project root | `credentials.json` |
| `GOOGLE_TOKEN_FILE` | Where the OAuth token is saved | `token.json` |
| `API_URL` | Backend address | `http://localhost:8000` |

> The Streamlit app reads `API_URL` from the **shell environment**, not from `.env`. You only
> need to set it if the API is not on `http://localhost:8000`:
> `API_URL=http://host:port streamlit run frontend/app.py`

## 3. Authorize Google (one time) (Check Documentation on how to do it)

Place `credentials.json` in the project root, then:

```bash
python -m scripts.google_auth
```

A browser opens. Sign in, click **Continue** on the "Google hasn't verified this app" screen,
and **tick every permission checkbox**. On success it saves `token.json` and prints:

```
Saved token.json
Granted scopes:
  - https://www.googleapis.com/auth/calendar.events
  - https://www.googleapis.com/auth/calendar.freebusy
  - https://www.googleapis.com/auth/gmail.compose

Calendar check OK: 2 busy block(s) today (Asia/Kolkata).
```

> While the Google app is in **Testing** mode, the token expires after about 7 days.
> Re-run this command when you see "Google token is invalid or revoked".

## 4. Run

Use two terminals, both in the project root with the venv active.

```bash
# Terminal 1: API (its log is the "behind the scenes" view of the agent)
python -m uvicorn backend.main:app

# Terminal 2: UI
python -m streamlit run frontend/app.py
```

Open **http://localhost:8501**. The API's interactive docs are at **http://localhost:8000/docs**.

---

## 5. Testing

There is no automated test suite: every tool calls the real Google APIs. Test against your own
account and clean up test events and emails afterwards. **Use your own email address (or one
you control) as the recipient.**

### 5.1 Smoke test

| Check | Command / action | Expected |
|---|---|---|
| Google auth works | `python -m scripts.google_auth` | `Calendar check OK` line |
| API starts | `python -m uvicorn backend.main:app` | No errors; a missing key or bad config fails here |
| API responds | `curl -X POST localhost:8000/threads` | `{"thread_id":"..."}` |
| UI connects | Open http://localhost:8501 | Greeting message, no red error box |

### 5.2 Functional scenarios (in the UI)

Click **New chat** before each scenario.

| # | Prompt / action | Expected result |
|---|---|---|
| 1 | *"When am I free tomorrow between 3 PM and 5 PM?"* | Agent lists free slots. **No approval card** (read-only tool). |
| 2 | *"I need to meet with Emily tomorrow to discuss her business proposal. She is available between 3 PM and 5 PM. Block 30 minutes in my calendar and send an email to Emily regarding the same."* | Agent **asks for Emily's email address** (it must never guess one). |
| 3 | Reply with an address you control | **Calendar approval card** appears. Chat input is disabled. |
| 4 | Click **Approve & create event** | Event appears in Google Calendar. A draft is created, then an **Email approval card** appears. |
| 5 | Edit the subject/body, click **Approve & send** | The **edited** text is what arrives in the inbox and in Gmail *Sent*. |
| 6 | Repeat 2–3, change the start/end time on the card, approve | Event is created at **your** time, not the proposed one. |
| 7 | Repeat 2–3, click **Reject** | Nothing is created; the agent acknowledges the rejection. |
| 8 | While a card is pending, refresh the browser | The same card comes back (the thread id is in the URL `?thread=...`). |
| 9 | While a card is pending, stop and restart the API, then approve | The run resumes: state was saved in `checkpoints.db`, not in memory. |

Watch Terminal 1 while testing. You should see lines such as:

```
[thread 3f2a9c1e] tool call: get_available_slots (auto) 2026-11-29 15:00-17:00, 30 min
[thread 3f2a9c1e] PAUSED before create_calendar_event, waiting for human. args={...}
[thread 3f2a9c1e] checkpoint saved; run is parked until a decision arrives
[thread 3f2a9c1e] decision received: EDIT create_calendar_event -> {"start": "...", "end": "..."}
[thread 3f2a9c1e] continuing the paused run (Command(resume=...)) on the same thread_id
```

### 5.3 API-level test (no UI)

```bash
TID=$(curl -s -X POST localhost:8000/threads | python -c "import sys,json;print(json.load(sys.stdin)['thread_id'])")

curl -s -X POST localhost:8000/threads/$TID/messages \
  -H 'Content-Type: application/json' \
  -d '{"text":"Block 30 minutes tomorrow between 3 and 5 PM for planning. No guests."}'
# -> "status": "awaiting_approval", "pending": [{"tool": "create_calendar_event", ...}]

# Negative test: a new message while paused is refused
curl -s -X POST localhost:8000/threads/$TID/messages \
  -H 'Content-Type: application/json' -d '{"text":"hello"}'
# -> 409 "This conversation is waiting for an approval decision."

# Approve, edit or reject (one decision per pending action, in order)
curl -s -X POST localhost:8000/threads/$TID/decisions \
  -H 'Content-Type: application/json' \
  -d '{"decisions":[{"type":"edit","args":{"start":"2026-11-29T16:00","end":"2026-11-29T16:30"}}]}'
# other options: {"type":"approve"}   {"type":"reject","message":"Not this week"}

curl -s localhost:8000/threads/$TID      # final state, "status": "completed"
```

### 5.4 Inspect what the checkpointer saved

```bash
python -m scripts.inspect_db               # every thread and whether it is waiting for a human
python -m scripts.inspect_db <thread_id>   # saved messages, tool calls and the interrupt payload
```

### 5.5 Experiment: run without the approval gate

To see why the gate matters, comment out the `HumanInTheLoopMiddleware(...)` line in
[backend/agent.py](backend/agent.py) and restart the API. The agent now creates the event and
sends the email with no pause. **This sends real email.** Restore the line afterwards.

---

## Reset

```bash
rm -f checkpoints.db checkpoints.db-shm checkpoints.db-wal   # forget all conversations
rm -f token.json                                             # forget the Google sign-in
```

## Troubleshooting

| Symptom | Fix |
|---|---|
| `token.json not found` | Run `python -m scripts.google_auth` |
| `Google token is invalid or revoked` / `invalid_grant` | Token expired (Testing mode: ~7 days). Re-run `python -m scripts.google_auth` |
| `Error 403: access_denied` during sign-in | Add your Gmail address as a **Test user** in Google Cloud ([docs §8.4](documentation.md#84-audience-and-test-users)) |
| `WARNING: these scopes were not granted` | Re-run auth and tick **every** checkbox on the consent screen |
| Tool returns `... API has not been used in project ...` | Enable the Calendar API / Gmail API ([docs §8.2](documentation.md#82-enable-the-apis)) |
| `redirect_uri_mismatch` | The OAuth client must be type **Desktop app**, not Web application |
| UI: `Can't reach the API at http://localhost:8000` | Start the API (Terminal 1) or set `API_URL` |
| `502: Agent run failed` | Check `OPENROUTER_API_KEY`, credit balance, and that `MODEL` supports tool calling |

## Project layout

```
backend/
  main.py            FastAPI endpoints (threads, messages, decisions)
  agent.py           Agent, approval policy, system prompt, SQLite checkpointer
  tools.py           The four Google tools
  google_clients.py  OAuth scopes, token loading/refresh, API clients
  schemas.py         Request/response models
  config.py          Settings from .env
  log.py             One-line thread-tagged logs
frontend/
  app.py             Streamlit chat + approval cards
  api.py             HTTP client for the backend
scripts/
  google_auth.py     One-time OAuth consent -> token.json
  inspect_db.py      Read checkpoints.db in human-readable form
```

Secrets (`.env`, `credentials.json`, `token.json`) and `checkpoints.db*` are git-ignored. Never commit them.
