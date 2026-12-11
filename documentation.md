# Human-in-the-Loop Meeting Assistant: Documentation

This document explains how the application works, file by file, and walks through the full
Google Cloud setup (project, APIs, OAuth consent screen, scopes and credentials).

For quick install, run and test instructions, see [README.md](README.md).

## Contents

1. [What the application does](#1-what-the-application-does)
2. [Architecture](#2-architecture)
3. [How a request flows](#3-how-a-request-flows)
4. [The human-in-the-loop mechanism](#4-the-human-in-the-loop-mechanism)
5. [Tools reference](#5-tools-reference)
6. [REST API reference](#6-rest-api-reference)
7. [The Streamlit UI](#7-the-streamlit-ui)
8. [Google Cloud setup (step by step)](#8-google-cloud-setup-step-by-step)
9. [Configuration reference](#9-configuration-reference)
10. [Persistence and state](#10-persistence-and-state)
11. [Security notes](#11-security-notes)
12. [Extending the application](#12-extending-the-application)
13. [Troubleshooting](#13-troubleshooting)
14. [Known limitations](#14-known-limitations)

---

## 1. What the application does

You type a request like:

> *"I need to meet with Emily tomorrow to discuss her business proposal. She is available between
> 3 PM and 5 PM. Block 30 minutes in my calendar and send an email to Emily regarding the same."*

The agent then:

1. checks your Google Calendar for free 30-minute slots between 3 and 5 PM,
2. **pauses** and shows you the event it wants to create (you can change the time, approve or reject),
3. writes an email draft in Gmail,
4. **pauses** again and shows you the email (you can edit subject and body, approve or reject),
5. sends the email and reports back.

The prompt doesn't describe those steps: the model decides which tools to call, in what order and
with what arguments. The guiding principle is:

> **The LLM decides what action to take. The execution layer decides whether it is allowed to.**

Reading the calendar and drafting an email are reversible, so they run freely. Creating an event
(which also emails invitations to guests) and sending an email affect the real world, so they
require a human decision. That rule is enforced in code, not in the prompt, so it holds no matter
what the model decides.

---

## 2. Architecture

```mermaid
flowchart LR
    U[User] --> UI[Streamlit chat<br/>+ approval cards]
    UI -- HTTP/JSON --> API[FastAPI]
    API --> AG[LangChain agent<br/>create_agent]
    AG --> LLM[LLM via OpenRouter]
    AG --> HITL{{HumanInTheLoopMiddleware}}
    HITL --> T[Tools]
    T --> GC[(Google Calendar API)]
    T --> GM[(Gmail API)]
    AG <--> CP[(SQLite checkpointer<br/>checkpoints.db)]
```

| Layer | Technology | Responsibility |
|---|---|---|
| UI | Streamlit (`frontend/`) | Chat, approval cards. Talks **only** to the API. |
| API | FastAPI (`backend/main.py`) | Starts runs, reports state, forwards human decisions. |
| Agent | LangChain `create_agent` (`backend/agent.py`) | LLM + tools + middleware + checkpointer. |
| Gate | `HumanInTheLoopMiddleware` | Pauses the run before gated tool calls. |
| State | LangGraph `SqliteSaver` | Saves each conversation's full state by `thread_id`. |
| Tools | `backend/tools.py` | Four functions calling the real Google APIs. |
| Auth | `backend/google_clients.py`, `scripts/google_auth.py` | OAuth scopes, token creation and refresh. |

### 2.1 File-by-file

| File | What's in it |
|---|---|
| `backend/config.py` | `Settings` (pydantic-settings) loaded from `.env`; resolves file paths relative to the project root; exposes `settings.tz`. |
| `backend/google_clients.py` | The three OAuth `SCOPES`; `load_credentials()` reads `token.json`, refreshes an expired access token and writes it back; `calendar_service()` / `gmail_service()` build a fresh client per call (the underlying `httplib2` client isn't thread-safe and FastAPI runs sync endpoints in a thread pool). |
| `backend/tools.py` | The four `@tool` functions with Pydantic argument schemas. They contain **no approval logic**. Google errors are returned as `{"error": ...}` JSON so the agent can explain the failure instead of crashing. |
| `backend/agent.py` | `APPROVAL_POLICY`, the system prompt (rebuilt on every model call so "today" and "tomorrow" are always correct), and `get_agent()`, which builds the agent once per process. |
| `backend/schemas.py` | Pydantic request/response models, including the `approve` / `edit` / `reject` decision union. |
| `backend/main.py` | The four REST endpoints and the translation between UI decisions and the middleware's decision format. |
| `backend/log.py` | `tlog()`: one-line logs prefixed with the short thread id. |
| `frontend/api.py` | Thin `requests` wrapper around the API; converts HTTP errors into readable `ApiError`s. |
| `frontend/app.py` | Chat UI, calendar card, email card, generic card for any other gated tool. |
| `scripts/google_auth.py` | One-time OAuth consent flow; saves `token.json` and verifies it with a free/busy query. |
| `scripts/inspect_db.py` | Decodes `checkpoints.db` (binary msgpack) into readable output. |

---

## 3. How a request flows

### 3.1 The agent loop

```mermaid
flowchart LR
    M[LLM decides<br/>next tool call] --> G{Gated tool?}
    G -- no --> X[Run tool]
    G -- yes --> P[[PAUSE<br/>save state under thread_id<br/>return pending call to UI]]
    P -- approve / edit --> X
    P -- reject --> M
    X --> M
```

### 3.2 One approval, end to end

```mermaid
sequenceDiagram
    participant User
    participant UI as Streamlit
    participant API as FastAPI
    participant Agent as Agent + checkpointer
    participant Google

    User->>UI: "Meet Emily tomorrow 3–5 PM…"
    UI->>API: POST /threads/{id}/messages
    API->>Agent: invoke(message, thread_id)
    Agent->>Google: get_available_slots (auto)
    Agent-->>API: PAUSED before create_calendar_event (state saved)
    API-->>UI: status=awaiting_approval, pending=[event args]
    UI-->>User: Calendar approval card
    User->>UI: change time, Approve
    UI->>API: POST /threads/{id}/decisions
    API->>Agent: Command(resume=decisions), same thread_id
    Agent->>Google: create_calendar_event (edited args)
    Agent->>Google: create_email_draft (auto)
    Agent-->>API: PAUSED before send_email
    API-->>UI: Email approval card
```

Two different calls drive the conversation: one sends a **message**, the other sends a
**decision**. Both carry the same `thread_id`, which is how the API finds this particular
paused run among all others.

---

## 4. The human-in-the-loop mechanism

### 4.1 The policy

In [backend/agent.py](backend/agent.py):

```python
APPROVAL_POLICY = {
    "create_calendar_event": {
        "allowed_decisions": ["approve", "edit", "reject"],
        "description": "Please review the calendar event before it is created.",
    },
    "send_email": {
        "allowed_decisions": ["approve", "edit", "reject"],
        "description": "Please review the email before it is sent.",
    },
}
```

It is passed to the middleware:

```python
HumanInTheLoopMiddleware(interrupt_on=APPROVAL_POLICY)
```

Tools not listed run immediately. Listed tools trigger a LangGraph **interrupt** before execution.

### 4.2 What happens on pause

1. The model emits a tool call, e.g. `create_calendar_event(title=..., start=..., end=...)`.
2. The middleware sees the tool is in `interrupt_on` and raises an interrupt. In the default
   *batched* mode, a single interrupt lists every gated call the model made in that step:

   ```json
   {
     "action_requests": [
       {"name": "create_calendar_event", "args": {...}, "description": "Please review..."}
     ],
     "review_configs": [
       {"action_name": "create_calendar_event", "allowed_decisions": ["approve", "edit", "reject"]}
     ]
   }
   ```
3. The `SqliteSaver` checkpointer writes the full state (messages, pending tool call, interrupt)
   to `checkpoints.db` under the thread id. The run is **not** waiting in memory: it is parked in
   the database, so it survives an API restart.
4. `invoke()` returns. The API reads the state with `agent.get_state(config)`, turns each action
   request into a `PendingAction`, and returns `status: "awaiting_approval"`.

### 4.3 What happens on resume

`POST /threads/{id}/decisions` validates the decisions and translates them:

| UI decision | Sent to middleware | Effect |
|---|---|---|
| `{"type": "approve"}` | `{"type": "approve"}` | Tool runs with the proposed arguments. |
| `{"type": "edit", "args": {...}}` | `{"type": "edit", "edited_action": {"name": <pending tool>, "args": {**original, **changed}}}` | Tool runs with the merged arguments. The tool **name** always comes from the pending call, so an edit can't swap in a different tool. |
| `{"type": "reject", "message": "..."}` | `{"type": "reject", "message": "..."}` | Tool does not run; the model gets a rejection result and replies accordingly. |

The API then calls `agent.invoke(Command(resume={"decisions": decisions}), config)` on the same
thread id. LangGraph loads the checkpoint and continues from the exact point it stopped, which may
lead to the next pause (e.g. `send_email`).

### 4.4 Guard rails in the API

- A new message while a decision is pending → **409** (the run must be resolved first).
- A decision when nothing is pending → **409**.
- Number of decisions ≠ number of pending actions → **422**.
- A decision type not in `allowed_decisions` → **422**.

### 4.5 Why the prompt doesn't mention approvals

The system prompt only tells the model not to ask the user to *confirm* actions, because
"actions that need approval are reviewed by the user automatically". Which actions those are is
decided only by `APPROVAL_POLICY`. If the model were told the policy, nothing would stop it from
ignoring it; the middleware can't be ignored.

---

## 5. Tools reference

All dates are in `TIMEZONE`. Datetime arguments use `YYYY-MM-DDTHH:MM` (local) or a full ISO timestamp.

### `get_available_slots` (auto)

| Arg | Type | Example |
|---|---|---|
| `date` | `YYYY-MM-DD` | `2026-11-29` |
| `window_start` | `HH:MM` 24h | `15:00` |
| `window_end` | `HH:MM` 24h | `17:00` |
| `duration_minutes` | int, default 30 | `30` |

Calls `freebusy.query` on the primary calendar, then walks the window in 30-minute steps and
returns slots that don't overlap a busy block and aren't in the past.
Returns `{"date", "timezone", "busy": [...], "free_slots": [{"start", "end", "label"}]}`.

### `create_calendar_event` (approval required)

| Arg | Type | Notes |
|---|---|---|
| `title` | str | |
| `start`, `end` | datetime | `end` must be after `start` |
| `description` | str, optional | |
| `attendees` | list of emails, optional | Never guessed by the model |

Calls `events.insert` on the primary calendar with `sendUpdates="all"`, so **Google emails an
invitation to every attendee**. Returns the event id, times and the `htmlLink`.

### `create_email_draft` (auto)

| Arg | Type |
|---|---|
| `to_email` | str (never guessed) |
| `subject` | str |
| `body` | str (plain text) |

Calls `users.drafts.create`. Nothing is sent. Returns the `draft_id`.

### `send_email` (approval required)

| Arg | Type |
|---|---|
| `draft_id` | str (from `create_email_draft`) |
| `to_email`, `subject`, `body` | str |

First calls `users.drafts.update` with the given subject and body, then `users.drafts.send`.
Updating first guarantees that **what you approved (including your edits) is exactly what gets sent.**

---

## 6. REST API reference

Base URL: `http://localhost:8000`. Interactive docs: `http://localhost:8000/docs`.

| Method | Path | Body | Purpose |
|---|---|---|---|
| `POST` | `/threads` | none | Start a conversation. Returns `{"thread_id"}`. |
| `GET` | `/threads/{thread_id}` | none | Current state from the checkpointer. |
| `POST` | `/threads/{thread_id}/messages` | `{"text": "..."}` | Run the agent until it completes or pauses. |
| `POST` | `/threads/{thread_id}/decisions` | `{"decisions": [...]}` | Resume a paused run. One decision per pending action, same order. |

### Response: `ThreadState`

```json
{
  "thread_id": "3f2a9c1e...",
  "status": "awaiting_approval",
  "messages": [
    {"role": "user", "content": "Block 30 minutes tomorrow..."},
    {"role": "assistant", "content": "..."}
  ],
  "pending": [
    {
      "tool": "create_calendar_event",
      "args": {"title": "Planning", "start": "2026-11-29T15:00", "end": "2026-11-29T15:30",
               "description": "", "attendees": []},
      "description": "Please review the calendar event before it is created.",
      "allowed_decisions": ["approve", "edit", "reject"]
    }
  ]
}
```

`status` is `"completed"` when nothing is pending. `messages` contains only user messages and
assistant messages with text (tool calls and tool results are hidden).

### Decision bodies

```json
{"decisions": [{"type": "approve"}]}
{"decisions": [{"type": "edit", "args": {"start": "2026-11-29T16:00", "end": "2026-11-29T16:30"}}]}
{"decisions": [{"type": "reject", "message": "Not this week, please."}]}
```

For `edit`, send only the fields you changed; they are merged over the original arguments.

### Errors

| Code | When |
|---|---|
| 409 | Message sent while awaiting approval, or decision sent when nothing is pending |
| 422 | Wrong number of decisions, disallowed decision type, or invalid body |
| 502 | The agent run failed (LLM/network error); the detail contains the cause |

---

## 7. The Streamlit UI

- **Thread in the URL.** On first load the app calls `POST /threads` and stores the id in
  `?thread=...`. Refreshing the page reloads the same conversation, including a pending approval
  card. **New chat** clears the query string.
- **Calendar card.** Shows title, date, start and end time pickers (15-minute steps) and guests.
  If you change the date or time, the decision is sent as an `edit` with the new `start`/`end`;
  otherwise as `approve`.
- **Email card.** Shows the recipient (read-only), editable subject and message. Changed fields
  are sent as an `edit`.
- **Generic card.** Any other gated tool you add gets a JSON view with Approve/Reject.
- **Input lock.** The chat input is disabled while a decision is pending.
- **Batched decisions.** If the model made several gated calls in one step, one card per call is
  shown; decisions are collected and sent together, in order.

---

## 8. Google Cloud setup (step by step)

The app uses OAuth 2.0 for an **installed (desktop) application**: you sign in once in a browser,
and the app stores a refresh token in `token.json` that lets it act on your account.

> Google Cloud Console labels change from time to time. In recent versions, the OAuth settings live
> under **Google Auth Platform** (Branding, Audience, Data Access, Clients). In older versions the
> same settings are under **APIs & Services → OAuth consent screen** and **APIs & Services → Credentials**.

### 8.1 Create a Google Cloud project

1. Go to <https://console.cloud.google.com/> and sign in with the Google account whose calendar
   and Gmail the assistant will use (or any account; you'll add the target account as a test user).
2. Click the **project picker** at the top → **New Project**.
3. Name it, e.g. `hitl-meeting-assistant`. Leave organization/location as default → **Create**.
4. Make sure the new project is selected in the project picker before continuing.

### 8.2 Enable the APIs

1. Open **☰ menu → APIs & Services → Library**.
2. Search **Google Calendar API** → open it → **Enable**.
3. Go back to the Library, search **Gmail API** → open it → **Enable**.

Equivalent with the gcloud CLI:

```bash
gcloud config set project <PROJECT_ID>
gcloud services enable calendar-json.googleapis.com gmail.googleapis.com
```

If you skip this, tools fail with an error like *"Google Calendar API has not been used in
project ... or it is disabled"*.

### 8.3 Configure the OAuth consent screen (Branding)

1. Open **☰ menu → Google Auth Platform** (or **APIs & Services → OAuth consent screen**).
   If prompted, click **Get started**.
2. **App information**
   - *App name*: e.g. `Meeting Assistant` (this is shown on the consent screen)
   - *User support email*: your email
3. **Audience**: choose one
   - **External**: for a personal Gmail account. The app starts in *Testing* mode.
   - **Internal**: only available if your account belongs to a Google Workspace organization;
     only users in that organization can sign in.
4. **Contact information**: your email.
5. Accept the Google API Services User Data Policy → **Create**.

### 8.4 Audience and test users

With **External** + **Testing**, only listed test users can sign in.

1. Open **Google Auth Platform → Audience**.
2. Confirm *Publishing status* is **Testing**. Leave it there (see [8.9](#89-testing-vs-production)).
3. Under **Test users**, click **+ Add users**, enter the Gmail address you'll authorize with,
   and **Save**.

If you forget this step, sign-in fails with **"Error 403: access_denied … has not completed the
Google verification process"**.

### 8.5 Data access (scopes)

The app requests exactly three scopes, defined in
[backend/google_clients.py](backend/google_clients.py):

| Scope | Consent screen wording (approx.) | Used by | API calls |
|---|---|---|---|
| `https://www.googleapis.com/auth/calendar.freebusy` | See your availability in your calendars | `get_available_slots` | `freebusy.query` |
| `https://www.googleapis.com/auth/calendar.events` | View and edit events on all your calendars | `create_calendar_event` | `events.insert` |
| `https://www.googleapis.com/auth/gmail.compose` | Manage drafts and send emails | `create_email_draft`, `send_email` | `drafts.create`, `drafts.update`, `drafts.send` |

**Why these and not broader ones (least privilege):**

- `calendar.freebusy` reveals only *when* you're busy, not event titles or details.
- `calendar.events` allows creating events without granting access to calendar settings or
  sharing (which the full `calendar` scope would).
- `gmail.compose` covers creating, updating and sending drafts, but **cannot read your inbox**.
  `gmail.send` alone couldn't create drafts; `gmail.modify` or full `mail.google.com` would grant
  read access the app doesn't need.

To declare them on the consent screen:

1. Open **Google Auth Platform → Data Access** (or *Scopes* in the older consent screen wizard).
2. Click **Add or remove scopes**.
3. Either filter for each scope in the table and tick it, or paste all three into
   **Manually add scopes**:

   ```
   https://www.googleapis.com/auth/calendar.freebusy
   https://www.googleapis.com/auth/calendar.events
   https://www.googleapis.com/auth/gmail.compose
   ```
   → **Add to table** → **Update**.
4. **Save**. The Calendar scopes appear under *sensitive scopes* and `gmail.compose` under
   *restricted scopes*. That's expected and fine in Testing mode.

> Declaring scopes here documents what the app needs and is required for verification. In Testing
> mode the scopes are actually requested at runtime by `scripts/google_auth.py`, so a scope missing
> from this page doesn't block testing, but keep the two lists in sync.

### 8.6 Create the OAuth client (credentials.json)

1. Open **Google Auth Platform → Clients** (or **APIs & Services → Credentials → + Create
   credentials → OAuth client ID**).
2. Click **+ Create client**.
3. *Application type*: **Desktop app**. (Not *Web application*: the desktop type allows the
   loopback redirect `http://localhost:<random port>` the auth script uses. A web client fails
   with `redirect_uri_mismatch`.)
4. *Name*: e.g. `meeting-assistant-desktop` → **Create**.
5. In the dialog, click **Download JSON**. Newer consoles show the client secret only at creation
   time, so download it now. If you missed it, create a new client.
6. Rename the file to `credentials.json` and move it to the **project root** (next to
   `requirements.txt`). Its content looks like:

   ```json
   {
     "installed": {
       "client_id": "1234567890-abc.apps.googleusercontent.com",
       "project_id": "hitl-meeting-assistant",
       "auth_uri": "https://accounts.google.com/o/oauth2/auth",
       "token_uri": "https://oauth2.googleapis.com/token",
       "client_secret": "GOCSPX-...",
       "redirect_uris": ["http://localhost"]
     }
   }
   ```

   The top-level key must be `"installed"`. If it is `"web"`, you created the wrong client type.

To use a different file name or location, set `GOOGLE_CREDENTIALS_FILE` in `.env`
(relative to the project root).

### 8.7 Authorize your account (token.json)

With the venv active, from the project root:

```bash
python -m scripts.google_auth
```

What happens:

1. The script starts a temporary local web server on a random free port and opens your browser at
   Google's consent page, requesting the three scopes with `access_type=offline` (so Google issues
   a **refresh token**) and `prompt=consent` (so a fresh refresh token is issued every run).
2. Choose the test-user account.
3. You'll see **"Google hasn't verified this app"**. This is expected for an app in Testing.
   Click **Continue** (in some versions: **Advanced → Go to Meeting Assistant (unsafe)**).
4. On the permissions page, **tick every checkbox**. Google lets users grant scopes partially;
   the app needs all three.
5. Google redirects to the local server; the browser says the flow is complete and you can close it.
6. The script writes `token.json`, lists the granted scopes, warns if any are missing, and runs a
   test `freebusy.query` for today:

   ```
   Saved token.json
   Granted scopes:
     - https://www.googleapis.com/auth/calendar.events
     - https://www.googleapis.com/auth/calendar.freebusy
     - https://www.googleapis.com/auth/gmail.compose

   Calendar check OK: 2 busy block(s) today (Asia/Kolkata).
     - 10:00 to 10:30
     - 14:00 to 15:00
   ```

> Running on a remote machine without a browser? Run the script on your local machine and copy
> `token.json` to the server, or use SSH port forwarding for the printed localhost port.

### 8.8 How the token is used at runtime

`load_credentials()` in [backend/google_clients.py](backend/google_clients.py) runs on every tool call:

1. Reads `token.json` (access token, refresh token, client id/secret, scopes, expiry).
2. If the access token has expired (they last about an hour) and a refresh token exists, it
   refreshes silently and writes the new token back to `token.json`.
3. If the refresh token itself is invalid or revoked, it raises *"Google token is invalid or
   revoked. Run `python -m scripts.google_auth` again."*

### 8.9 Testing vs production

| | Testing (External) | In production (External) | Internal (Workspace) |
|---|---|---|---|
| Who can sign in | Listed test users (max 100) | Anyone | Users in your org |
| Refresh token lifetime | **~7 days** | Long-lived | Long-lived |
| Verification required | No | Yes: sensitive scopes need verification; `gmail.compose` (restricted) also needs a security assessment | No |
| "Unverified app" warning | Yes | No (after verification) | No |

For personal use, stay in **Testing** and re-run `python -m scripts.google_auth` about once a week.
If you have Google Workspace, an **Internal** app avoids the weekly expiry.

### 8.10 Changing scopes

If you edit `SCOPES` in `backend/google_clients.py`:

1. Update **Data Access** in the console to match.
2. Delete `token.json` and re-run `python -m scripts.google_auth`. An old token keeps the old
   scopes and calls will fail with `insufficientPermissions`.

### 8.11 Revoking access

- **From your Google account:** <https://myaccount.google.com/permissions> → find the app →
  **Remove access**. Then delete `token.json`.
- **Rotate the client secret:** Google Auth Platform → Clients → your client → reset or add a
  secret, download a new `credentials.json`, delete `token.json`, re-authorize.

---

## 9. Configuration reference

All settings are read from `.env` in the project root by [backend/config.py](backend/config.py).
Unknown keys are ignored.

| Variable | Default | Notes |
|---|---|---|
| `OPENROUTER_API_KEY` | `""` | Required. From <https://openrouter.ai/keys>. |
| `MODEL` | `deepseek/deepseek-v4.1-flash` | Any OpenRouter model id that supports **tool calling**. Temperature is fixed at 0. |
| `MAX_TOKENS` | `4096` | Per reply, including hidden reasoning. Without it, OpenRouter reserves credit for the model's maximum output. |
| `TIMEZONE` | `Asia/Kolkata` | IANA name. Used for the system prompt's "now", tool argument parsing and Google API calls. |
| `GOOGLE_CREDENTIALS_FILE` | `credentials.json` | Relative to project root. |
| `GOOGLE_TOKEN_FILE` | `token.json` | Relative to project root. |
| `API_URL` | `http://localhost:8000` | Used by the **frontend**, which reads it from the shell environment (`os.getenv`), not from `.env`. |

The LLM is called through OpenRouter's OpenAI-compatible endpoint (`https://openrouter.ai/api/v1`)
using `langchain-openai`'s `ChatOpenAI`.

---

## 10. Persistence and state

- **Where:** `checkpoints.db` in the project root (SQLite in WAL mode, hence the `-shm` and `-wal` files).
- **What:** LangGraph saves a checkpoint after every step of every run: the full message list
  (including tool calls and results) and any pending interrupt, keyed by `thread_id`.
- **Why it matters for HITL:** the paused run lives in the database, not in process memory, so
  approvals can arrive minutes or hours later, after a page refresh or an API restart.
- **Inspect:** `python -m scripts.inspect_db` lists threads and whether each is waiting for a human;
  `python -m scripts.inspect_db <thread_id>` prints the saved conversation and the raw interrupt payload.
- **Reset:** stop the API and delete `checkpoints.db*`.

The database grows with use; it isn't pruned automatically.

---

## 11. Security notes

- **Secrets.** `.env` (OpenRouter key), `credentials.json` (OAuth client secret) and `token.json`
  (a refresh token that can create events and send email **as you**) are git-ignored. Never commit
  or share them. Treat `token.json` like a password.
- **Least privilege.** The app can't read your inbox or event details (see [8.5](#85-data-access-scopes)).
- **Irreversible actions are gated in code.** Event creation (which emails invitations to guests)
  and email sending always require a human decision, regardless of what the model is told or decides.
- **Edits can't change the tool.** An `edit` decision only changes arguments; the tool name comes
  from the pending call.
- **No guessed contacts.** The system prompt and the argument descriptions instruct the model to ask
  for email addresses rather than invent them. The approval cards show the recipient so you can catch mistakes.
- **No authentication on the API.** The FastAPI service has no auth and is meant for `localhost`.
  Don't expose it on a network: anyone who can reach it could act on your Google account.
- **Prompt injection.** Tool results come from your own calendar. Free/busy data contains no event
  text, which limits exposure, but keep this in mind if you add tools that read email or event content.

---

## 12. Extending the application

### Add a tool

1. In `backend/tools.py`, define a Pydantic args model and a `@tool(args_schema=...)` function.
   Return a JSON string; on failure return `_error("tool_name", exc)`.
2. Add it to `ALL_TOOLS`.
3. If it needs a new Google permission, add the scope to `SCOPES`, update **Data Access** in the
   console, delete `token.json` and re-authorize ([8.10](#810-changing-scopes)).

### Gate a tool behind approval

Add an entry to `APPROVAL_POLICY` in `backend/agent.py`:

```python
"delete_calendar_event": {
    "allowed_decisions": ["approve", "reject"],   # no "edit" for this one
    "description": "Please confirm the event deletion.",
},
```

No UI change is required: unknown gated tools are shown with the **generic card**. For a custom
card, add a function to `CARDS` in `frontend/app.py`.

### Switch the LLM

Change `MODEL` in `.env` to another OpenRouter model that supports tool calling, and restart the API.
To use a provider directly, replace the `ChatOpenAI(...)` construction in `get_agent()`.

---

## 13. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `credentials.json not found` | OAuth client not downloaded/placed | [8.6](#86-create-the-oauth-client-credentialsjson) |
| `token.json not found` | Not authorized yet | `python -m scripts.google_auth` |
| `Error 403: access_denied` at sign-in | Account isn't a test user | [8.4](#84-audience-and-test-users) |
| `redirect_uri_mismatch` | Client type is *Web application* | Create a **Desktop app** client |
| `WARNING: these scopes were not granted` | A checkbox was left unticked | Re-run auth, tick all |
| `invalid_grant` / "token is invalid or revoked" | Refresh token expired (Testing: ~7 days) or access removed | Re-run auth |
| `insufficientPermissions` (403) | Token has old scopes | Delete `token.json`, re-run auth |
| `... API has not been used in project ... or it is disabled` | API not enabled | [8.2](#82-enable-the-apis) |
| UI: `Can't reach the API at ...` | API not running / wrong `API_URL` | Start uvicorn; export `API_URL` |
| UI: `502: Agent run failed: ...` | OpenRouter error: bad key, no credit, model without tool calling, rate limit | Check the detail and the API log |
| UI times out | A run took over 180 s | Try a faster model; check the API log |
| Wrong day for "tomorrow" | `TIMEZONE` doesn't match your location | Fix `TIMEZONE` in `.env`, restart API |

---

## 14. Known limitations

- **Single user.** One `token.json` per deployment; every conversation acts on the same Google account.
- **Primary calendar only.** Availability and event creation use `calendarId="primary"`.
- **Plain-text email only.** No HTML, attachments, CC or BCC.
- **"IST" labels.** Slot labels in `tools.py` and the time pickers in the UI say "IST" regardless
  of `TIMEZONE`. The actual times follow `TIMEZONE`; only the label is fixed.
- **Recipient isn't editable on the email card.** Reject and tell the agent the right address instead.
- **No automated tests.** All tools hit live Google APIs; see the README's testing section for
  the manual test plan.
