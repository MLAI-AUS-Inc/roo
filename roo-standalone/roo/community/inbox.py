"""Durable, host-local handoff from a verified callback to native_event.

Only source IDs, a digest of the approved configuration and retry metadata
are persisted. A handler always reads fresh content through the normal grant.
"""

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
from secrets import token_hex
from time import time
from uuid import UUID

from .native import NativeUnavailable
from .storage import locked, save


class InboxUnavailable(Exception):
    """The HTTP caller must retry. Do not acknowledge a failed enqueue."""


_LIFETIME = 900
_LEASE = 90
_ATTEMPTS = 4
_CAPACITY = 512  # per hash prefix, including recent completions
_BATCH = 16
_active = ContextVar("roo_native_lease", default=None)


def current_lease(event_id):
    """Only the current native event can inherit the inbox lease in Controls."""
    lease = _active.get()
    return lease[1:] if lease and lease[0] == event_id else None


def _digest(obj):
    return sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _key(payload):
    if (
        not isinstance(payload, dict)
        or set(payload) != {"installation_id", "channel_id", "source_event_id"}
        or not all(isinstance(v, str) for v in payload.values())
        or not re.fullmatch("[0-9a-f]{64}", payload["source_event_id"])
    ):
        raise NativeUnavailable()
    for field in ("installation_id", "channel_id"):
        if str(UUID(payload[field])) != payload[field]:
            raise NativeUnavailable()
    return _digest(payload)


def _binding(settings, payload):
    from .delivery import native_grant

    grant = native_grant(settings, payload)
    event = f"chat:{grant.community_id}:{grant.channel_id}:{payload['source_event_id']}"
    return _digest([grant.scope(), grant.allow_replies]), event


def _directory(settings):
    return Path(settings.ROO_ROOM_STATE_DIR) / "native-inbox"


@contextmanager
def _records(settings, prefix):
    """Bound each atomic rewrite. Completed records keep only an expiry time."""
    path = _directory(settings) / (prefix + ".json")
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with locked(path):
            data = {}
            if path.exists():
                if path.stat().st_size > 512 * 1024:
                    raise InboxUnavailable()
                data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or len(data) > _CAPACITY:
                raise InboxUnavailable()
            now = time()
            rows = {}
            for key, row in data.items():
                if not re.fullmatch("[0-9a-f]{64}", key) or key[0] != prefix:
                    raise InboxUnavailable()
                if isinstance(row, dict):
                    if (
                        set(row) != {"payload", "binding", "expires", "attempt", "until", "token"}
                        or _key(row["payload"]) != key
                        or not re.fullmatch("[0-9a-f]{64}", row["binding"])
                        or type(row["attempt"]) is not int
                        or not 0 <= row["attempt"] <= _ATTEMPTS
                        or not re.fullmatch("(?:[0-9a-f]{32})?", row["token"])
                        or not math.isfinite(row["until"])
                    ):
                        raise InboxUnavailable()
                    expires = row["expires"]
                else:
                    expires = row
                if not math.isfinite(expires):
                    raise InboxUnavailable()
                if expires > now:
                    rows[key] = row
            yield rows, now
            if rows != data:
                save(path, rows)
                # Acknowledge the rename only after its directory entry is durable.
                fd = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
    except (OSError, ValueError, TypeError, OverflowError, NativeUnavailable) as exc:
        raise InboxUnavailable() from exc


def enqueue(settings, payload):
    """Persist before HTTP acknowledgement. Replays never refresh a deadline."""
    key = _key(payload)
    binding, _ = _binding(settings, payload)
    with _records(settings, key[0]) as (rows, now):
        if key in rows:
            return False
        if len(rows) >= _CAPACITY:
            raise InboxUnavailable()
        rows[key] = dict(
            payload=dict(payload), binding=binding, expires=now + _LIFETIME, attempt=0, until=0, token=""
        )
        return True


def _claim(settings, payload):
    key = _key(payload)
    with _records(settings, key[0]) as (rows, now):
        row = rows.get(key)
        if not isinstance(row, dict) or row["until"] > now:
            return None
        try:
            binding, event = _binding(settings, row["payload"])
        except NativeUnavailable:
            binding = None
        if binding != row["binding"] or row["attempt"] >= _ATTEMPTS:
            rows[key] = row["expires"]
            return None
        deadline = min(row["expires"], now + _LEASE)
        token = token_hex(16)
        rows[key] = dict(row, attempt=row["attempt"] + 1, until=deadline, token=token)
        return event, token, deadline


def _finish(settings, key, token):
    with _records(settings, key[0]) as (rows, _):
        row = rows.get(key)
        if isinstance(row, dict) and row["token"] == token:
            rows[key] = row["expires"]


async def run(settings, payload, handler):
    """A cancelled or interrupted owner leaves a recoverable, expiring lease."""
    payload = dict(payload)
    lease = await asyncio.to_thread(_claim, settings, payload)
    if lease is None:
        return "skipped"
    key = _key(payload)
    context = _active.set(lease)
    try:
        async with asyncio.timeout(max(0, lease[2] - time())):
            outcome = await handler(settings, payload)
    except Exception as exc:
        # No immediate replay. If this occurred after reservation, Controls will
        # refuse the next claim. Never log response text or source identifiers.
        print(f"NATIVE_INBOX_INTERRUPTED error_type={type(exc).__name__}")
        return "pending"
    finally:
        _active.reset(context)
    # A normal pending response hands responsibility to the backend outbox.
    # An unknown send is also terminal. A lost file write cannot undo reserve.
    await asyncio.to_thread(_finish, settings, key, lease[1])
    return outcome


def _due(settings):
    work = []
    for path in _directory(settings).glob("[0-9a-f].json"):
        try:
            with _records(settings, path.stem) as (rows, now):
                work.extend(row for row in rows.values() if isinstance(row, dict) and row["until"] <= now)
        except InboxUnavailable:
            print("NATIVE_INBOX_SHARD_UNAVAILABLE")
    return [r["payload"] for r in sorted(work, key=lambda r: r["expires"])[:_BATCH]]


async def retry_loop(settings, handler):
    """Resume unclaimed callbacks immediately and expired leases in bounded batches."""
    while True:
        try:
            due = await asyncio.to_thread(_due, settings)
            async with asyncio.TaskGroup() as group:
                for payload in due:
                    group.create_task(run(settings, payload, handler))
        except Exception as exc:
            print(f"NATIVE_INBOX_RETRY_FAILED error_type={type(exc).__name__}")
        await asyncio.sleep(5)
