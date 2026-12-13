"""Opt-in local history for one authorised workspace and channel at a time.

The adapter owns identity, membership, visibility, delivery and revision checks.
No credentials, network, provider, executable tools or database are used here.
"""

from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import astuple, dataclass, field
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
import time

from .recall_index import Index, Record, identifier, stamp
from .storage import locked


def _digest(value):
    return sha256(value.encode("utf-8")).hexdigest()


def _line(fields):
    return json.dumps(fields, separators=(",", ":"), ensure_ascii=False) + "\n"


def _version(path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


@dataclass
class _Room:
    name: str
    floor: int = 0
    blocked: bool = False
    excluded: set = field(default_factory=set)
    index: Index = field(default_factory=Index)
    version: tuple | None = None
    pending: list = field(default_factory=list)
    rewrite: bool = False

    def forbidden(self, author):
        return _digest(self.name + "\0" + identifier(author)) in self.excluded

    def put(self, record):
        key = stamp(record.ts)
        old = self.index.rows.get(key)
        if self.blocked or key < self.floor:
            return False
        if self.index.ids.get(record.canonical_id, key) != key:
            return False  # duplicate mirror, never rebind a source ID to another timestamp
        if old:
            if (
                old.canonical_id != record.canonical_id
                or (old.text is None and not old.invalidated)
                or (
                    old.author
                    and (
                        old.author != record.author
                        or old.role != record.role
                        or stamp(old.thread_ts) != stamp(record.thread_ts)
                    )
                )
                or stamp(record.revision) < stamp(old.revision)
                or (not old.invalidated and stamp(record.revision) == stamp(old.revision))
            ):
                return False
            self.rewrite = True
        root = self.index.rows.get(stamp(record.thread_ts))
        if self.forbidden(record.author) or (
            root is not None and root.text is None and not root.invalidated
        ):
            return False
        self.index.put(record)
        self.pending.append(record)
        return True

    def erase(self, ts, canonical_id, revision, *, invalidated=False):
        key = stamp(ts)
        if self.blocked or key < self.floor:
            return False
        old = self.index.rows.get(key)
        identity = canonical_id or (old.canonical_id if old else f"{self.name}:{ts}")
        if self.index.ids.get(identity, key) != key or (
            old and (old.canonical_id != identity or (old.text is None and not old.invalidated))
        ):
            return False
        if invalidated:
            if stamp(revision) <= (stamp(old.revision) if old else key):
                return False
            self.index.put(
                Record(
                    ts,
                    old.thread_ts if old else ts,
                    identity,
                    revision,
                    old.author if old else "",
                    old.role if old else "",
                    invalidated=True,
                )
            )
            self.rewrite = True
            return True
        # Deletion permanently fences this source timestamp, including delivery
        # before the original. Discard every copy of its text on the next commit.
        removed = Record(ts, old.thread_ts if old else ts, identity, revision or ts)
        self.index.put(removed)
        for reply in tuple(self.index.threads.get(key, ())):
            item = self.index.rows[reply]
            self.index.put(Record(item.ts, item.thread_ts, item.canonical_id, item.revision))
        self.rewrite = True
        return True

    @classmethod
    def load(cls, path, name, version):
        state = cls(name, version=version)
        if version is None:
            return state
        with path.open(encoding="utf-8") as stream:
            header = json.loads(stream.readline())
            if (
                not isinstance(header, list)
                or len(header) != 5
                or header[:2] != [1, name]
                or type(header[2]) is not int
                or type(header[3]) is not bool
                or not isinstance(header[4], list)
            ):
                raise ValueError("unexpected room archive format or scope")
            state.floor, state.blocked, state.excluded = header[2], header[3], set(header[4])
            for line in stream:
                if not line.endswith("\n"):
                    raise ValueError("incomplete room record")
                row = Record(*json.loads(line))
                if (
                    state.blocked
                    or stamp(row.ts) < state.floor
                    or stamp(row.ts) in state.index.rows
                    or row.canonical_id in state.index.ids
                    or (row.author and state.forbidden(row.author))
                ):
                    raise ValueError("inconsistent archive")
                state.index.put(row)
        return state

    def commit(self, path):
        if not self.pending and not self.rewrite:
            return
        if self.rewrite or self.version is None:
            # Edits, removals, retention and access changes atomically replace
            # the archive. No obsolete message bodies remain in the journal.
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
                tmp = Path(out.name)
                try:
                    out.write(_line([1, self.name, self.floor, self.blocked, sorted(self.excluded)]))
                    for row in self.index.rows.values():
                        out.write(_line(astuple(row)))
                    out.flush()
                    os.fsync(out.fileno())
                    os.replace(tmp, path)
                finally:
                    tmp.unlink(missing_ok=True)
        else:
            with path.open("a", encoding="utf-8") as out:
                for row in self.pending:
                    out.write(_line(astuple(row)))
                out.flush()
                os.fsync(out.fileno())
        self.pending.clear()
        self.rewrite = False
        self.version = _version(path)


class RoomRecall:
    """Synchronous file-backed, process-coordinated, per-room lexical retrieval."""

    def __init__(self, directory, *, max_messages=20_000, retention_seconds=30 * 86400, clock=time.time):
        if type(max_messages) is not int or not 1 <= max_messages <= 100_000:
            raise ValueError("invalid archive capacity")
        if type(retention_seconds) is not int or retention_seconds <= 0:
            raise ValueError("invalid retention")
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.max_messages = max_messages
        self.retention = retention_seconds * 1_000_000
        self.clock = clock
        self._cache = OrderedDict()
        self._mutex = RLock()

    @contextmanager
    def _room(self, room):
        workspace, _, channel = identifier(room).partition(":")
        if not workspace or not channel:
            raise ValueError("workspace and channel required")
        path = self.directory / (_digest(room) + ".jsonl")
        with self._mutex, locked(path):
            # Remove the cache entry until commit succeeds. Any failed write or
            # cancelled batch forces a fresh read on the next operation.
            state = self._cache.pop(room, None)
            version = _version(path)
            if state is None or state.version != version:
                state = _Room.load(path, room, version)
            floor = int(self.clock() * 1_000_000) - self.retention
            state.floor, state.rewrite = state.index.shrink(max(floor, state.floor), self.max_messages)
            yield state
            state.floor, shrunk = state.index.shrink(state.floor, self.max_messages)
            state.rewrite |= shrunk
            state.commit(path)
            self._cache[room] = state
            if len(self._cache) > 4:
                self._cache.popitem(last=False)

    def upsert(
        self,
        room,
        *,
        ts,
        author,
        text,
        thread_ts=None,
        canonical_id=None,
        role="member",
        source_url=None,
        revision=None,
    ):
        row = dict(
            ts=ts,
            author=author,
            text=text,
            thread_ts=thread_ts,
            canonical_id=canonical_id,
            role=role,
            source_url=source_url,
            revision=revision,
        )
        return bool(self.upsert_many(room, [row]))

    def upsert_many(self, room, rows):
        """One lock and flush per bounded batch of verified original messages or edits."""
        count = 0
        with self._room(room) as state:
            if state.blocked:
                return 0
            for number, row in enumerate(rows, 1):
                if number > 100_000:
                    raise ValueError("split large archive imports into bounded batches")
                ts = row["ts"]
                text = row["text"]
                if not isinstance(text, str):
                    raise ValueError("invalid message text")
                source = row.get("canonical_id") or f"{room}:{ts}"
                revision = row.get("revision") or ts
                if not text.strip():
                    old = state.index.rows.get(stamp(ts))
                    if (
                        old
                        and old.author == row["author"]
                        and old.role == row.get("role", "member")
                        and stamp(revision) > stamp(old.revision)
                    ):
                        count += state.erase(ts, source, revision)
                    continue
                count += state.put(
                    Record(
                        ts,
                        row.get("thread_ts") or ts,
                        source,
                        revision,
                        row["author"],
                        row.get("role", "member"),
                        text.encode()[:4096].decode(errors="ignore"),
                        row.get("source_url"),
                    )
                )
        return count

    def delete(self, room, *, ts, revision=None, canonical_id=None):
        with self._room(room) as state:
            return state.erase(ts, canonical_id, revision)

    def invalidate(self, room, *, ts, revision, canonical_id=None):
        """An edit notification withdraws the old body until a verified re-read."""
        with self._room(room) as state:
            return state.erase(ts, canonical_id, revision, invalidated=True)

    def forget(self, room, *, author):
        """Remove this contributor and suppress future capture, including after re-grant."""
        with self._room(room) as state:
            state.excluded.add(_digest(room + "\0" + identifier(author)))
            for row in tuple(state.index.rows.values()):
                if row.author == author:
                    state.erase(row.ts, row.canonical_id, None)
            state.rewrite = True

    def revoke(self, room):
        """Erase the entire archive and block reads and writes until an explicit new grant."""
        with self._room(room) as state:
            state.index = Index()
            state.blocked = True
            state.floor = max(state.floor, int(self.clock() * 1_000_000))
            state.rewrite = True

    def restore(self, room, *, since_ts):
        with self._room(room) as state:
            if not state.blocked or stamp(since_ts) < state.floor:
                return False
            state.floor = stamp(since_ts)
            state.blocked = False
            state.rewrite = True
            return True

    def _lookup(self, room, query, before_ts, thread_ts, limit, *, summary=False, ranked=False):
        if type(limit) is not int or not 1 <= limit <= 16 or not isinstance(query, str):
            raise ValueError("invalid recall query or limit")
        before = stamp(before_ts)
        root = stamp(thread_ts) if thread_ts is not None else None
        if root == before:
            root = None  # a fresh top-level post, not a reply
        with self._room(room) as state:
            if state.blocked or before <= state.floor:
                return []
            if summary:
                return state.index.summaries(query, before, root, limit)
            return state.index.search(query, before, root, limit, ranked=ranked)

    def search(self, room, *, query, before_ts, thread_ts=None, limit=12, ranked=False):
        """Prior evidence, chronological unless budgeting provider checks by rank."""
        return self._lookup(room, query, before_ts, thread_ts, limit, ranked=ranked)

    def recent(self, room, *, before_ts, thread_ts=None, limit=12, author=None):
        """The newest authorised records in chronological order, without ranking."""
        if type(limit) is not int or not 1 <= limit <= 16:
            raise ValueError("invalid recall limit")
        before = stamp(before_ts)
        root = stamp(thread_ts) if thread_ts is not None else None
        with self._room(room) as state:
            if state.blocked or before <= state.floor:
                return []
            return state.index.recent(before, root, limit, author)

    def lookup(self, room, *, ts):
        """Read a fresh copy of a single surviving record for the final recheck."""
        with self._room(room) as state:
            item = state.index.rows.get(stamp(ts))
            if state.blocked or item is None or item.text is None:
                return None
            return item.evidence()

    def contains(self, room, *, ts, revision=None):
        item = self.lookup(room, ts=ts)
        return item is not None and (revision is None or stamp(item["revision"]) == stamp(revision))

    def summaries(self, room, *, query="", before_ts, thread_ts=None, limit=4):
        """Source-backed thread digests assembled on demand, never retained separately."""
        return self._lookup(room, query, before_ts, thread_ts, limit, summary=True)
