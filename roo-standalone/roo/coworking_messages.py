"""Shared Roo copy and action identifiers for coworking flows."""

NO_FOOD_REMINDER = "Reminder: no food is permitted in the coworking space."
COMMITTEE_BOOKING_REQUIRED = "committee_booking_required"
COMMITTEE_BOOKING_REQUIRED_MESSAGE = (
    "MLAI coworking at Stone & Chalk requires a committee member on site "
    "on weekends and Melbourne public holidays. "
    "No committee member has booked for that date yet."
)


def coworking_reminders(committee_check_in_required: bool) -> str:
    if committee_check_in_required:
        return f"{NO_FOOD_REMINDER}\nPlease check in with the committee when you arrive."
    return NO_FOOD_REMINDER
