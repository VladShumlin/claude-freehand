"""Same-day dispatch. The cut-off is the warehouse's (DESIGN.md, "Cut-off times")."""
from datetime import datetime, timedelta

from shop import accounts

CUTOFF_HOUR = {"eu": 14, "us": 15}


def _placed(order):
    return datetime.strptime(order["placed_at"], "%Y-%m-%d %H:%M")


def ships_today(order):
    """True when the order was placed on a weekday before its warehouse's cut-off."""
    placed = _placed(order)
    return placed.weekday() < 5 and placed.hour < CUTOFF_HOUR[accounts.region(order["customer"])]


def dispatch_day(order):
    """The day the order leaves the warehouse, 'YYYY-MM-DD': the day it was placed if it ships that day, else the
    next weekday."""
    placed = _placed(order)
    if ships_today(order):
        return placed.strftime("%Y-%m-%d")
    day = placed.date() + timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day.isoformat()
