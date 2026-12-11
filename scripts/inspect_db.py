"""Show what the LangGraph checkpointer has saved in checkpoints.db, in readable form.

The `checkpoint` and `writes.value` columns are binary (msgpack), so plain SQL can't
show their content. This script reads them through LangGraph's own SqliteSaver.

Run from the project root:
    python -m scripts.inspect_db               # list all threads and their status
    python -m scripts.inspect_db <thread_id>   # saved state of one thread
"""

import json
import sqlite3
import sys

from langgraph.checkpoint.sqlite import SqliteSaver

from backend.agent import CHECKPOINT_DB


def short(text, n=110) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def pending_interrupts(saver: SqliteSaver, thread_id: str) -> list:
    """Interrupt payloads still waiting for a human decision on this thread."""
    tup = saver.get_tuple({"configurable": {"thread_id": thread_id}})
    if tup is None:
        return []
    writes = tup.pending_writes or []
    if any(channel == "__resume__" for _, channel, _ in writes):
        return []
    found = []
    for _, channel, value in writes:
        if channel == "__interrupt__":
            items = value if isinstance(value, (list, tuple)) else [value]
            found.extend(getattr(item, "value", item) for item in items)
    return found


def list_threads(conn: sqlite3.Connection, saver: SqliteSaver) -> None:
    rows = conn.execute(
        "SELECT thread_id, COUNT(*) FROM checkpoints GROUP BY thread_id ORDER BY MAX(rowid) DESC"
    ).fetchall()
    if not rows:
        print("No threads saved yet.")
        return
    print(f"{'THREAD ID':34} {'CHECKPOINTS':>11}  STATUS")
    for thread_id, count in rows:
        status = "⏸ WAITING FOR HUMAN" if pending_interrupts(saver, thread_id) else "completed"
        print(f"{thread_id:34} {count:>11}  {status}")


def show_thread(saver: SqliteSaver, thread_id: str) -> None:
    tup = saver.get_tuple({"configurable": {"thread_id": thread_id}})
    if tup is None:
        print(f"No saved state for thread {thread_id}")
        return

    print(f"THREAD ID      : {thread_id}")
    print(f"LATEST CHECKPOINT: {tup.config['configurable']['checkpoint_id']} "
          f"(step {tup.metadata.get('step')})")

    print("\nSAVED CONVERSATION (state['messages']):")
    for m in tup.checkpoint["channel_values"].get("messages", []):
        role = m.type.upper()
        if getattr(m, "tool_calls", None):
            for tc in m.tool_calls:
                print(f"  {role:6} → tool call {tc['name']}({short(json.dumps(tc['args']), 90)})")
        elif m.content:
            label = f"TOOL:{m.name}" if role == "TOOL" else role
            print(f"  {label:6} {short(m.content)}")

    waiting = pending_interrupts(saver, thread_id)
    print("\nSTATUS:", "⏸ WAITING FOR HUMAN REVIEW" if waiting else "completed")
    for payload in waiting:
        print("\nINTERRUPT PAYLOAD (what the approval card is built from):")
        print(json.dumps(payload, indent=2, default=str))


def main() -> None:
    conn = sqlite3.connect(CHECKPOINT_DB, check_same_thread=False)
    saver = SqliteSaver(conn)
    if len(sys.argv) > 1:
        show_thread(saver, sys.argv[1])
    else:
        list_threads(conn, saver)


if __name__ == "__main__":
    main()
