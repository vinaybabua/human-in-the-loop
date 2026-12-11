"""Request / response models for the API."""

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field


class ThreadCreated(BaseModel):
    thread_id: str


class UserMessage(BaseModel):
    text: str = Field(min_length=1)


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class PendingAction(BaseModel):
    """One tool call waiting for a human decision (what the approval card shows)."""
    tool: str
    args: dict[str, Any]
    description: str = ""
    allowed_decisions: list[str]


class ThreadState(BaseModel):
    thread_id: str
    status: Literal["completed", "awaiting_approval"]
    messages: list[ChatMessage]
    pending: list[PendingAction]


# ---- decisions sent by the approval card ----

class Approve(BaseModel):
    type: Literal["approve"]


class Edit(BaseModel):
    """Approve with changed arguments, e.g. a new start time or edited email body."""
    type: Literal["edit"]
    args: dict[str, Any]


class Reject(BaseModel):
    type: Literal["reject"]
    message: str | None = None


Decision = Annotated[Approve | Edit | Reject, Field(discriminator="type")]


class Decisions(BaseModel):
    """One decision per pending action, in the same order as `pending`."""
    decisions: list[Decision] = Field(min_length=1)
