"""The meeting assistant agent: LLM + 4 Google tools + human approval gate + SQLite checkpointer.

How the pause works (narration):
  * HumanInTheLoopMiddleware checks every tool call the LLM makes.
  * create_calendar_event and send_email are in `interrupt_on`, so the run PAUSES before
    they execute (LangGraph interrupt). The other two tools run immediately.
  * The SqliteSaver checkpointer saves the paused run under the conversation's thread_id.
  * The API later continues that run with Command(resume={"decisions": [...]}) on the
    same thread_id (see backend/main.py).
"""

import sqlite3
from datetime import datetime
from functools import lru_cache

from langchain.agents import create_agent
from langchain.agents.middleware import HumanInTheLoopMiddleware, dynamic_prompt
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.sqlite import SqliteSaver

from backend.config import ROOT, settings
from backend.tools import ALL_TOOLS

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
CHECKPOINT_DB = ROOT / "checkpoints.db"

# Tools that must not run without a human decision, and what the human may do.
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

# Deliberately general: no step-by-step workflow. The model plans from the user's request
# and the tool descriptions. Which actions need a human is NOT in the prompt: it is
# enforced in code by APPROVAL_POLICY, so it holds whatever the model decides.
SYSTEM_PROMPT = """You are a personal assistant with access to the user's Google Calendar and Gmail through tools.

Current date and time: {now} ({tz}). Interpret all dates and times in this time zone.

Guidelines:
- Never guess or invent contact details such as email addresses. If you need one, ask the user.
- Ask a question only when information is missing or ambiguous. Don't ask the user to
  confirm an action you have decided to take: actions that need approval are
  reviewed by the user automatically before they run.
- Treat tool results as the source of truth. The user may have changed or rejected an
  action during review; follow what actually happened.
- Do not claim an action succeeded unless a tool result confirms it.
- Keep replies short.
"""


@dynamic_prompt
def system_prompt_with_today(request) -> str:
    """Builds the system prompt on every model call so 'today'/'tomorrow' are always correct."""
    now = datetime.now(settings.tz)
    return SYSTEM_PROMPT.format(now=now.strftime("%A %d %B %Y, %H:%M"), tz=settings.timezone)


@lru_cache(maxsize=1)
def get_agent():
    """Build the agent once per process."""
    llm = ChatOpenAI(
        model=settings.model,
        api_key=settings.openrouter_api_key,
        base_url=OPENROUTER_BASE_URL,
        temperature=0,
        max_tokens=settings.max_tokens,
    )

    # check_same_thread=False is safe: SqliteSaver serialises access with its own lock.
    checkpointer = SqliteSaver(sqlite3.connect(CHECKPOINT_DB, check_same_thread=False))

    return create_agent(
        model=llm,
        tools=ALL_TOOLS,
        middleware=[
            system_prompt_with_today,
            HumanInTheLoopMiddleware(interrupt_on=APPROVAL_POLICY),  # batched mode (default)
        ],
        checkpointer=checkpointer,
    )
