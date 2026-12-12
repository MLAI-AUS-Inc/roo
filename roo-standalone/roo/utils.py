from datetime import datetime
from zoneinfo import ZoneInfo
from .config import get_settings

def get_current_date():
    """Get the current date in the configured timezone."""
    settings = get_settings()
    tz = ZoneInfo(settings.TIMEZONE)
    return datetime.now(tz).date()

def get_current_datetime():
    """Get the current datetime in the configured timezone."""
    settings = get_settings()
    tz = ZoneInfo(settings.TIMEZONE)
    return datetime.now(tz)

def get_default_self_booking_date(today=None):
    """A dateless self-booking means today, or tomorrow after the space closes."""
    from .coworking_dates import default_booking_date

    return default_booking_date(
        today or get_current_date(),
        get_current_datetime().hour,
        get_settings().COWORKING_CLOSING_HOUR,
    )
