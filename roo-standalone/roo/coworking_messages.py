"""Shared Roo copy and action identifiers for coworking flows."""

import re

NO_FOOD_REMINDER = "Reminder: no food is permitted in the coworking space."
COMMITTEE_BOOKING_REQUIRED = "committee_booking_required"
COMMITTEE_BOOKING_REQUIRED_MESSAGE = (
    "MLAI coworking at Stone & Chalk requires a committee member on site "
    "on weekends and Melbourne public holidays. "
    "No committee member has booked for that date yet."
)


def coworking_reminders(
    committee_check_in_required: bool,
    *,
    channel_id: str | None = None,
    in_channel: bool = False,
) -> str:
    if not committee_check_in_required:
        return NO_FOOD_REMINDER
    channel = "the coworking channel"
    if channel_id and re.fullmatch(r"[CG][A-Z0-9]+", channel_id):
        channel = "this channel" if in_channel else f"<#{channel_id}>"
    return (
        f"{NO_FOOD_REMINDER}\n"
        "A committee member will open the space. If you’re planning to arrive early, "
        f"drop a message in {channel} to check what time they’ll be there."
    )
