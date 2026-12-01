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
# "#1"/"#42", "post-event" and generic send/move/go-to phrasing are ordinary
# prose; real channel names are caught by _names_known_channel instead.
# "channel"/"DM" count only as a place to go ("in the committee channel", "move
# to DMs", "DM me"), not in explanations ("in a channel", "draft a DM").
_DESTINATION_LANGUAGE = re.compile(
    r"<\#|(?<!\w)\#(?=[^\W\d_])[\w-]+"
    r"|\b(?:in|into|to|on|via|join|try|use)\s+"
    r"(?!(?:a|an|any|each|every|one|some|the|this)\s+(?:slack\s+|public\s+|private\s+)?channel\b)"
    r"(?:[\w-]+\s+){0,2}?channel\b"
    r"|\b(?:in|into|via|over|to|through)\s+(?:the\s+)?(?:dms?|direct\s+messages?)\b"
    r"|\bdm\s+(?:me|us|them|him|her|<@|@)"
    r"|(?:https?://)?(?:[\w-]+\.)?slack\.com/(?:archives|client|messages|app_redirect|docs|team)\b"
    r"|(?:https?://)?join\.slack\.com/|slack://"
    r"|\b(?:post|repost|put|submit)\b(?!-)"
    r"[^.!?]{0,120}"
    rf"(?:\b(?:in|to|on|via)\s+(?=\S)(?!{_TEXT_OBJECT})|\b(?:there|elsewhere|instead)\b)"
    r"|\b(?:send|share|move|switch)\b[^.!?]{0,120}\b(?:there|elsewhere|instead)\b"
    r"|(?<![\w.])(?:try|join|rejoin)\s+(?:(?:the|our|this|that)\s+)?"
    rf"(?!{_TEXT_OBJECT})[\w-]+\s+(?:for|to)\b"
    r"|\b(?:best|right|better|proper)\s+place\s+"
    r"(?:to\s+(?:post|ask|raise|share|discuss)|for\s+(?:this|that|it))\b",
    re.IGNORECASE,
)
_CHANNEL_MENTION = re.compile(r"<\#[A-Z0-9]+\|([\w-]+)>|(?<!\w)\#([\w-]+)")
# Referral verbs the general pattern above doesn't already cover. "go/head to" is
# left out: channel names double as event names ("go to healthhack").
_REFERRAL_CUE = (
    r"(?:\b(?:ask|asking|raise|share|drop|ping|discuss|mention|try|bring)\b[^.!?]{0,60}?\bin"
    r"|\b(?:take|send|forward|move)\b[^.!?]{0,60}?\b(?:to|into))\s+(?:the\s+)?"
)


def _names_known_channel(folded: str, context: RequestContext, text: str, known_channels) -> bool:
    """Catch prose referrals to real channel names the model was shown."""
    meta = context.channel_metadata
    sources = [text, meta.topic or "", meta.purpose or "", *(turn.text for turn in context.evidence)]
    mentioned = {(a or b).casefold() for source in sources for a, b in _CHANNEL_MENTION.findall(source)}
    for name in mentioned | {n.lstrip("#").casefold() for n in (meta.name, *known_channels) if n}:
        if not re.search(r"[^\W\d_]", name):
            continue
        n = re.escape(name)
        # Slug names seen as channel mentions match anywhere. The current channel and
        # skill channels ("general", "healthhack") are also words or event names, so
        # they need a referral cue: "Ask in committee" is caught, "in general" is not.
        if name in mentioned and re.search(r"[-_]", name) and re.search(rf"(?<![\w-]){n}(?![\w-])", folded):
            return True
        if re.search(rf"{_REFERRAL_CUE}{n}(?![\w-])", folded):
            return True
    return False


def _current_conversation(context: RequestContext) -> str:
    if context.channel_id and re.fullmatch(r"[CG][A-Z0-9]+", context.channel_id):
        return f"We're already in <#{context.channel_id}>."
    if context.channel_id and re.fullmatch(r"D[A-Z0-9]+", context.channel_id):
        return "We can continue in this DM."
    return "We can continue in this conversation; its channel details aren't verified."


def enforce_destination_policy(reply: str, text: str, context: RequestContext,
                               known_channels=()) -> str:
    """Keep destination-bearing general replies application-owned.

    This path has no verified alternative destinations. Catalog channel names,
    user text, history and model prose cannot establish one. Conservatively
    replace channel references and posting/moving advice rather than guessing
    which part of the model's prose is a verified referral. Domain executors
    retain their own authorized resource contracts.

    shortcut: names the model was never shown, in plain prose ("Ask in
    invented-support"), are not caught; add a classifier if those appear in logs.
    """
    normalized = unicodedata.normalize("NFKC", html.unescape(reply))
    normalized = "".join(c for c in normalized if unicodedata.category(c) != "Cf")
    if not _DESTINATION_LANGUAGE.search(normalized) and not _names_known_channel(
            normalized.casefold(), context, text, known_channels):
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
