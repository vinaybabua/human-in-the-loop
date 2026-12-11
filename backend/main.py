"""FastAPI service: the only thing the Streamlit app talks to.

Flow:
  POST /threads                      -> new conversation (thread_id)
  POST /threads/{id}/messages        -> run the agent until it finishes OR pauses for approval
  GET  /threads/{id}                 -> current messages / pending approval (from the checkpointer)
  POST /threads/{id}/decisions       -> send the human's decision back to the PAUSED run
                                        (Command(resume=...) on the same thread_id)

Run:  python -m uvicorn backend.main:app   (python -m guarantees the venv's uvicorn is used)
"""

import json
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.types import Command

from backend.agent import get_agent
from backend.log import tlog
from backend.schemas import (
    ChatMessage,
    Decisions,
    PendingAction,
    ThreadCreated,
    ThreadState,
    UserMessage,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_agent()  # build once at startup so config errors show immediately
    yield


app = FastAPI(title="HITL Meeting Assistant", lifespan=lifespan)


# ---------- helpers ----------

def _config(thread_id: str) -> dict:
    # The thread_id is the key the checkpointer uses to save and find this conversation's run.
    return {"configurable": {"thread_id": thread_id}}


def _text(content) -> str:
    if isinstance(content, str):
        return content
    return "".join(p.get("text", "") for p in content if isinstance(p, dict))


def _read_state(thread_id: str) -> ThreadState:
    """Read the saved state of a thread from the checkpointer."""
    snapshot = get_agent().get_state(_config(thread_id))

    messages = []
    for m in snapshot.values.get("messages", []) if snapshot.values else []:
        if isinstance(m, HumanMessage):
            messages.append(ChatMessage(role="user", content=_text(m.content)))
        elif isinstance(m, AIMessage) and _text(m.content).strip():
            messages.append(ChatMessage(role="assistant", content=_text(m.content)))

    # Batched HITL mode: one interrupt whose value lists every gated tool call.
    pending = []
    for intr in snapshot.interrupts:
        request = intr.value
        allowed = {c["action_name"]: c["allowed_decisions"] for c in request["review_configs"]}
        for action in request["action_requests"]:
            pending.append(PendingAction(
                tool=action["name"],
                args=action["args"],
                description=action.get("description", ""),
                allowed_decisions=allowed.get(action["name"], []),
            ))

    return ThreadState(
        thread_id=thread_id,
        status="awaiting_approval" if pending else "completed",
        messages=messages,
        pending=pending,
    )


def _run(thread_id: str, agent_input) -> ThreadState:
    """Run the agent until it completes or pauses, then report the saved state."""
    try:
        print("this is is agent input messages: ",agent_input)
        get_agent().invoke(agent_input, _config(thread_id))
    except Exception as exc:  # LLM / network errors
        tlog(f"run FAILED: {exc}", thread_id)
        raise HTTPException(status_code=502, detail=f"Agent run failed: {exc}") from exc

    state = _read_state(thread_id)
    if state.status == "awaiting_approval":
        for p in state.pending:
            tlog(f"PAUSED before {p.tool}, waiting for human. args={json.dumps(p.args)}", thread_id)
        tlog("checkpoint saved; run is parked until a decision arrives", thread_id)
    else:
        last = state.messages[-1].content if state.messages else ""
        tlog(f"run completed. reply: {last[:120]!r}", thread_id)
    return state


# ---------- endpoints ----------

@app.post("/threads", response_model=ThreadCreated)
def create_thread():
    print("create_thread called")
    thread_id = uuid.uuid4().hex
    tlog("new conversation", thread_id)
    return ThreadCreated(thread_id=thread_id)


@app.get("/threads/{thread_id}", response_model=ThreadState)
def get_thread(thread_id: str):
    print("get_thread called with thread_id: ", thread_id)
    return _read_state(thread_id)


@app.post("/threads/{thread_id}/messages", response_model=ThreadState)
def send_message(thread_id: str, body: UserMessage):
    print("send_message called with body: ", body)
    if _read_state(thread_id).status == "awaiting_approval":
        raise HTTPException(409, "This conversation is waiting for an approval decision.")

    tlog(f"user message: {body.text!r}", thread_id)
    return _run(thread_id, {"messages": [{"role": "user", "content": body.text}]})


@app.post("/threads/{thread_id}/decisions", response_model=ThreadState)
def send_decisions(thread_id: str, body: Decisions):
    print("send_decisions called with body: ", body)
    state = _read_state(thread_id)
    if state.status != "awaiting_approval":
        raise HTTPException(409, "This conversation is not waiting for a decision.")
    if len(body.decisions) != len(state.pending):
        raise HTTPException(422, f"Expected {len(state.pending)} decision(s), "
                                 f"got {len(body.decisions)}.")

    # Translate card decisions into the middleware's format, one per pending tool call.
    decisions = []
    for pending, d in zip(state.pending, body.decisions):
        if d.type not in pending.allowed_decisions:
            raise HTTPException(422, f"'{d.type}' is not allowed for {pending.tool}.")

        if d.type == "approve":
            decisions.append({"type": "approve"})
            tlog(f"decision received: APPROVE {pending.tool}", thread_id)
        elif d.type == "edit":
            # The tool name is taken from the pending call, so an edit can only change args.
            args = {**pending.args, **d.args}
            decisions.append({"type": "edit", "edited_action": {"name": pending.tool, "args": args}})
            tlog(f"decision received: EDIT {pending.tool} -> {json.dumps(d.args)}", thread_id)
        else:
            reject = {"type": "reject"}
            if d.message:
                reject["message"] = d.message
            decisions.append(reject)
            tlog(f"decision received: REJECT {pending.tool}", thread_id)

    tlog("continuing the paused run (Command(resume=...)) on the same thread_id", thread_id)
    return _run(thread_id, Command(resume={"decisions": decisions}))
