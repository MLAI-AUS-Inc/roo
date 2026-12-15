"""Local fixture watch with a private review inbox. No transport or scheduler."""
import hashlib
import json
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .facts import EDITION, Listing, aware, local, quiet, resolve
from .storage import locked, save


def _identifier(value):
    return type(value) is str and bool(value.strip())


@dataclass(frozen=True)
class Access:
    """Trusted assertion for one call. Unverified or unknown means unavailable."""
    actor: str
    recipient: str
    grant: str  # unique opt-in epoch
    verified: bool = False
    opted_in: bool | None = None
    can_read: bool | None = None
    audience: str = "unknown"

    def matches(self, state):
        return (self.verified is True and self.audience == "private"
                and _identifier(self.actor) and _identifier(self.grant)
                and self.actor == self.recipient == state["owner"]
                and self.grant == state["grant"])

    def permits(self, state):
        return self.matches(state) and self.opted_in is True and self.can_read is True


@dataclass(frozen=True)
class Draft:
    key: str
    text: str = field(repr=False)


def _valid_record(state):
    """Reject missing authority or version fields, including partial JSON restores."""
    if not isinstance(state, dict) or state.get("format") != 1:
        return False
    pending = state.get("pending")
    if pending is not None and (
        not isinstance(pending, dict) or not _identifier(pending.get("event"))
        or type(pending.get("version")) is not int or not _identifier(pending.get("source"))
    ):
        return False
    if (not all(_identifier(state.get(k)) for k in ("owner", "grant", "request"))
            or type(state.get("cancelled")) is not bool or "pending" not in state
            or not all(type(state.get(k)) is int for k in ("version", "observed", "blocked_through"))
            or not isinstance(state.get("events"), dict) or not isinstance(state.get("acknowledged"), list)
            or not isinstance(state.get("facts"), list) or len(state["facts"]) != 2):
        return False
    try:
        return all(aware(datetime.fromisoformat(value)) for value in [state.get("baseline"), *state["facts"]])
    except (TypeError, ValueError):
        return False


@contextmanager
def _transaction(path):
    """Commit authority and evidence changes even when returning no draft."""
    with locked(path):
        try:
            state = json.loads(path.read_text())
        except FileNotFoundError:
            state = {}
        except ValueError:
            yield None
            return
        else:
            if not _valid_record(state):
                yield None
                return
        original = deepcopy(state)
        yield state
        if state != original:
            save(path, state)


def _authorized(state, access):
    if not state or state["cancelled"] or not isinstance(access, Access) or not access.matches(state):
        return False
    # Only a verified denial for this exact private subscription is terminal.
    if access.opted_in is False or access.can_read is False:
        state.update(cancelled=True, pending=None)
    return access.permits(state)


def _facts(row):
    return [row.registration.isoformat(), row.sponsor.isoformat()]


def _block(state, version):
    state["blocked_through"] = max(state["blocked_through"], version)
    if version >= state["version"]:
        state["pending"] = None


def _check(state, rows, now, event_id=None):
    """Remember fresh evidence even on a read, a quiet night or an old ack.

    version is the newest consistent snapshot seen. Only observe can confirm
    it with an event ID. A disputed or closed revision needs a newer repair.
    """
    if not aware(now):
        return "unknown clock"
    if not isinstance(rows, (tuple, list)) or not rows:
        return "missing listing"
    collision = False
    fresh = [row for row in rows if isinstance(row, Listing) and row.fresh(now)]
    if fresh:
        newest = max(row.version for row in fresh)
        if resolve(fresh, now):
            _block(state, newest)
        elif newest == state["version"] and _facts(fresh[0]) != state["facts"]:
            _block(state, newest)
            collision = True
        elif newest > max(state["version"], state["blocked_through"]):
            facts = _facts(fresh[0])
            if facts[0] != state["facts"][0]:
                state["pending"] = None
            state.update(version=newest, facts=facts)

    if issue := resolve(rows, now):
        return issue
    if event_id is not None and event_id in state["events"]:
        previous = state["events"][event_id]
        if previous != [rows[0].version, _facts(rows[0])]:
            _block(state, max(previous[0], rows[0].version))
            return "event collision"
        return "duplicate"
    if collision:
        return "version collision"
    if rows[0].version < state["version"]:
        return "out of order"
    if rows[0].version <= state["blocked_through"]:
        return "quarantined"
    return ""


def _current(state, now):
    pending = state["pending"]
    if not pending or state["observed"] != state["version"] or quiet(now):
        return None
    before = local(datetime.fromisoformat(state["baseline"]))
    after = local(datetime.fromisoformat(state["facts"][0]))
    text = (f"Summer Hack registration moved from {before} to {after}. "
            f"Public programme v{pending['version']} ({pending['source']}).")
    material = [state["request"], state["grant"], state["owner"], EDITION, pending, text]
    key = hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()
    return Draft(key, text)


class Watch:
    """One file per subscription in a trusted directory on a local POSIX filesystem."""

    def __init__(self, path):
        self.path = Path(path)

    def start(self, request_id, access, rows, now):
        if not _identifier(request_id) or not isinstance(access, Access):
            return "denied"
        binding = dict(owner=access.actor, grant=access.grant, request=request_id)
        with _transaction(self.path) as state:
            if state is None:
                return "unavailable"
            if state:
                if state["cancelled"] or not all(state[k] == v for k, v in binding.items()):
                    return "unavailable"
                if not _authorized(state, access):
                    return "denied"
                # A creation retry cannot create a draft, but must not forget a
                # newer authoritative closure or conflict it has already seen.
                _check(state, rows, now)
                return "already watching"
            if not access.permits(binding):
                return "denied"
            if issue := resolve(rows, now):
                return issue
            row = rows[0]
            state.update(binding, format=1, version=row.version, observed=row.version,
                         facts=_facts(row), baseline=row.registration.isoformat(),
                         events={}, blocked_through=0, pending=None, acknowledged=[], cancelled=False)
            return "watching"

    def cancel(self, access):
        with _transaction(self.path) as state:
            if not state or not isinstance(access, Access) or not access.matches(state):
                return "denied"
            state.update(cancelled=True, pending=None)
            return "cancelled"

    def observe(self, event_id, access, rows, now):
        """Record current facts even during quiet hours, without returning content."""
        with _transaction(self.path) as state:
            if not _authorized(state, access):
                return "denied"
            if not _identifier(event_id):
                return "missing event"
            if issue := _check(state, rows, now, event_id):
                return issue
            row = rows[0]
            state["events"][event_id] = [row.version, _facts(row)]
            state["observed"] = row.version
            # Preserve the registration event and exact review across sponsor edits.
            if not state["pending"] and state["facts"][0] != state["baseline"]:
                state["pending"] = dict(event=event_id, version=row.version, source=row.source_id)
            return "pending" if state["pending"] else "unchanged"

    def inbox(self, access, rows, now):
        """Return at most one private draft, revalidated against fresh inputs."""
        with _transaction(self.path) as state:
            if not _authorized(state, access) or _check(state, rows, now):
                return None
            return _current(state, now)

    def acknowledge(self, key, access, rows, now):
        """Acknowledge local review only. A retry cannot clear a newer change."""
        with _transaction(self.path) as state:
            if not _authorized(state, access) or _check(state, rows, now) or not _identifier(key):
                return False
            if key in state["acknowledged"]:
                return True
            current = _current(state, now)
            if not current or key != current.key:
                return False
            state["acknowledged"].append(key)
            state.update(baseline=state["facts"][0], pending=None)
            return True
