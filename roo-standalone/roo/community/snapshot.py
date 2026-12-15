"""One anchored Slack read shared by addressedness, routing and the answer."""

import asyncio
from dataclasses import dataclass, field
import re

from ..request_context import EvidenceTurn, MAX_EVIDENCE_TURNS, parse_slack_timestamp
from .recall_index import _CHANGE


@dataclass(frozen=True)
class Snapshot:
    workspace: str
    channel: str
    root: str
    anchor: str
    prior: tuple[dict, ...] = field(repr=False)
    complete: bool = True
    truncated: bool = False
    recalled: tuple[dict, ...] = field(default=(), repr=False)

    def matches(self, workspace, channel, root, anchor):
        return bool(workspace and channel and root and anchor) and (
            self.workspace,
            self.channel,
            self.root,
            self.anchor,
        ) == (workspace, channel, root, anchor)

    @property
    def thread_history(self):
        # Channel or recalled turns cannot act as answers to pending workflows.
        return [row for row in self.prior if row["provenance"] == "slack_thread"]

    def evidence(self, question, *, requester=None):
        rows = {r["ts"]: r for r in (*self.recalled, *self.prior)}
        return select(
            [rows[k] for k in sorted(rows, key=parse_slack_timestamp)],
            question,
            self.root,
            requester=requester,
        )

    def delivery_rows(self, question, requester):
        """Recheck the actual evidence and the router's immediate thread window."""
        selected = {turn.timestamp for turn in self.evidence(question, requester=requester)}
        selected.update(row["ts"] for row in self.thread_history[-10:])
        return (*self.recalled, *(row for row in self.prior if row["ts"] in selected))


def prior_rows(rows, *, before, root, bot, provenance):
    """Only normalised provider fields can label a speaker or the source."""
    anchor = parse_slack_timestamp(before)
    if anchor is None or getattr(rows, "complete", True) is not True:
        return ()
    result = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("text"), str):
            continue
        stamp = parse_slack_timestamp(row.get("ts"))
        if stamp is None or stamp >= anchor or row.get("subtype") in {"message_deleted", "tombstone"}:
            continue
        if row.get("thread_ts") and row["thread_ts"] != (root or row["ts"]):
            continue
        edited = row.get("edited") or {}
        if edited and (
            not isinstance(edited, dict) or (parse_slack_timestamp(edited.get("ts")) or anchor) >= anchor
        ):
            continue
        user = row.get("user") or ""
        is_bot = bool(
            row.get("bot_id")
            or row.get("app_id")
            or row.get("is_bot")
            or row.get("subtype") == "bot_message"
        )
        role = "roo" if bot and user == bot else "other_bot" if is_bot else "member"
        result[stamp] = {**row, "role": role, "provenance": provenance, "source_url": None}
    return tuple(result[k] for k in sorted(result))


async def read(event, *, workspace, bot, thread_reader, channel_reader):
    """Bound a cold read. A timeout leaves the tag answerable with no invented history."""
    channel, anchor = event.get("channel"), event.get("ts")
    root = event.get("thread_ts") or anchor
    threaded = root != anchor
    empty = Snapshot(workspace, channel, root, anchor, (), complete=False)
    if not channel or parse_slack_timestamp(anchor) is None or parse_slack_timestamp(root) is None:
        return empty
    try:
        async with asyncio.timeout(3):
            if threaded:
                rows = await asyncio.to_thread(
                    thread_reader, channel, root, max_pages=24, before_ts=anchor
                )
            else:
                rows = await asyncio.to_thread(
                    channel_reader, channel, before_ts=anchor, limit=32, lookback_hours=24
                )
            if getattr(rows, "complete", True) is not True:
                return empty
            prior = prior_rows(
                rows,
                before=anchor,
                root=root if threaded else None,
                bot=bot,
                provenance="slack_thread" if threaded else "slack_channel",
            )
            return Snapshot(
                workspace, channel, root, anchor, prior, truncated=not threaded and len(rows) >= 32
            )
    except Exception:
        return empty


_WORDS = re.compile(r"\w+")
_DECISION = re.compile(
    r"\b(?:agreed|confirmed|chosen|decided|final|instead|changed|moved|"
    r"cancelled|correction|updated|supersedes)\b",
    re.I,
)
_STOP = frozenset(
    "the for and with did what that who was can roo are this has from our which when where how please".split()
)


def asks_about_self(question):
    return bool(
        re.search(
            r"\b(?:my|myself|(?:am|did|was|have|do|should|will) i|i['’](?:m|ve)|i (?:said|offered|agreed))\b",
            question,
            re.I,
        )
    )


def select(rows, question, root, limit=MAX_EVIDENCE_TURNS, *, requester=None):
    """Keep the root, latest exchanges and relevant earlier messages in source order."""
    # The salutation matches earlier questions to Roo across unrelated threads.
    query = re.sub(r"^\s*<@[A-Z0-9]+(?:\|[^>]+)?>[ ,:]*", "", question)
    terms = set(_WORDS.findall(query.casefold())) - _STOP
    terms = {t for t in terms if len(t) > 2}
    sources = list(rows)
    # Preserve conversational continuity when more recent results from a
    # different thread also match. Fill any unused recent slots from the room.
    thread = [i for i, row in enumerate(sources) if (row.get("thread_ts") or row["ts"]) == root]
    chosen = set(thread[-min(4, limit) :])
    for i in reversed(range(len(sources))):
        if len(chosen) >= min(5, limit):
            break
        chosen.add(i)
    for i, row in enumerate(sources):
        if len(chosen) < limit and row.get("ts") == root:
            chosen.add(i)
            break
    scores = []
    personal = bool(requester and asks_about_self(query))
    matches = {}
    changes = {}
    for i, row in enumerate(sources):
        text = row["text"][:4000].replace("_", " ")
        match = len(terms.intersection(_WORDS.findall(text.casefold())))
        topic = row.get("thread_ts") or row["ts"]
        matches[topic] = max(matches.get(topic, 0), match)
        if row["role"] == "member" and _CHANGE.search(text):
            revision = row.get("revision") or (row.get("edited") or {}).get("ts") or row["ts"]
            changes.setdefault(topic, []).append((parse_slack_timestamp(revision) or 0, i))
        if i in chosen:
            continue
        score = (
            4 * match
            + 8
            * (
                personal
                and row["role"] == "member"
                and row.get("user") == requester
                and (not thread or (row.get("thread_ts") or row["ts"]) == root)
            )
            + 3 * bool(_DECISION.search(text)) * (row["role"] == "member")
            + int(row.get("provenance") == "room_recall")
        )
        scores.append((score, i))
    # A single thread can have independent corrections (time and equipment,
    # for example). Protect two in the active thread or one per other topic.
    # Only the obsolete answer may repeat the words of the question.
    related = [
        (topic == root, matches[topic], revision, i)
        for topic, updates in changes.items()
        if topic == root or matches[topic]
        for revision, i in sorted(updates, reverse=True)[: 2 if topic == root else 1]
    ]
    for *_, i in sorted(related, reverse=True)[:2]:
        if len(chosen) < limit - 1:
            chosen.add(i)
    for _, i in sorted(scores, reverse=True):
        if len(chosen) >= limit:
            break
        chosen.add(i)
    return tuple(
        EvidenceTurn(
            r.get("user") or None,
            r["ts"],
            r["text"][:1600],
            r["provenance"],
            role=r["role"],
            source_url=r.get("source_url"),
            thread_root=r.get("thread_ts") or r["ts"],
            revision=r.get("revision") or (r.get("edited") or {}).get("ts"),
        )
        for r in (sources[i] for i in sorted(chosen))
    )
