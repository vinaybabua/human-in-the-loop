"""Meeting Assistant: Streamlit chat UI.

Run:  streamlit run frontend/app.py   (with the API already running)

The conversation's thread_id lives in the URL (?thread=...), so a page refresh
reloads the same conversation (including a pending approval) from the API.
"""

import hashlib
import json
from datetime import datetime, timedelta

import streamlit as st

import api

st.set_page_config(page_title="Personal Assistant", page_icon="📅", layout="centered")


# ---------- conversation state ----------

def current_state() -> dict:
    """Load this conversation from the API, creating a new one if needed."""
    thread_id = st.query_params.get("thread")
    if not thread_id:
        thread_id = api.create_thread()["thread_id"]
        st.query_params["thread"] = thread_id
    return api.get_thread(thread_id)


def new_conversation() -> None:
    st.query_params.clear()


# ---------- header ----------

title_col, button_col = st.columns([4, 1], vertical_alignment="bottom")
with title_col:
    st.title("📅 Personal Assistant")
    st.caption("Connected to your Google Calendar and Gmail")
with button_col:
    st.button("New chat", on_click=new_conversation, width="stretch")

try:
    state = current_state()
except api.ApiError as exc:
    st.error(str(exc))
    st.stop()

thread_id = state["thread_id"]


# ---------- messages ----------

if not state["messages"]:
    with st.chat_message("assistant"):
        st.markdown(
            "Hi! I can check your availability, block time in your calendar and "
            "email people about it. What would you like to schedule?"
        )

for msg in state["messages"]:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])


# ---------- approval cards ----------
# Each card returns a decision for one pending tool call:
#   {"type": "approve"} | {"type": "edit", "args": {...changed fields...}} | {"type": "reject"}
# If the human changed a field before approving, it's sent as an "edit".

def _card_key(index: int, item: dict) -> str:
    # New key whenever the pending call changes, so the inputs reset to the new values.
    digest = hashlib.md5(json.dumps(item["args"], sort_keys=True).encode()).hexdigest()[:8]
    return f"{thread_id}-{index}-{item['tool']}-{digest}"


def _header(icon: str, title: str) -> None:
    left, right = st.columns([4, 1], vertical_alignment="center")
    left.markdown(f"#### {icon} {title}")
    with right:
        st.badge("Pending", color="orange")


def calendar_card(index: int, item: dict) -> dict | None:
    args = item["args"]
    start = datetime.fromisoformat(args["start"]).replace(tzinfo=None)
    end = datetime.fromisoformat(args["end"]).replace(tzinfo=None)

    with st.form(_card_key(index, item), border=True):
        _header("📅", "Calendar approval")
        st.caption("Proposed calendar event")
        st.markdown(f"**{args.get('title', 'Meeting')}**")

        day = st.date_input("Date", value=start.date(), format="DD/MM/YYYY")
        c1, c2 = st.columns(2)
        new_start = c1.time_input("Start (IST)", value=start.time(), step=timedelta(minutes=15))
        new_end = c2.time_input("End (IST)", value=end.time(), step=timedelta(minutes=15))
        guests = args.get("attendees") or []
        if guests:
            st.markdown(f"**Guests:** {', '.join(guests)}")
            st.caption("Google will email each guest a calendar invitation.")
        else:
            st.caption("No guests. Only your calendar is updated.")

        b1, b2 = st.columns(2)
        approve = b1.form_submit_button("Approve & create event", type="primary", width="stretch")
        reject = b2.form_submit_button("Reject", width="stretch")

    if reject:
        return {"type": "reject"}
    if approve:
        s = datetime.combine(day, new_start)
        e = datetime.combine(day, new_end)
        if e <= s:
            st.error("End time must be after the start time.")
            return None
        if (s, e) == (start, end):
            return {"type": "approve"}
        return {"type": "edit", "args": {"start": s.strftime("%Y-%m-%dT%H:%M"),
                                         "end": e.strftime("%Y-%m-%dT%H:%M")}}
    return None


def email_card(index: int, item: dict) -> dict | None:
    args = item["args"]
    with st.form(_card_key(index, item), border=True):
        _header("✉️", "Email approval")
        st.markdown(f"**To:** {args.get('to_email', '')}")
        subject = st.text_input("Subject", value=args.get("subject", ""))
        body = st.text_area("Message", value=args.get("body", ""), height=220)

        b1, b2 = st.columns(2)
        approve = b1.form_submit_button("Approve & send", type="primary", width="stretch")
        reject = b2.form_submit_button("Reject", width="stretch")

    if reject:
        return {"type": "reject"}
    if approve:
        changed = {k: v for k, v in {"subject": subject, "body": body}.items() if v != args.get(k)}
        return {"type": "edit", "args": changed} if changed else {"type": "approve"}
    return None


def generic_card(index: int, item: dict) -> dict | None:
    with st.form(_card_key(index, item), border=True):
        _header("⚙️", f"Approve {item['tool']}?")
        st.json(item["args"])
        b1, b2 = st.columns(2)
        approve = b1.form_submit_button("Approve", type="primary", width="stretch")
        reject = b2.form_submit_button("Reject", width="stretch")
    return {"type": "approve"} if approve else {"type": "reject"} if reject else None


CARDS = {"create_calendar_event": calendar_card, "send_email": email_card}
WORKING = {"create_calendar_event": "Creating the event…", "send_email": "Sending the email…"}

awaiting = state["status"] == "awaiting_approval"
if awaiting:
    pending = state["pending"]
    # Decisions are collected per card and sent together, in order (usually just one card).
    store_key = f"decisions-{thread_id}-{len(state['messages'])}"
    decided = st.session_state.setdefault(store_key, {})

    with st.chat_message("assistant"):
        for i, item in enumerate(pending):
            if i in decided:
                st.caption(f"Decision recorded for {item['tool']}.")
                continue
            decision = CARDS.get(item["tool"], generic_card)(i, item)
            if decision:
                decided[i] = decision

        if len(decided) == len(pending):
            label = WORKING.get(pending[0]["tool"], "Working on it…")
            if all(d["type"] == "reject" for d in decided.values()):
                label = "Letting the assistant know…"
            with st.spinner(label):
                try:
                    api.send_decisions(thread_id, [decided[i] for i in range(len(pending))])
                except api.ApiError as exc:
                    st.error(str(exc))
                    st.session_state.pop(store_key, None)
                    st.stop()
            st.session_state.pop(store_key, None)
            st.rerun()


# ---------- input ----------

prompt = st.chat_input(
    "Waiting for your approval above…" if awaiting else "Ask me to schedule a meeting…",
    disabled=awaiting,
)

if prompt:
    with st.chat_message("user"):
        st.markdown(prompt)
    with st.chat_message("assistant"):
        with st.spinner("Working on it…"):
            try:
                api.send_message(thread_id, prompt)
            except api.ApiError as exc:
                st.error(str(exc))
                st.stop()
    st.rerun()
