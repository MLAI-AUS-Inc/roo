"""Pure adapter for complete, authors-only Slack thread snapshots."""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import re

from ..request_context import parse_slack_timestamp
from ..slack_client import ThreadMessages
from .facts import aware
from .followup import ThreadCheck
from .watch import Access


@dataclass(frozen=True, kw_only=True)
class SlackThreadBinding:
    """Trusted caller's scope for this read, never fields from member text.

    Verification covers the full, unbounded read of this public thread,
    the current root metadata, and the owner's private Slack destination.
    ThreadMessages alone cannot establish any of those facts. Only explicitly
    verified, non-bridge (user, bot_id, app_id) identities may be ignored.
    """
    workspace: str
    channel: str
    thread_ts: str
    root_author: str
    revision: int
    deleted: bool
    destination: str
    dm_owner: str
    checked: datetime
    public: bool
    verified: bool
    known_bots: frozenset[tuple[str, str, str]] = frozenset()


_AUTHOR_FIELDS = {"user", "ts", "thread_ts", "subtype", "bot_id", "app_id", "is_bot"}


def _id(value, prefixes):
    return isinstance(value, str) and re.fullmatch(f"[{prefixes}][A-Z0-9]+", value) is not None


def thread_check(history: ThreadMessages, access: Access,
                 binding: SlackThreadBinding) -> ThreadCheck | None:
    """Any later human peer reply counts as answered. Ambiguity withholds a draft."""
    b = binding
    if (not isinstance(history, ThreadMessages) or getattr(history, "complete", None) is not True
            or not isinstance(b, SlackThreadBinding) or not isinstance(access, Access)
            or b.verified is not True or b.public is not True or not aware(b.checked)
            or type(b.revision) is not int or b.revision < 1 or type(b.deleted) is not bool
            or not _id(b.workspace, "T") or not _id(b.channel, "C") or not _id(b.destination, "D")
            or not _id(b.root_author, "UW") or b.root_author == "USLACKBOT"
            or b.dm_owner != b.root_author
            or not access.permits({"owner": b.root_author, "grant": access.grant})):
        return None

    if not isinstance(b.known_bots, frozenset):
        return None
    bot_users = set()
    for identity in b.known_bots:
        if (not isinstance(identity, tuple) or len(identity) != 3
                or not _id(identity[0], "UW") or not _id(identity[1], "B")
                or not _id(identity[2], "A") or identity[0] == b.root_author):
            return None
        bot_users.add(identity[0])

    root = parse_slack_timestamp(b.thread_ts)
    cutoff = Decimal(str(b.checked.timestamp()))
    if root is None or not 0 < root <= cutoff:
        return None
    source = (f"{b.workspace}/{b.channel}", b.thread_ts, b.thread_ts, b.revision,
              f"{b.workspace}/{b.destination}", b.checked)
    if b.deleted:
        # Only an independently verified tombstone can close a vanished root.
        return ThreadCheck(*source, deleted=True) if not history else None
    if not history:
        return None

    answered = False
    previous = None
    for row in history:
        if not isinstance(row, dict) or row.keys() != _AUTHOR_FIELDS:
            return None
        ts = parse_slack_timestamp(row["ts"])
        user, bot, app = row["user"], row["bot_id"], row["app_id"]
        if ts is None or ts > cutoff or not _id(user, "UW"):
            return None
        is_root = previous is None
        if is_root:
            if (row["ts"] != b.thread_ts or row["thread_ts"] not in (None, b.thread_ts)
                    or user != b.root_author or row["subtype"] not in (None, "")):
                return None
        elif ts <= previous or row["thread_ts"] != b.thread_ts:
            return None
        previous = ts

        if row["is_bot"] is True:
            if (is_root or user == b.root_author or row["subtype"] not in (None, "", "bot_message")
                    or not _id(bot, "B") or not _id(app, "A")
                    or (user, bot, app) not in b.known_bots):
                return None
            continue
        if (row["is_bot"] is not False or bot is not None or app is not None
                or user == "USLACKBOT" or user in bot_users
                or row["subtype"] not in (None, "", "file_share", "thread_broadcast", "me_message")):
            return None
        if user != b.root_author:
            answered = True

    return ThreadCheck(*source, complete=True, answered=answered, deleted=False)
