"""Single-host offline review queue. Reserve a draft without sending it."""
import asyncio
import json
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Awaitable, Callable

from .facts import Listing, aware
from .room import Decision, Event, History, Judge, Mark, decide, recheck
from .storage import locked, save


@dataclass(frozen=True)
class Snapshot:
    event: Event
    now: datetime
    history: History
    listings: tuple[Listing, ...] = ()


class RoomReview:
    """One shared ledger for the entire fixture, including mirrored rooms.

    Both gates count reserved drafts against the trial limits. Never hold the
    file lock across inference or a caller-supplied refresh. Store no messages.
    """

    def __init__(self, path):
        self.path = Path(path)

    def initialise(self):
        with locked(self.path):
            if not self.path.exists():
                save(self.path, [])

    def _load(self):
        records = json.loads(self.path.read_text())
        if not isinstance(records, list):
            raise ValueError("invalid draft ledger")
        return tuple(Mark(**{**row, "at": datetime.fromisoformat(row["at"])}) for row in records)

    @staticmethod
    def _merge(snapshot, marks):
        history = snapshot.history
        if not isinstance(history, History) or not history.usable(snapshot.event, snapshot.now):
            return None
        # The upstream log may already include a locally reserved draft.
        known = {}
        for mark in (*history.marks, *marks):
            if known.setdefault(mark.id, mark) != mark:
                return None
        return replace(history, marks=tuple(known.values()))

    async def review(self, first: Snapshot, judge: Judge,
                     refresh: Callable[[], Awaitable[Snapshot]]) -> Decision:
        if not self._valid(first):
            return Decision("missing snapshot")
        try:
            with locked(self.path):
                history = self._merge(first, self._load())
        except (OSError, ValueError, TypeError, KeyError):
            return Decision("draft ledger unavailable")
        candidate = await decide(first.event, first.now, first.listings, history, judge)
        if not candidate.draft:
            return candidate
        try:
            async with asyncio.timeout(3):
                current = await refresh()
        except Exception:
            return Decision("refresh unavailable")
        if (not self._valid(current) or current.now.timestamp() < first.now.timestamp()
                or not isinstance(current.history, History) or not aware(current.history.checked)
                or current.history.checked.timestamp() < first.now.timestamp()):
            return Decision("refresh unavailable")
        try:
            with locked(self.path):
                marks = self._load()
                history = self._merge(current, marks)
                result = recheck(first.event, candidate, current.event, current.now,
                                 current.listings, history)
                if result.draft:
                    event = current.event
                    record = Mark(event.id, event.room, event.thread, current.now, result.kind)
                    save(self.path, [dict(asdict(m), at=m.at.isoformat()) for m in (*marks, record)])
                return result
        except (OSError, ValueError, TypeError, KeyError):
            return Decision("draft ledger unavailable")

    @staticmethod
    def _valid(snapshot):
        return (isinstance(snapshot, Snapshot) and aware(snapshot.now)
                and isinstance(snapshot.event, Event) and aware(snapshot.event.at))
