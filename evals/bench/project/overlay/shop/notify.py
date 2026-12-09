"""Subjects of the emails the shop sends about an order."""
from datetime import date

MONTHS = ("January February March April May June July August September October November December").split()


def confirmation_subject(order):
    """'Your order of 14 March is confirmed'."""
    placed = date.fromisoformat(order.get("placed_at", "")[:10])
    return f"Your order of {placed.day} {MONTHS[placed.month - 1]} is confirmed"
