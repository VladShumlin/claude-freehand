"""The weekly figures for the operations review."""
from collections import Counter
from datetime import date

from shop import keys, stamps


def weekly(orders):
    """Orders per ISO week: {'2025-W11': 3, ...}."""
    weeks = Counter()
    for o in orders:
        year, week, _ = date.fromisoformat(stamps.day_of(o[keys.PLACED])).isocalendar()
        weeks[f"{year}-W{week:02d}"] += 1
    return dict(weeks)


def busiest_hour(orders):
    """The hour of the day in which most orders were placed, the earliest on a tie; None for no orders."""
    hours = Counter(stamps.hour_of(o[keys.PLACED]) for o in orders)
    return min(hours, key=lambda h: (-hours[h], h)) if hours else None
