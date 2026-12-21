"""Pure, one-off private reminder for an unanswered help thread.

A trusted caller supplies fresh, scoped assertions and persists the returned
state. Upsert by occurrence key and re-assess before every read. No scheduler,
message bodies, storage, delivery or action permissions live here.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from hashlib import sha256
import json
import re
from typing import Literal

from .facts import ZONE, aware, quiet
from .watch import Access, Draft


@dataclass(frozen=True)
class ThreadCheck:
    """Verified source and private destination covered by this access check.

    IDs are canonical across mirrors. 'answered' refers to a later human
    answer to this post. Missing or incomplete history cannot prove absence.
    """
    room: str
    thread: str
    post: str
    revision: int
    destination: str
    checked: datetime
    complete: bool = False
    answered: bool | None = None
    deleted: bool | None = None

    def fresh(self, now: datetime) -> bool:
        return (aware(self.checked) and aware(now)
                and 0 <= now.timestamp() - self.checked.timestamp() < 60)


@dataclass(frozen=True)
class FollowUp:
    """JSON-compatible metadata. A grant is a unique opt-in epoch, never a token."""
    request_id: str
    owner: str
    grant: str
    room: str
    thread: str
    post: str
    revision: int
    destination: str
    due_day: str  # Melbourne calendar date, ISO format
    status: Literal["pending", "answered", "edited", "deleted", "cancelled",
                    "expired", "revoked", "reviewed"]

    @property
    def key(self) -> str:
        fields = ("help-v1", self.request_id, self.owner, self.grant, self.room,
                  self.thread, self.post, self.revision, self.destination, self.due_day)
        return sha256(json.dumps(fields).encode()).hexdigest()


@dataclass(frozen=True)
class Assessment:
    state: FollowUp
    reason: str
    draft: Draft | None = None


def request(request_id: str, access: Access | None, check: ThreadCheck | None,
            now: datetime) -> FollowUp | None:
    """Admit an explicit owner request, using the original request time on retry."""
    if access is None or check is None:
        return None
    ids = (request_id, access.actor, access.grant, check.room, check.thread,
           check.post, check.destination)
    if not all(isinstance(i, str) and re.fullmatch(r"[A-Za-z0-9._:/-]{1,200}", i) for i in ids):
        return None
    if (not access.permits({"owner": access.actor, "grant": access.grant})
            or not check.fresh(now) or check.complete is not True
            or check.answered is not False or check.deleted is not False
            or type(check.revision) is not int or check.revision < 1):
        return None
    tomorrow = now.astimezone(ZONE).date() + timedelta(days=1)
    return FollowUp(request_id, access.actor, access.grant, check.room, check.thread,
                    check.post, check.revision, check.destination, tomorrow.isoformat(), "pending")


def _owner(state: FollowUp, access: Access) -> bool:
    return (access.verified is True and access.audience == "private"
            and access.actor == access.recipient == state.owner)


def cancel(state: FollowUp, access: Access | None) -> FollowUp:
    """The verified owner can stop an existing request even after losing read access."""
    if (state.status == "pending" and access is not None
            and _owner(state, access) and access.grant == state.grant):
        return replace(state, status="cancelled")
    return state


def assess(state: FollowUp, access: Access | None, check: ThreadCheck | None,
           now: datetime) -> Assessment:
    """Recompute eligibility, including after restart or before showing a draft."""
    if access is None or not _owner(state, access):
        return Assessment(state, "access unverified")
    if state.status != "pending":
        return Assessment(state, state.status)
    if ((access.grant and access.grant != state.grant)
            or access.opted_in is False or access.can_read is False):
        return Assessment(replace(state, status="revoked"), "revoked")
    if not access.permits({"owner": state.owner, "grant": state.grant}):
        return Assessment(state, "access unverified")
    if not aware(now):
        return Assessment(state, "unknown clock")
    local = now.astimezone(ZONE)
    day = local.date().isoformat()
    if day > state.due_day or (day == state.due_day and local.hour >= 21):
        return Assessment(replace(state, status="expired"), "expired")
    if not check or not check.fresh(now):
        return Assessment(state, "fresh thread check required")
    if ((check.room, check.thread, check.post, check.destination) !=
            (state.room, state.thread, state.post, state.destination)):
        return Assessment(state, "source or destination mismatch")
    if check.deleted is True:
        return Assessment(replace(state, status="deleted"), "deleted")
    if type(check.revision) is not int or check.revision != state.revision:
        return Assessment(replace(state, status="edited"), "edited")
    if check.answered is True:
        return Assessment(replace(state, status="answered"), "answered")
    if check.complete is not True or check.answered is not False or check.deleted is not False:
        return Assessment(state, "incomplete thread history")
    if day < state.due_day or quiet(now):
        return Assessment(state, "waiting for the reminder window")
    return Assessment(state, "private draft only",
                      Draft(state.key, "No one has answered the help thread you asked me to check."))


def acknowledge(state: FollowUp, key: str, access: Access | None,
                check: ThreadCheck | None, now: datetime) -> FollowUp:
    """Record private review only. Never authorise a send."""
    result = assess(state, access, check, now)
    if result.draft and result.draft.key == key:
        return replace(result.state, status="reviewed")
    return result.state
