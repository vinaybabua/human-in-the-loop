"""Readable one-line logs: the 'behind the scenes' view shown in the terminal during the demo."""

import logging

from langgraph.config import get_config

log = logging.getLogger("hitl")

if not log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s  %(message)s", datefmt="%H:%M:%S"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False


def current_thread_id() -> str:
    """thread_id of the agent run we're inside, or '-' when called outside the agent."""
    try:
        return get_config().get("configurable", {}).get("thread_id", "-")
    except RuntimeError:
        return "-"


def tlog(message: str, thread_id: str | None = None) -> None:
    """Log a line prefixed with the (short) thread id."""
    tid = thread_id or current_thread_id()
    log.info(f"[thread {tid[:8]}] {message}")
