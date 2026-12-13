"""Common input and output contracts for independently executable skills."""
from __future__ import annotations
from dataclasses import dataclass, field
from abc import ABC, abstractmethod
from typing import Any
from .loader import Skill
from ..request_context import RequestContext, validate_identity

@dataclass
class PublishSubmissionState:
    """Tracks whether a verified callback reached the irreversible backend call."""

    submitted: bool = False


@dataclass(frozen=True)
class ContentFactoryConfirmationBinding:
    """Verified request identity awaiting delivery of a locally built button."""

    channel_id: str
    thread_ts: str
    requested_by_slack_user_id: str
    effective_slack_user_id: str
    expected_identity_revision: int


@dataclass(frozen=True)
class ContentFactoryCallbackContext:
    """Internal context for an ownership-checked Content Factory callback."""

    requester_id: str
    channel_id: str
    thread_ts: str | None = None
    confirmed: bool = False
    job_id: str | None = None
    effective_slack_user_id: str | None = None
    client_request_id: str | None = None
    publish_submission: PublishSubmissionState | None = None

@dataclass
class SkillRequest:
    skill: Skill
    text: str
    user_id: str
    params: dict = field(default_factory=dict)
    channel_id: str | None = None
    thread_ts: str | None = None
    thread_history: list[dict] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    request_context: RequestContext | None = None
    callback_context: ContentFactoryCallbackContext | None = None

    def __post_init__(self):
        validate_identity(requester_id=self.user_id, channel_id=self.channel_id,
                          thread_ts=self.thread_ts, context=self.request_context)
        if self.callback_context is not None:
            callback = self.callback_context

            if callback.requester_id != self.user_id:
                raise ValueError("Callback requester mismatch")

            if callback.channel_id != self.channel_id:
                raise ValueError("Callback channel mismatch")

            if callback.thread_ts and callback.thread_ts != self.thread_ts:
                raise ValueError("Callback thread mismatch")

@dataclass
class SkillResult:
    success: bool
    message: str
    data: Any = None
    error: str | None = None
    blocks: list | None = None
    suppress_post: bool = False
    workflow_established: bool = False
    workflow_confirmation_pending: bool = False

class SkillExecutorInterface(ABC):
    """Required interface for every chat skill executor."""

    @abstractmethod
    async def execute(self, request: SkillRequest) -> str | dict[str, Any]:
        """Run one capability; the coordinator normalizes its response."""
        raise NotImplementedError


class EventSkillExecutorInterface(ABC):
    """Event skills receive verified ingress events rather than chat requests."""

    @abstractmethod
    async def execute(self, event: dict[str, Any], **options: Any) -> dict[str, Any]:
        raise NotImplementedError
