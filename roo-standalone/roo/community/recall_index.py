"""Local lexical index. Extractive evidence is untrusted, even when attributed."""

from __future__ import annotations

from bisect import bisect_left, insort
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from heapq import nlargest
from math import log
import re
from unicodedata import normalize
from urllib.parse import urlsplit


def stamp(value: str) -> int:
    """Parse a Slack-style decimal timestamp without float rounding."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,12}\.[0-9]{1,6}", value):
        raise ValueError("expected a source timestamp")
    seconds, fraction = value.split(".")
    return int(seconds) * 1_000_000 + int(fraction.ljust(6, "0"))


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[\w.:@/+-]{1,256}", value, re.ASCII):
        raise ValueError("invalid source identity")
    return value


def checked_url(value):
    if value is not None:
        if (
            not isinstance(value, str)
            or len(value) > 1024
            or not value.isascii()
            or not value.isprintable()
            or re.search(r'[\s\\<>"|]', value)
        ):
            raise ValueError("invalid source URL")
        parts = urlsplit(value)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.port not in {None, 443}
        ):
            raise ValueError("expected an HTTPS source URL")
    return value


# These affect ranking only. A statement by a person is never proof of a change.
_CHANGE = re.compile(
    r"\b(?:actually|correction|update[d]?|instead|moved|rescheduled|"
    r"cancelled|canceled|now|supersed\w*|revised|changed|scratch that)\b",
    re.I,
)
_DECISION = re.compile(
    r"\b(?:agreed|decided|selected|chose|confirmed|locked in|final|"
    r"settled|going with|decision)\b",
    re.I,
)
_STOP = frozenset(
    """
