"""Pure draft decisions. The caller supplies trusted snapshots and history."""
import asyncio
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from typing import Protocol

from .facts import ZONE, Listing, aware, local, quiet, resolve
from .tone import permits_banter, permits_line


@dataclass(frozen=True)
class Event:
    id: str  # canonical across mirrored deliveries
    room: str  # workspace-qualified
    thread: str
    at: datetime
    text: str = field(repr=False)
    author: str = ""
    route: str = "unknown"
    surface: str = "unknown"
    kind: str = "unknown"
    allowed: bool = False
    muted: bool = True
    answered: bool = True
    tone: str = "unknown"
    quoted: bool = True
    revision: int = 1


@dataclass(frozen=True)
class Mark:
    id: str
    room: str
    thread: str
    at: datetime
    kind: str


@dataclass(frozen=True)
class Turn:
    """Prior public thread message. Never source these fields from message text."""
    room: str
    thread: str
    text: str = field(repr=False)
    tone: str = "unknown"
    public_verified: bool = False
    speaker: str = "member"  # relative to this message, no member IDs


@dataclass(frozen=True)
class History:
    """Intervention log and a bounded context window from a trusted adapter."""
    room: str
    thread: str
    checked: datetime
    complete: bool = False
    marks: tuple[Mark, ...] = ()
    recent: tuple[Turn, ...] = ()

    def usable(self, event, now):
        return (
            self.complete is True
            and (self.room, self.thread) == (event.room, event.thread)
            and aware(self.checked)
            and event.at.timestamp() <= self.checked.timestamp() <= now.timestamp()
            and now.timestamp() - self.checked.timestamp() <= 15
            and isinstance(self.marks, tuple)
            and all(isinstance(m, Mark) and aware(m.at)
                    and m.at.timestamp() <= self.checked.timestamp()
                    and all(_identifier(v) for v in (m.id, m.room, m.thread))
                    and m.kind in ("answer", "correction", "joke") for m in self.marks)
            and isinstance(self.recent, tuple) and len(self.recent) <= 6
            and all(isinstance(t, Turn) and t.public_verified is True
                    and (t.room, t.thread) == (self.room, self.thread)
                    and t.speaker in ("author", "member", "roo", "other_bot")
                    and t.tone in ("neutral", "playful")
                    and isinstance(t.text, str) and 0 < len(t.text) <= 500 for t in self.recent)
        )


