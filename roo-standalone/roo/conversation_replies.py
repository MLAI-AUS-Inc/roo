"""Application-owned capability facts and replies; no external effects.

Committee agenda execution is not integrated in this release. A02 must replace
this explicit contract when an authorized agenda backend is introduced. Routing
resource hints select a truthful reply; they cannot enable writes or attest
completion. Generic model prose is never used as an execution receipt.
"""
from __future__ import annotations

import html
import re
import unicodedata

from .request_context import RequestContext


# Draft/formatting objects are not Slack destinations. Explicit Slack markers
# still take precedence, so "the draft channel" cannot use this exception.
_TEXT_OBJECT = (
    r"(?:(?:a|an|the|this|that|my|your|our)\s+)?"
    r"(?:drafts?|replies|reply|answers?|responses?|messages?|lists?|strings?|"
    r"sentences?|documents?|text|summaries|summary)(?![\w-])"
)
_DESTINATION_LANGUAGE = re.compile(
    r"<\#|(?<!\w)\#[\w-]+|\b(?:channels?|dms?|direct\s+messages?)\b"
    r"|(?:https?://)?(?:[\w-]+\.)?slack\.com/(?:archives|client|messages|app_redirect)\b"
    r"|(?:https?://)?join\.slack\.com/|slack://"
    r"|\b(?:post|repost|put|submit)\b"
    r"[^.!?]{0,120}"
    rf"(?:\b(?:in|to|on|via)\s+(?=\S)(?!{_TEXT_OBJECT})|\b(?:there|elsewhere|instead)\b)"
    r"|\b(?:send|share|move|switch)\b"
    r"[^.!?]{0,120}"
    rf"(?:\b(?:to|into|in)\s+(?=\S)(?!{_TEXT_OBJECT})|\b(?:there|elsewhere|instead)\b)"
    r"|\b(?:go|head)\s+(?:to|into|over\s+there)\b"
    r"|(?<![\w.])(?:try|join|rejoin)\s+(?:(?:the|our|this|that)\s+)?"
    rf"(?!{_TEXT_OBJECT})[\w-]+\s+(?:for|to)\b",
    re.IGNORECASE,
)


def _current_conversation(context: RequestContext) -> str:
    if context.channel_id and re.fullmatch(r"[CG][A-Z0-9]+", context.channel_id):
        return f"We're already in <#{context.channel_id}>."
    if context.channel_id and re.fullmatch(r"D[A-Z0-9]+", context.channel_id):
        return "We can continue in this DM."
    return "We can continue in this conversation; its channel details aren't verified."


def enforce_destination_policy(reply: str, text: str, context: RequestContext) -> str:
    """Keep destination-bearing general replies application-owned.

    This path has no verified alternative destinations. Catalog channel names,
    user text, history and model prose cannot establish one. Conservatively
    replace channel references and posting/moving advice rather than guessing
    which part of the model's prose is a verified referral. Domain executors
    retain their own authorized resource contracts.
    """
    normalized = unicodedata.normalize("NFKC", html.unescape(reply))
    normalized = "".join(c for c in normalized if unicodedata.category(c) != "Cf")
    if not _DESTINATION_LANGUAGE.search(normalized):
        return reply

    if "agenda" in text.casefold():
        return render_unsupported_agenda(text, context)
    return (
        _current_conversation(context) + "\n\n"
        "I can't verify a different Slack destination for this request. We can continue here."
    )


def render_unsupported_agenda(text: str, context: RequestContext) -> str:
    """Keep the requester's available discussion text, without inventing a save."""
    earlier = None
    # Evidence selection is for quoting a draft, not resolving authority or intent.
    # Never inherit another participant's goal as the requester's proposed item.
    for turn in reversed(context.evidence):
        if turn.speaker_id == context.requester_id and "agenda" in turn.text.casefold():
            earlier = turn.text
            break
    location = _current_conversation(context)
    def quote(source):
        excerpt = html.escape(source[:3000], quote=False)
        result = "\n".join("> " + line for line in excerpt.splitlines())
        return result + ("\n(Source text truncated.)" if len(source) > 3000 else "")
    quoted = "Current request:\n" + quote(text)
    if earlier and earlier != text:
        quoted += "\n\nEarlier discussion text you supplied:\n" + quote(earlier)
    return (
        location + "\n\n"
        "I can't edit or verify a committee agenda because Roo has no agenda integration. "
        "I haven't saved an agenda item or obtained an agenda link.\n\n"
        "Proposed discussion text only, not saved:\n" + quoted
    )