a am an and are as at be been by can could did do does for from had has have he help
her here him how i if in is it its just last like me my of on or our please remind
roo s said say she should so tell than that the their them then there they this those
to us was we were what when where which who why will with would you your about today
""".split()
)


def terms(text):
    tokens = re.findall(r"\w+", normalize("NFKC", text).casefold())
    unique = list(dict.fromkeys(w for w in tokens if w not in _STOP and len(w) <= 64))
    # Bound the number of postings created by a message full of unique words.
    return set(unique[:64] + unique[-32:])


@dataclass(frozen=True, slots=True)
class Record:
    ts: str
    thread_ts: str
    canonical_id: str
    revision: str
    author: str = ""
    role: str = ""
    text: str | None = field(default=None, repr=False)
    source_url: str | None = field(default=None, repr=False)
    invalidated: bool = False

    def __post_init__(self):
        if not stamp(self.thread_ts) <= stamp(self.ts) <= stamp(self.revision):
            raise ValueError("inconsistent message times")
        identifier(self.canonical_id)
        if self.invalidated:
            if self.text is not None or self.source_url is not None:
                raise ValueError("invalid edit fence")
            if self.author:
                identifier(self.author)
                if self.role not in ("member", "roo", "other_bot"):
                    raise ValueError("invalid edit author role")
            return
        if self.text is None:
            if self.author or self.role or self.source_url is not None:
                raise ValueError("invalid tombstone")
            return
        identifier(self.author)
        if self.role not in ("member", "roo", "other_bot"):
            raise ValueError("unrecognised speaker role")
        if not isinstance(self.text, str) or len(self.text.encode()) > 4096 or not self.text.strip():
            raise ValueError("invalid message body")
        checked_url(self.source_url)

    def evidence(self):
        return {
            "ts": self.ts,
            "thread_ts": self.thread_ts,
            "canonical_id": self.canonical_id,
            "revision": self.revision,
            "user": self.author,
            "role": self.role,
            "is_bot": self.role != "member",
            "text": self.text,
            "source_url": self.source_url,
            "provenance": "room_recall",
        }


class Index:
    """All derived views rebuild from the surviving records on disk."""

    def __init__(self):
        self.rows: dict[int, Record] = {}
        self.timeline = []
        self.ids = {}
        self.words = defaultdict(set)
        self.threads = defaultdict(set)
        self.changes = set()
        self.decisions = set()
        self.oldest = None

    def put(self, record):
        key = stamp(record.ts)
        self.oldest = key if self.oldest is None else min(self.oldest, key)
        old = self.rows.get(key)
        if old:
            self._unindex(key, old)
        else:
            insort(self.timeline, key)
        self.rows[key] = record
        self.ids[record.canonical_id] = key
        if record.text is None:
            return
        for word in terms(record.text) | {record.author.casefold()}:
            self.words[word].add(key)
        self.threads[stamp(record.thread_ts)].add(key)
        if record.role == "member":
            if _CHANGE.search(record.text):
                self.changes.add(key)
            if _DECISION.search(record.text):
                self.decisions.add(key)

    def _unindex(self, key, old):
        del self.ids[old.canonical_id]
        if old.text is None:
            return
        for word in terms(old.text) | {old.author.casefold()}:
            self.words[word].discard(key)
            if not self.words[word]:
                del self.words[word]
        root = stamp(old.thread_ts)
        self.threads[root].discard(key)
        if not self.threads[root]:
            del self.threads[root]
        self.changes.discard(key)
        self.decisions.discard(key)

    def shrink(self, floor, capacity):
        if self.oldest is None or (self.oldest >= floor and len(self.rows) <= capacity):
            return floor, False
        # Reserve a little headroom so a full file need not be rewritten per arrival.
        if len(self.rows) > capacity:
            excess = len(self.rows) - capacity + capacity // 20
            floor = max(floor, self.timeline[excess - 1] + 1)
        cut = bisect_left(self.timeline, floor)
        for key in self.timeline[:cut]:
            self._unindex(key, self.rows.pop(key))
        del self.timeline[:cut]
        self.oldest = self.timeline[0] if self.timeline else None
        return floor, True

    def _visible(self, key, before):
        row = self.rows[key]
        return key < before and (row.revision == row.ts or stamp(row.revision) < before)

    def _rank(self, query, before, root, limit):
        """Weight rare matching terms higher than ubiquitous channel words."""
        words = terms(query[:1024])
        if words & {"decide", "decided", "decision", "decisions", "agreed"}:
            words.update({"decided", "decision", "agreed", "confirmed", "final"})
        candidates = self.threads.get(root, set()) if root is not None else None
        scores = Counter()
        for word in sorted(words):
            matches = self.words.get(word, set())
            weight = log((len(self.rows) + 1) / (len(matches) + 1)) + 1
            if candidates is not None:
                matches = matches & candidates
            for key in matches:
                if self._visible(key, before):
                    scores[key] += weight
        # Never fill a specific channel query with entirely unrelated conversation.
        if not scores and (not words or candidates is not None):
            if candidates is not None and len(candidates) < len(self.rows) // 4:
                return nlargest(limit, (k for k in candidates if self._visible(k, before)))
            newest = []
            for position in range(bisect_left(self.timeline, before) - 1, -1, -1):
                k = self.timeline[position]
                if candidates is not None and k not in candidates:
                    continue
                if self.rows[k].text and self._visible(k, before):
                    newest.append(k)
                    if len(newest) == limit:
                        break
            return newest

        # A bot echo of a prior correction is a secondary source. A tag can
        # otherwise match both Roo's ID and its quoted copy of a human update.
        def rank(key):
            record = self.rows[key]
            weight = scores[key]
            if record.role != "member":
                weight *= 0.55
            elif key in self.changes or key in self.decisions:
                weight *= 1.25
            return weight, key in self.changes, key in self.decisions, key

        return nlargest(limit, scores, key=rank)

    def _context(self, key, before):
        """Keep superseding evidence first, then context for partial changes."""
        root = stamp(self.rows[key].thread_ts)
        thread = self.threads[root]
        changes = (thread & self.changes) | (thread & self.decisions)
        revisions = nlargest(
            3,
            (k for k in changes if self._visible(k, before)),
            key=lambda k: (stamp(self.rows[k].revision), k),
        )
        latest = revisions[0] if revisions else None
        if latest is not None and stamp(self.rows[latest].revision) > stamp(self.rows[key].revision):
            yield latest
        yield key
        if root in thread and self._visible(root, before):
            yield root
        # An equipment update does not supersede the venue. A change of
        # venue may itself depend on an earlier "same time" agreement.
        for k in revisions:
            # A later post can predate an edit to the hit. Do not present
            # the older post as a follow-up to the new revision.
            if k < key or stamp(self.rows[k].revision) > stamp(self.rows[key].revision):
                yield k

    def recent(self, before, root, limit, author=None):
        if author is None:
            keys = self._rank("", before, root, limit)
        else:
            # The posting list also includes ordinary text mentions. Only
            # attribute a contribution by its exact provider identity.
            candidates = self.words.get(identifier(author).casefold(), ())
            keys = nlargest(
                limit,
                (
                    k
                    for k in candidates
                    if self.rows[k].author == author
                    and self.rows[k].role == "member"
                    and (root is None or k in self.threads.get(root, ()))
                    and self._visible(k, before)
                ),
            )
        return [self.rows[k].evidence() for k in reversed(keys)]

    def search(self, query, before, root, limit, *, ranked=False):
        hits = self._rank(query, before, root, limit)
        chosen = {}
        for key in hits:
            for k in self._context(key, before):
                chosen[k] = None
                if len(chosen) == limit:
                    break
            if len(chosen) == limit:
                break
        if root is not None:
            thread = self.threads.get(root, set())
            # Include the actual question and recent replies on a focused lookup.
            if root in thread and self._visible(root, before) and len(chosen) < limit:
                chosen[root] = None
            if len(chosen) < limit:
                chosen.update(
                    dict.fromkeys(
                        nlargest(
                            limit - len(chosen),
                            (k for k in thread if k not in chosen and self._visible(k, before)),
                        )
                    )
                )
        # Callers with a smaller provider verification budget must truncate
        # by relevance before presenting surviving turns chronologically.
        return [self.rows[k].evidence() for k in (chosen if ranked else sorted(chosen))]

    def summaries(self, query, before, root, limit):
        hits = self._rank(query, before, root, max(64, limit * 8))
        topics = {}
        for key in hits:
            parent = stamp(self.rows[key].thread_ts)
            if parent in topics:
                continue
            timeline = sorted(k for k in self.threads[parent] if self._visible(k, before))
            recent = timeline[-1]
            chosen = set(self._context(key, before)) | {recent}
            members = dict.fromkeys(
                self.rows[k].author for k in reversed(timeline) if self.rows[k].role == "member"
            )
            topics[parent] = {
                "thread_ts": self.rows[key].thread_ts,
                "message_count": len(timeline),
                "contributor_count": len(members),
                "contributors": list(members)[:16],
                "topic_terms": sorted(terms(self.rows[timeline[0]].text))[:8],
                "latest_ts": self.rows[recent].ts,
                "evidence": [self.rows[k].evidence() for k in sorted(chosen)],
            }
            if len(topics) == limit:
                break
        return list(topics.values())
