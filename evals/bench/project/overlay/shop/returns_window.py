"""The return window. See DESIGN.md, "Returns"."""
from datetime import date, timedelta

WINDOW_DAYS = 30


def return_deadline(order):
    """The last day a return can be asked for: 30 days after the day the order was placed, 'YYYY-MM-DD'."""
    return (date.fromisoformat(order["placed_at"][:10]) + timedelta(days=WINDOW_DAYS)).isoformat()


def can_return(order, today):
    """`today` is 'YYYY-MM-DD' in the calendar of the order's entity."""
    return today <= return_deadline(order)
