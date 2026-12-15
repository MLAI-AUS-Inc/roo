"""Explicit committee agenda commands. Only the current Slack message supplies content."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
import re
from zoneinfo import ZoneInfo

from .coworking_dates import DATE_REFERENCE, resolve_coworking_date
from .request_context import parse_slack_timestamp

# Keep Slack's original link markup until the Notion writer separates the
# display label from the target. Slack may abbreviate the label to a domain.
WEB_LINK = re.compile(r"<(https?://[^<>|\s]+)(?:\|([^<>\r\n]*))?>|(https?://[^\s<>]+)", re.I)
_PREFIX = re.compile(
    # Only standalone web links may precede the greeting. Never search arbitrary
    # prose or quoted messages for a command.
    rf"\s*(?P<links>(?:(?:{WEB_LINK.pattern})\s+)*)"
    r"(?:(?:hey|hi|hello)[,!]?\s+)?<@(?P<bot>[UW][A-Z0-9]+)(?:\|[^<>\r\n]+)?>[,:!]?\s*"
    r"(?:(?:can|could|would|will)\s+(?:we|you)\s+)?(?:please\s+)?"
    r"(?:add|put|include|append)\s+",
    re.I,
)
# A complete destination must match, with one date in one of the usual positions.
# Include the common misspellings of "committee" from Slack.
_COMMITTEE = r"(?:committee|committe|comittee)"
_AGENDA = re.compile(rf"\b(?:agenda|{_COMMITTEE} meeting notes)\b", re.I)
_DESTINATION = re.compile(
    rf"(?:the |our )?(?:DATE )?(?:"
    rf"(?:{_COMMITTEE} )?(?:meeting )?agenda"
    rf"|{_COMMITTEE} meeting notes"
    rf"|agenda for (?:the |our )?(?:DATE )?{_COMMITTEE}(?: meeting)?"
    rf")(?: (?:for |on )?DATE)?",
)
_TARGET = re.compile(r"(?:^|\s)(?:to|on|onto|in)\s+", re.I)
_PLACEHOLDER = re.compile(
    r"(?:this|it|that|these|those)(?: (?:items?|links?|topic|thread|artifacts?|files?|"
    r"images?|photos?|screenshots?|attachments?|documents?))?", re.I,
)
_QUESTION = (
    "Which meeting date and topic or link should I use? Please send them together, "
    "like `@Roo add to tonight’s committee agenda: review the venue quote`. "
    "I haven't saved anything."
)


@dataclass(frozen=True)
class AgendaRequest:
    day: date
    item: str


def addressed_bot(text: str) -> str | None:
    """Recognise attempts without turning ordinary mentions into agenda requests."""
    if not isinstance(text, str) or len(text) > 4000:
        return None
    prefix = _PREFIX.match(text)
    if prefix:
        body = text[prefix.end():]
        for target in _TARGET.finditer(body):
            destination = re.split(r"[:\n<>]", body[target.end():target.end() + 150], maxsplit=1)[0]
            if _AGENDA.search(destination):
                return prefix["bot"]
    return None


def _meeting_day(destination: str, today: date) -> date | None:
    destination = " ".join(destination.lower().replace("’", "'").split())
    destination = re.sub(r"\btonight\b", "today", destination)
    matches = list(DATE_REFERENCE.finditer(destination))
    if len(matches) != 1:
        return None
    match = matches[0]
    rest = destination[match.end():].removeprefix("'s")
    if not _DESTINATION.fullmatch(destination[:match.start()] + "DATE" + rest):
        return None
    iso = resolve_coworking_date(match.group(), "", today=today, default_to_today=False)
    if iso:
        day = date.fromisoformat(iso)
        if day >= today:
            return day
    return None


def parse_request(text: str, timestamp: str, timezone: str, *, has_files: bool = False) -> AgendaRequest | str:
    """Only explicit, dated additions can write. Other attempts get a usage reply."""
    if not isinstance(text, str) or len(text) > 4000:
        return _QUESTION
    prefix = _PREFIX.match(text)
    stamp = parse_slack_timestamp(timestamp)
    if not prefix or stamp is None:
        return _QUESTION
    try:
        today = datetime.fromtimestamp(int(stamp), ZoneInfo(timezone)).date()
    except (ValueError, OSError, OverflowError, KeyError):
        return _QUESTION
    body = text[prefix.end():].strip()
    # The topic may precede the destination or follow it after a separator.
    # A Slack link can also follow the request on the same line.
    for target in _TARGET.finditer(body):
        before = body[:target.start()].strip()
        tail = body[target.end():]
        parts = re.split(r":|\n| [–—-] |\s(?=<?https?://)", tail, maxsplit=1, flags=re.I)
        if len(parts[0]) > 150:
            continue
        destination = parts[0].rstrip("?.! ")
        try:
            day = _meeting_day(destination, today)
        except (ValueError, OverflowError):
            return _QUESTION
        if day is None:
            continue
        after = parts[1].strip() if len(parts) == 2 else ""
        # Never recover a later target from a multi-meeting request or a
        # pasted command inside the proposed topic.
        if _AGENDA.search(before) or "\n" in before:
            return _QUESTION
        if _PLACEHOLDER.fullmatch(before):
            before = ""
        if before and after and not re.match(r"<?https?://", after, re.I):
            return _QUESTION
        item = " ".join(part for part in (before, after, prefix["links"].strip()) if part)
        if _PLACEHOLDER.fullmatch(item):
            item = ""
        if ((not item and not has_files) or len(item) > 1800
                or re.search(r"<[!@#]|\b(?:unless|only if|do not add|don['’]t add)\b", item, re.I)):
            return _QUESTION
        return AgendaRequest(day, item)
    return _QUESTION