def _identifier(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and value == value.strip()


@dataclass(frozen=True)
class Decision:
    reason: str
    kind: str = "silent"
    draft: str = field(default="", repr=False)
    version: int | None = None
    binding: str = field(default="", repr=False)


class Judge(Protocol):
    """The writer invents a line. A separate assessment can only veto."""

    async def compose(self, *, text: str, recent: tuple[dict, ...]) -> str:
        """Return one original line or an empty string."""
        ...

    async def choose(self, *, text: str, context: tuple[str, ...], option: str, draft: str) -> str:
        """Return the option ID or 'silent'. Never return prose or tool calls."""
        ...


class FactsOnly:
    """Network-free fixture for factual checks. Never fills in missing comedy."""
    async def compose(self, *, text, recent):
        return ""

    async def choose(self, *, text, context, option, draft):
        return option if option in ("answer", "correction") else "silent"


QUESTION = "When does Summer Hack 2027 registration close?"
CLAIM = "Summer Hack 2027 registration closes 12 January 2027 at 5 pm AEDT."
# A narrow grammar prevents an embedded or negated claim becoming a correction.
DATE_CLAIM = re.compile(
    r"Summer Hack 2027 (?:registration|rego) closes (?:on )?"
    r"([1-9]|[12][0-9]|3[01]) Jan(?:uary)? 2027 at ([1-9]|1[0-2]) (am|pm) AEDT[.]?",
    re.ASCII | re.IGNORECASE,
)


def claimed_cutoff(text):
    match = DATE_CLAIM.fullmatch(text)
    if not match:
        return None
    day, hour, period = match.groups()
    hour = int(hour) % 12 + (12 if period.lower() == "pm" else 0)
    return datetime(2027, 1, int(day), hour, tzinfo=ZONE)


def _binding(event, recent, evidence):
    # Equality check between two trusted snapshots, never an authority token.
    data = (asdict(event), [asdict(t) for t in recent], evidence)
    encoded = json.dumps(data, default=datetime.isoformat, sort_keys=True)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _eligible(event, now, rows, history):
    e = event
    if (not isinstance(e, Event) or e.surface != "public" or e.allowed is not True
            or not all(_identifier(v) for v in (e.id, e.room, e.thread, e.author))):
        return Decision("outside approved public room")
    if e.kind != "human" or type(e.revision) is not int or e.revision != 1:
        return Decision("bot, edit or unsupported event")
    if e.route != "unaddressed":
        return Decision("reserved for existing routing")
    if not aware(now) or e.muted is not False or quiet(now):
        return Decision("muted or quiet hours")
    if e.answered is not False:
        return Decision("human first or thread unknown")
    if e.quoted is not False or e.tone not in ("neutral", "playful"):
        return Decision("quoted, sensitive or uncertain context")
    if not aware(e.at):
        return Decision("unknown event time")
    if not isinstance(e.text, str) or len(e.text) > 500 or "\n" in e.text or "\r" in e.text:
        return Decision("unsupported message")
    if not isinstance(history, History) or not history.usable(e, now):
        return Decision("history unavailable or unsafe")
    age = now.timestamp() - e.at.timestamp()
    if any(m.id == e.id for m in history.marks):
        return Decision("duplicate event")
    room = [m for m in history.marks if m.room == e.room]
    today = [m for m in room if m.at.astimezone(ZONE).date() == now.astimezone(ZONE).date()]
    if any(m.thread == e.thread for m in today):
        return Decision("thread cooling down")
    if len(today) >= 5:
        return Decision("daily budget spent")
    if any(now.timestamp() - m.at.timestamp() < 3600 for m in room):
        return Decision("hourly budget spent")

    claimed = claimed_cutoff(e.text)
    version = None
    evidence = None
    if e.text.casefold().strip() == QUESTION.casefold() or claimed:
        if issue := resolve(rows, now):
            return Decision(issue)
        row = rows[0]
        version = row.version
        evidence = row.identity()
        line = f"Summer Hack registration closes {local(row.registration)}."
        kind, reason = "answer", "unanswered, current public listing"
        if claimed:
            if row.registration == claimed:
                return Decision("claim already correct")
            if row.sponsor != claimed:
                return Decision("cannot verify mix-up")
            kind, reason = "correction", "exact sponsor cutoff mistaken for registration"
            line = f"{claimed.day} Jan is the sponsor cutoff. " + line
        line += f" (Public programme v{version})"
        window = (45, 180)
    elif e.tone == "playful":
        prior = tuple(t.text for t in history.recent)
        if not permits_banter(e.text, room=e.room, recent=prior):
            return Decision("plain context or addressed content")
        if any(m.kind == "joke" for m in today):
            return Decision("one joke per day")
        # An opening is permission to ask the model. There is no preset reply.
        kind, line, reason = "joke", "", "playful moment, original line reviewed"
        window = (5, 25)
    else:
        return Decision("no safe opening")
    if not window[0] <= age < window[1]:
        return Decision("give people time" if age < window[0] else "moment passed")
    return Decision(reason, kind, line, version, _binding(event, history.recent, evidence))


def _with_line(opening, line, event, history):
    recent = tuple(t.text for t in history.recent)
    if not permits_line(line, text=event.text, recent=recent):
        return Decision("no suitable new line")
    # Rechecking a different string must fail even with identical thread data.
    binding = hashlib.sha256((opening.binding + line).encode()).hexdigest()
    return replace(opening, draft=line, binding=binding)


async def decide(event: Event, now: datetime, rows: tuple[Listing, ...] = (),
                 history: History | None = None, judge: Judge | None = None) -> Decision:
    candidate = _eligible(event, now, rows, history)
    if candidate.kind == "silent":
        return candidate
    if judge is None:
        return Decision("no judge approval")
    try:
        if candidate.kind == "joke":
            recent = tuple({"speaker": t.speaker, "text": t.text} for t in history.recent)
            async with asyncio.timeout(8):
                line = await judge.compose(text=event.text, recent=recent)
            candidate = _with_line(candidate, line, event, history)
            if not candidate.draft:
                return candidate

        async with asyncio.timeout(3):
            choice = await judge.choose(
                text=event.text, option=candidate.kind, draft=candidate.draft,
                context=tuple(turn.text for turn in history.recent),
            )
    except Exception:
        return Decision("judge unavailable")
    if type(choice) is not str or choice != candidate.kind:
        return Decision("no judge approval")
    return candidate


def recheck(original, candidate, current, now, rows=(), history=None):
    if original != current or not candidate.draft:
        return Decision("thread changed or no candidate")
    latest = _eligible(current, now, rows, history)
    if latest.kind == "joke":
        latest = _with_line(latest, candidate.draft, current, history)
    if latest.draft and latest != candidate:
        return Decision("event, evidence or draft changed")
    return latest
