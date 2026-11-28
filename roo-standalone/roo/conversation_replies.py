"""Application-owned capability facts and replies; no external effects.

Committee agenda execution is not integrated in this release. A02 must replace
this explicit contract when an authorized agenda backend is introduced. Routing
resource hints select a truthful reply; they cannot enable writes or attest
completion. Generic model prose is never used as an execution receipt.
"""
from __future__ import annotations

import html
import re

from .request_context import RequestContext


def render_unsupported_agenda(text: str, context: RequestContext) -> str:
    """Keep the requester's available discussion text, without inventing a save."""
    earlier = None
    # Evidence selection is for quoting a draft, not resolving authority or intent.
    # Never inherit another participant's goal as the requester's proposed item.
    for turn in reversed(context.evidence):
        if turn.speaker_id == context.requester_id and "agenda" in turn.text.casefold():
            earlier = turn.text
            break
    if context.channel_id and re.fullmatch(r"[CG][A-Z0-9]+", context.channel_id):
        location = f"We're already in <#{context.channel_id}>."
    elif context.channel_id and context.channel_id.startswith("D"):
        location = "We can prepare the item in this DM."
    else:
        location = "We can prepare the item in this conversation."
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

