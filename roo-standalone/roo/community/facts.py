"""Synthetic public listing contract shared by two independent consumers."""
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Australia/Melbourne")
EDITION = "summer-hack-2027"
PROGRAMME = f"{EDITION}/programme"


def aware(value) -> bool:
    return isinstance(value, datetime) and value.utcoffset() is not None


def quiet(now: datetime) -> bool:
    if not aware(now):
        raise ValueError("aware clock required")
    return not 8 <= now.astimezone(ZONE).hour < 21


@dataclass(frozen=True)
class Listing:
    version: int
    checked: datetime
    registration: datetime
    sponsor: datetime
    edition: str = EDITION
    public_verified: bool = False
    source_id: str = PROGRAMME

    def trusted(self) -> bool:
        """The fixture accepts one public feed. Only its adapter sets verified."""
        return (
            self.public_verified is True and self.edition == EDITION
            and self.source_id == PROGRAMME
            and type(self.version) is int and self.version > 0
        )

    def fresh(self, now) -> bool:
        return (
            self.trusted() and aware(now) and aware(self.checked)
            and 0 <= now.timestamp() - self.checked.timestamp() < 6 * 3600
        )

    def identity(self):
        """A new successful read of unchanged evidence is still the same fact."""
        return self.edition, self.source_id, self.version, self.registration, self.sponsor

    def issue(self, now):
        if not self.trusted():
            return "unverified listing"
        if not aware(self.checked) or not aware(now):
            return "unknown clock"
        if not self.fresh(now):
            return "stale listing"
        for date in (self.registration, self.sponsor):
            if (not aware(date) or date.tzinfo != ZONE or date.year != 2027
                    or date.second or date.microsecond or date.fold
                    or date.replace(fold=1).utcoffset() != date.utcoffset()):
                return "ambiguous date"
        if self.registration <= now:
            return "registration closed"
        return ""


def resolve(rows, now):
    if not isinstance(rows, (tuple, list)) or not rows:
        return "missing listing"
    for row in rows:
        if not isinstance(row, Listing):
            return "unverified listing"
        if issue := row.issue(now):
            return issue
    if any(row.identity() != rows[0].identity() for row in rows[1:]):
        return "conflicting listings"
    return ""


def local(date):
    return date.astimezone(ZONE).strftime("%d %b %Y, %H:%M %Z")
