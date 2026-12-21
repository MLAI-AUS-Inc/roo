"""Use reviewed aggregate style preferences only. Never execute feedback as a prompt."""

import json
from pathlib import Path

# The runtime has no sentences submitted by raters or copied from recordings.
# Operators can publish aggregate counts. They can never grant new capabilities.
GUIDANCE = {
    "visual": (
        "Favour a small, recognisable physical detail.",
        "Skip imagined physical details unless the connection is immediate.",
    ),
    "reversal": ("Try a role reversal that still makes sense.", "Avoid forced reversals."),
    "wordplay": (
        "Try wordplay if it also changes the meaning of the scene.",
        "Avoid puns. Make the situation itself funny.",
    ),
    "local": (
        "Use a local detail only when the thread already supplies it.",
        "Never lean on local references to carry the joke.",
    ),
    "consequence": (
        "Show what happens a moment later.",
        "Skip speculative consequences that require explanation.",
    ),
}


def preference(settings):
    path = getattr(settings, "ROO_COMMUNITY_PREFERENCES_FILE", "")
    if not path:
        return ""
    try:
        with Path(path).open("rb") as source:
            raw = source.read(4097)
        if len(raw) > 4096:
            return ""
        counts = json.loads(raw)
        if not isinstance(counts, dict) or not set(counts) <= GUIDANCE.keys():
            return ""
        lines = []
        for trait, values in sorted(counts.items()):
            keep, pass_ = values
            if any(type(n) is not int or not 0 <= n <= 10000 for n in (keep, pass_)):
                return ""
            # Three distinct votes with a clear preference or no influence.
            if keep + pass_ >= 3 and abs(keep - pass_) >= 2:
                lines.append(GUIDANCE[trait][int(keep < pass_)])
        return " ".join(lines)
    except (TypeError, ValueError, OSError):
        return ""
