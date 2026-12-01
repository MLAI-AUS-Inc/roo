"""Common input and output contracts for independently executable skills."""
from __future__ import annotations
from dataclasses import dataclass, field
from abc import ABC, abstractmethod
from typing import Any
from .loader import Skill
from ..request_context import RequestContext, validate_identity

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

    def __post_init__(self):
        validate_identity(requester_id=self.user_id, channel_id=self.channel_id,
                          thread_ts=self.thread_ts, context=self.request_context)

@dataclass
class SkillResult:
    success: bool
    message: str
    data: Any = None
    error: str | None = None
    blocks: list | None = None
    suppress_post: bool = False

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
