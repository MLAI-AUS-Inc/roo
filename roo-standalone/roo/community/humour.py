"""Keep a request for a fresh joke independent of the preceding material."""

from pathlib import Path
import re

from .preferences import preference


_STYLE = Path(__file__).resolve().parents[1] / "prompts" / "community_personality.md"

# Only clear, self-contained requests can omit evidence. Leave topic choices,
# references, quotations, constraints and mixed requests for the model to read.
_OPEN_REQUEST = re.compile(
    r"(?:hey )?(?:roo )?(?:try again |one more time )?"
    r"(?:(?:can|could|would) you )?(?:please )?"
    r"(?:(?:tell|give|show) (?:me|us) |(?:what's|what is) )?"
    r"(?:(?:a|another) (?:(?:new|fresh|better) )?|(?:your |the )?(?:best|funniest) )"
    r"(?:joke|one[- ]liner)"
    r"(?: (?:based on|using) what (?:the |this )?community taught you(?: was funny)?)?"
    r"(?: please)?"
)


def open_joke_request(text: str) -> bool:
    """Only call after the normal safety and invitation checks on full context."""
    request = " ".join(text.casefold().replace("’", "'").replace(",", " ").split())
    return bool(_OPEN_REQUEST.fullmatch(request.rstrip(".!?")))


def community_style(settings, *, fresh: bool) -> str:
    style = _STYLE.read_text(encoding="utf-8") + "\n" + preference(settings)
    if fresh:
        style += (
            "\nThis is an open invitation. Start from a completely new premise. "
            "Give only the joke. No callback, score, audience commentary or discussion "
            "of training. A fictional setup is fine. Never imply a real member did anything."
        )
    return style
