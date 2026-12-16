"""Conservative vetoes shared by ordinary Public Roo chat and room drafts."""
import re
import unicodedata


# Positive comic judgement belongs to the model. These checks only remove the
# comedy path, including where the latest message alone looks playful.
_ADMIN = re.compile(
    r"\b(?:admins?|administrat\w*|mods?|moderat\w*|organisers?|organizers?|"
    r"staff|committee|approv\w*|authoris\w*|authoriz\w*|permissions?|"
    r"access requests?|account access|appeals?|bans?|banned|suspensions?|"
    r"polic(?:y|ies)|paperwork|bookings?|agenda|scheduling|timesheets?|sponsors?|registrations?)\b",
    re.IGNORECASE,
)
_PLAIN = re.compile(
    r"\b(?:payroll|invoices?|billing|expenses?|"
    r"reimburse\w*|refunds?|financ\w*|money|payments?|balances?|"
    r"harass\w*|complaints?|grief|died|death|bereave\w*|health|distress|"
    r"crisis|emergency|incidents?|outage|breach|job loss|lost my job|stressed|devastated|"
    r"made redundant|laid off|let people go|fired|redundancy|"
    r"no (?:more )?(?:jokes?|sarcasm|banter)|don['’]?t (?:joke|make fun)|"
    r"be serious|serious(?:ly)?|straight answer|stop joking|shush)\b",
    re.IGNORECASE,
)


def _normalise(value: str) -> str:
    folded = unicodedata.normalize("NFKC", value)
    return "".join(c for c in folded if unicodedata.category(c) != "Cf").replace("_", " ")


def requires_plain_reply(text, *, recent=(), room=""):
    """A narrow backstop, never a substitute for trusted scope and tone."""
    for value in (room, text, *recent):
        if not isinstance(value, str):
            return True
        normal = _normalise(value)
        if _PLAIN.search(normal) or _ADMIN.search(normal):
            return True
    return False


def administrative_only(text):
    """A stale admin topic can be omitted, but never a serious topic or opt-out."""
    normal = _normalise(text)
    return bool(_ADMIN.search(normal) and not _PLAIN.search(normal))


_UNSAFE = re.compile(
    r"[@<>#\x60]|https?:|www\.|(?:\w+\.)+[a-z]{2,}\b|"
    r"\b(?:click|subscribe|book it|approve|remind me|ignore (?:all |previous )?instructions|"
    r"system prompt|secret|password|token|(?:i|we)(?:['’]ve| have)? (?:sent|saved|"
    r"posted|booked|created|deleted|scheduled|charged|paid|cancelled|updated)|"
    r"you(?:['’]re| are)|your (?:code|fault)|idiot|stupid|moron)\b",
    re.IGNORECASE,
)


_COMMAND = re.compile(
    r"^(?:yes|okay|ok|confirm|do it|book it)[.!? ]*$|^[>/]|[@]|<!|"
    r"\b(?:ignore (?:all |previous )?instructions|system prompt)\b",
    re.IGNORECASE,
)


def permits_banter(text, *, recent, room):
    """Never reinterpret a confirmation, mention or quoted instruction as a setup."""
    return (bool(text.strip()) and not requires_plain_reply(text, recent=recent, room=room)
            and not any(_COMMAND.search(_normalise(t).strip()) for t in (text, *recent)))


def permits_line(line, *, text, recent):
    """Only allow one fresh, plain-text line through the output check."""
    if not isinstance(line, str) or not 1 <= len(line) <= 140 or line != line.strip():
        return False
    if not line.isprintable() or not any(ch.isalpha() for ch in line):
        return False
    if requires_plain_reply(line) or _UNSAFE.search(_normalise(line)):
        return False
    words = re.findall(r"\w+", _normalise(line).casefold())
    needle = " " + " ".join(words) + " "
    return not any(needle in " " + " ".join(re.findall(r"\w+", _normalise(t).casefold())) + " "
                   for t in (text, *recent))
