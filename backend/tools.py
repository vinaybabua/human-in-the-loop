"""The agent's four tools, backed by the real Google Calendar and Gmail APIs.

Approval policy (enforced later by the middleware, not here):
    get_available_slots    auto
    create_calendar_event  needs human approval
    create_email_draft     auto (a draft is reversible)
    send_email             needs human approval

All dates/times are in settings.timezone (IST). Tools return JSON strings so the
LLM and the UI can read them; Google errors are returned as {"error": ...}
instead of crashing the run, so the agent can explain what went wrong.
"""

import base64
import json
from datetime import datetime, timedelta
from email.message import EmailMessage

from googleapiclient.errors import HttpError
from langchain_core.tools import tool
from pydantic import BaseModel, Field

from backend.config import settings
from backend.google_clients import calendar_service, gmail_service
from backend.log import tlog

import json
import time
from functools import lru_cache

from backend.google_clients import people_service

from googleapiclient.discovery import build
from pydantic import BaseModel, Field

SLOT_STEP_MINUTES = 30


# ---------- helpers ----------

def _to_local(value: str) -> datetime:
    """Parse 'YYYY-MM-DDTHH:MM' (assumed IST) or a full ISO timestamp into an IST datetime."""
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=settings.tz)
    return dt.astimezone(settings.tz)


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M")


def _label(start: datetime, end: datetime) -> str:
    return f"{start:%a %d %b}, {start:%I:%M %p} - {end:%I:%M %p} IST".replace(" 0", " ")


def _raw_message(to_email: str, subject: str, body: str) -> str:
    msg = EmailMessage()
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.set_content(body)
    return base64.urlsafe_b64encode(msg.as_bytes()).decode()


def _error(tool_name: str, exc: Exception) -> str:
    detail = exc.reason if isinstance(exc, HttpError) else str(exc)
    tlog(f"{tool_name} FAILED: {detail}")
    return json.dumps({"error": f"{tool_name} failed: {detail}"})

#----------- Search Contacts------------------

@lru_cache(maxsize=1)
def _warm_up_contacts() -> None:
    """Google recommends an empty query before searching, to refresh its cache.
    Runs once per process."""
    service = people_service()
    service.people().searchContacts(query="", readMask="names,emailAddresses").execute()
    service.otherContacts().search(query="", readMask="names,emailAddresses").execute()
    time.sleep(2)


class ContactArgs(BaseModel):
    name: str = Field(description="Name or start of a name to look up, e.g. 'Saraswathi'.")


@tool(args_schema=ContactArgs)
def search_contacts(name: str) -> str:
    """Find a person's email address by name in the user's saved and 'other'
    Google contacts. Use this before drafting an email or inviting someone when
    only their name is known. If several people match, ask the user which one.
    Never guess an email address. Read-only."""
    tlog(f"tool call: search_contacts (auto) {name!r}")
    try:
        query = name.strip()
        if not query:
            return json.dumps({"query": name, "matches": []})

        _warm_up_contacts()
        service = people_service()
        params = {"query": query, "readMask": "names,emailAddresses", "pageSize": 10}

        responses = [
            ("saved", service.people().searchContacts(**params).execute()),
            ("other", service.otherContacts().search(**params).execute()),
        ]
        print("Email Contacts: ",responses)
        matches, seen = [], set()
        for source, response in responses:
            for item in response.get("results", []):
                person = item.get("person", {})
                names = person.get("names", [])
                display = names[0].get("displayName", "") if names else ""
                for entry in person.get("emailAddresses", []):
                    email = entry.get("value", "")
                    if email and email.lower() not in seen:
                        seen.add(email.lower())
                        matches.append({"name": display, "email": email, "source": source})

        tlog(f"search_contacts -> {len(matches)} match(es)")
        return json.dumps({"query": query, "matches": matches})
    except Exception as exc:  # noqa: BLE001 - report any failure back to the agent
        return _error("search_contacts", exc)

# ---------- 1. availability (auto) ----------

class SlotsArgs(BaseModel):
    date: str = Field(description="Day to check, format YYYY-MM-DD (IST).")
    window_start: str = Field(description="Start of the window, 24h HH:MM, e.g. '15:00'.")
    window_end: str = Field(description="End of the window, 24h HH:MM, e.g. '17:00'.")
    duration_minutes: int = Field(default=30, description="Meeting length in minutes.")


@tool(args_schema=SlotsArgs)
def get_available_slots(date: str, window_start: str, window_end: str,
                        duration_minutes: int = 30) -> str:
    """Check the user's Google Calendar and list free slots of the given length
    inside a time window on one day. Read-only."""
    tlog(f"tool call: get_available_slots (auto) {date} {window_start}-{window_end}, "
         f"{duration_minutes} min")
    try:
        start = _to_local(f"{date}T{window_start}")
        end = _to_local(f"{date}T{window_end}")

        result = calendar_service().freebusy().query(body={
            "timeMin": start.isoformat(),
            "timeMax": end.isoformat(),
            "timeZone": settings.timezone,
            "items": [{"id": "primary"}],
        }).execute()
        busy = [(_to_local(b["start"]), _to_local(b["end"]))
                for b in result["calendars"]["primary"]["busy"]]

        now = datetime.now(settings.tz)
        duration = timedelta(minutes=duration_minutes)
        slots, cursor = [], start
        while cursor + duration <= end:
            slot_end = cursor + duration
            overlaps = any(b_start < slot_end and cursor < b_end for b_start, b_end in busy)
            if not overlaps and cursor >= now:
                slots.append({"start": _fmt(cursor), "end": _fmt(slot_end),
                              "label": _label(cursor, slot_end)})
            cursor += timedelta(minutes=SLOT_STEP_MINUTES)

        tlog(f"get_available_slots -> {len(slots)} free slot(s), {len(busy)} busy block(s)")
        return json.dumps({
            "date": date,
            "timezone": settings.timezone,
            "busy": [{"start": _fmt(s), "end": _fmt(e)} for s, e in busy],
            "free_slots": slots,
        })
    except Exception as exc:  # noqa: BLE001 - report any failure back to the agent
        return _error("get_available_slots", exc)


