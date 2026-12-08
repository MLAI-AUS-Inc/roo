"""Source-bound commands to award the people who replied to a Slack thread."""

import asyncio
import re

from .bridge_mentions import BridgeRecipient, resolve_thread_award_recipient
from .markdown_code import mask_markdown_code
from .request_context import parse_slack_timestamp
from .slack_client import get_thread_messages


EXAMPLE = "Tag me in a thread reply like `@Roo give everyone who commented in this thread 2 points each`."
_REASON = "Commented in this thread"
_SMALL_NUMBERS = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen twenty"
).split()
_AMOUNT = rf"(?P<number>[0-9]{{1,10}}|{'|'.join(_SMALL_NUMBERS)})\s+(?:roo\s+)?(?:points?|pts?)"
_GROUP = r"(?:everyone|everybody|anyone|all (?:the )?(?:people|members))"
_PLACE = r"(?:in|on|to) (?:this|the) thread"
_COMMENTED = r"(?:(?:who|that)(?:['’]s| has| have| had)? )?(?:commented|replied|participated|responded)"
_AUDIENCE = (
    rf"(?:{_GROUP}(?: {_PLACE}| in this)? {_COMMENTED}(?: {_PLACE}| here)?"
    rf"|{_GROUP} {_PLACE}|(?:each|every) (?:person|member) {_COMMENTED}(?: {_PLACE}| here)?"
    rf"|(?:each|every) (?:thread (?:commenter|participant)|(?:commenter|participant)(?: {_PLACE})?)"
    rf"|(?:all (?:the )?|the )?(?:thread (?:commenters|participants)"
    rf"|(?:commenters|participants)(?: {_PLACE})?))"
)
_PREFIX = r"(?:(?:hey|hi)[ ,!]+)?(?:(?:can|could|would) you )?(?:please )?(?:give|award|grant|reward) "
_SUFFIX = r"(?: each| apiece)?(?: for (?P<reason>[^\n]{1,500}))?"
_COMMANDS = [
    re.compile(_PREFIX + order + _SUFFIX, re.IGNORECASE)
    for order in (
        rf"{_AUDIENCE} (?:with |each )?{_AMOUNT}",
        rf"{_AMOUNT}(?: each)? to {_AUDIENCE}",
    )
]


def is_thread_award_request(text: str) -> bool:
    """Reserve collective commands, including unclear ones, before model routing."""
    # A named award can mention the thread in its reason.
    target_clause = re.split(r"\s+for\s+", text, maxsplit=1, flags=re.I)[0]
    return bool(
        re.search(r"\b(?:give|award|grant|reward)\b", target_clause, re.I)
        and re.search(r"\b(?:points?|pts?)\b", target_clause, re.I)
        and re.search(r"\b(?:everyone|everybody|anyone|each|every|all|people|members|participants?|commenters?)\b", target_clause, re.I)
        and re.search(r"\b(?:thread|commented|replied|commenters?|participated|responded)\b", target_clause, re.I)
    )


def parse_thread_award(text: str, bot_user_id: str) -> tuple[int, str] | None:
    """Only a direct, tagged command may select the collective recipient set."""
    mention = re.compile(rf"<@{re.escape(bot_user_id)}(?:\|[^>]+)?>")
    if mask_markdown_code(text) != text or not mention.search(text):
        return None
    command = " ".join(mention.sub("", text).strip(" ,.!?").split())
    for pattern in _COMMANDS:
        match = pattern.fullmatch(command)
        if match:
            token = match["number"].lower()
            points = int(token) if token.isdecimal() else _SMALL_NUMBERS.index(token)
            reason = match["reason"] or _REASON
            if (not 0 < points <= 2_147_483_647 or re.search(
                r"\b(?:except|excluding|unless|only|but|instead|if|apart from|other than)\b|[<>]", reason, re.I,
            ) or re.search(_AMOUNT, reason, re.IGNORECASE)):
                return None
            return points, reason
    return None


def _reply_authors(channel: str, thread_ts: str, command_ts: str, requester: str, bot: str):
    """Use author metadata only. No recipient may come from message prose."""
    root = parse_slack_timestamp(thread_ts)
    cutoff = parse_slack_timestamp(command_ts)
    history = get_thread_messages(channel, thread_ts, before_ts=command_ts, max_pages=None, authors_only=True)
    if not history.complete or not any(row["ts"] == thread_ts for row in history):
        raise ValueError("Incomplete Slack thread")
    authors = set()
    app_replies = {}
    for row in history:
        ts = parse_slack_timestamp(row["ts"])
        if ts is None:
            raise ValueError("Missing Slack message timestamp")
        if ts == root or ts >= cutoff:
            continue
        if ts < root or row.get("thread_ts") != thread_ts:
            raise ValueError("Unverified Slack thread")
        user = row.get("user")
        subtype = row.get("subtype")
        if user in (bot, "USLACKBOT"):
            continue
        if row.get("bot_id") or row.get("app_id") or row.get("is_bot") or subtype == "bot_message":
            if (channel.startswith("C") and subtype in (None, "", "bot_message", "file_share", "thread_broadcast")
                    and isinstance(user, str) and re.fullmatch(r"[UW][A-Z0-9]+", user)):
                if app_replies.setdefault(row["ts"], user) != user:
                    raise ValueError("Conflicting Slack reply authors")
            continue
        if subtype not in (None, "", "file_share", "thread_broadcast", "me_message"):
            continue
        if not isinstance(user, str) or not re.fullmatch(r"[UW][A-Z0-9]+", user):
            raise ValueError("Unverified Slack reply author")
        if user != requester:
            authors.add(user)
    return authors, app_replies


async def thread_commenters(backend, *, workspace, channel, thread_ts, command_ts, requester, bot, actor_profile_id):
    native, app_replies = await asyncio.to_thread(_reply_authors, channel, thread_ts, command_ts, requester, bot)
    profiles: dict[str, BridgeRecipient] = {}
    aliases = {}
    for message_ts, sender in app_replies.items():
        member = await resolve_thread_award_recipient(
            backend, workspace=workspace, channel=channel, thread_ts=thread_ts,
            message_ts=message_ts, sender=sender,
        )
        if member is None:
            continue
        previous = profiles.setdefault(member.profile_id, member)
        if previous.slack_user_id != member.slack_user_id:
            raise ValueError("Inconsistent Slack alias for a Chat commenter")
        alias = member.slack_user_id
        if alias:
            if aliases.setdefault(alias, member.profile_id) != member.profile_id:
                raise ValueError("Conflicting Chat profiles for a Slack commenter")
            native.discard(alias)
    targets: list[str | BridgeRecipient] = sorted(native)
    for profile_id, member in sorted(profiles.items()):
        if profile_id != actor_profile_id and member.slack_user_id != requester:
            targets.append(member)
    return targets
