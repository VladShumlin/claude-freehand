"""Lines the support console shows about an order."""
from datetime import date, datetime

MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def placed_label(order):
    """'Placed 14 Mar 2025, 09:30'."""
    placed = datetime.strptime(order["placed_at"], "%Y-%m-%d %H:%M")
    return f"Placed {placed.day} {MONTHS[placed.month - 1]} {placed.year}, {placed:%H:%M}"


def age_days(order, today):
    """Whole days since the order was placed; `today` is 'YYYY-MM-DD' in the calendar of the order's entity."""
    return (date.fromisoformat(today) - date.fromisoformat(order["placed_at"][:10])).days