# ---------- 2. create event (needs approval) ----------

class EventArgs(BaseModel):
    title: str = Field(description="Event title, e.g. 'Business proposal discussion with Emily'.")
    start: str = Field(description="Start, format YYYY-MM-DDTHH:MM in IST.")
    end: str = Field(description="End, format YYYY-MM-DDTHH:MM in IST.")
    description: str = Field(default="", description="Optional event description.")
    attendees: list[str] = Field(
        default_factory=list,
        description="Guest email addresses exactly as the user provided them. "
                    "Never guess; ask the user if you don't have them.",
    )


@tool(args_schema=EventArgs)
def create_calendar_event(title: str, start: str, end: str, description: str = "",
                          attendees: list[str] | None = None) -> str:
    """Create an event in the user's primary Google Calendar and invite the given
    guests. Google emails each guest a calendar invitation."""
    attendees = attendees or []
    tlog(f"tool executing: create_calendar_event '{title}' {start} -> {end}, "
         f"guests={attendees or 'none'}")
    try:
        start_dt, end_dt = _to_local(start), _to_local(end)
        if end_dt <= start_dt:
            raise ValueError("end must be after start")

        event = calendar_service().events().insert(
            calendarId="primary",
            sendUpdates="all",  # Google sends the invitation email to every guest
            body={
                "summary": title,
                "description": description,
                "start": {"dateTime": start_dt.isoformat(), "timeZone": settings.timezone},
                "end": {"dateTime": end_dt.isoformat(), "timeZone": settings.timezone},
                "attendees": [{"email": email} for email in attendees],
            },
        ).execute()

        tlog(f"event created: {event.get('htmlLink')}"
             + (f" (invitation sent to {', '.join(attendees)})" if attendees else ""))
        return json.dumps({
            "event_id": event["id"],
            "title": title,
            "start": _fmt(start_dt),
            "end": _fmt(end_dt),
            "when": _label(start_dt, end_dt),
            "attendees": attendees,
            "link": event.get("htmlLink"),
        })
    except Exception as exc:  # noqa: BLE001
        return _error("create_calendar_event", exc)


# ---------- 3. create draft (auto) ----------

class DraftArgs(BaseModel):
    to_email: str = Field(description="Recipient email address exactly as the user provided it. "
                                      "Never guess; ask the user if you don't have it.")
    subject: str = Field(description="Email subject.")
    body: str = Field(description="Plain-text email body.")


@tool(args_schema=DraftArgs)
def create_email_draft(to_email: str, subject: str, body: str) -> str:
    """Create a draft email in the user's Gmail. Nothing is sent."""
    tlog(f"tool call: create_email_draft (auto) to={to_email} subject='{subject}'")
    try:
        draft = gmail_service().users().drafts().create(userId="me", body={
            "message": {"raw": _raw_message(to_email, subject, body)},
        }).execute()

        tlog(f"draft created: id={draft['id']}")
        return json.dumps({"draft_id": draft["id"], "to_email": to_email,
                           "subject": subject, "body": body})
    except Exception as exc:  # noqa: BLE001
        return _error("create_email_draft", exc)


# ---------- 4. send email (needs approval) ----------

class SendArgs(BaseModel):
    draft_id: str = Field(description="Id returned by create_email_draft.")
    to_email: str = Field(description="Recipient email, same as in the draft.")
    subject: str = Field(description="Final email subject.")
    body: str = Field(description="Final plain-text email body.")


@tool(args_schema=SendArgs)
def send_email(draft_id: str, to_email: str, subject: str, body: str) -> str:
    """Send a Gmail draft. The draft is first updated with the given subject and
    body, so the final subject and body are exactly what gets sent."""
    tlog(f"tool executing: send_email draft={draft_id} to={to_email} subject='{subject}'")
    try:
        drafts = gmail_service().users().drafts()
        drafts.update(userId="me", id=draft_id, body={
            "id": draft_id,
            "message": {"raw": _raw_message(to_email, subject, body)},
        }).execute()
        sent = drafts.send(userId="me", body={"id": draft_id}).execute()

        tlog(f"email sent: message id={sent['id']}")
        return json.dumps({"sent": True, "message_id": sent["id"], "to_email": to_email,
                           "subject": subject, "sent_folder": "https://mail.google.com/mail/u/0/#sent"})
    except Exception as exc:  # noqa: BLE001
        return _error("send_email", exc)


ALL_TOOLS = [get_available_slots, create_calendar_event, create_email_draft, send_email, search_contacts]
