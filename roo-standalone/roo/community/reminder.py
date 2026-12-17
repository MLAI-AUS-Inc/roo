"""Persist one requested help follow-up. All checks are caller-driven."""
import json
from dataclasses import asdict
from pathlib import Path

from .followup import FollowUp, acknowledge, assess, cancel, request
from .storage import locked, save


class Reminder:
    """A trusted caller binds this path to one request, never to supplied text."""

    def __init__(self, path):
        self.path = Path(path)

    def _load(self):
        try:
            return FollowUp(**json.loads(self.path.read_text()))
        except (FileNotFoundError, ValueError, TypeError):
            return None

    def start(self, request_id, access, check, now) -> bool:
        initial = request(request_id, access, check, now)
        if initial is None:
            return False
        with locked(self.path):
            if self.path.exists():
                return self._load() == initial
            save(self.path, asdict(initial))
            return True

    def _update(self, change):
        with locked(self.path):
            previous = self._load()
            if previous is None:
                return None
            updated = change(previous)
            if updated != previous:
                save(self.path, asdict(updated))
            return updated

    def inbox(self, access, check, now):
        with locked(self.path):
            state = self._load()
            if state is None:
                return None
            result = assess(state, access, check, now)
            if result.state != state:
                save(self.path, asdict(result.state))
            return result.draft

    def acknowledge(self, key, access, check, now) -> bool:
        state = self._update(lambda s: acknowledge(s, key, access, check, now))
        return bool(state and state.status == "reviewed" and key == state.key and access
                    and access.permits(asdict(state)))

    def cancel(self, access) -> bool:
        state = self._update(lambda s: cancel(s, access))
        return bool(state and state.status == "cancelled" and access and access.matches(asdict(state)))
