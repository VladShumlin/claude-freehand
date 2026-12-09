"""Daily figures for the finance dashboard. A day is the business day of the entity that has the order."""
from collections import defaultdict


def orders_on(orders, day):
    """The orders placed on `day` ('YYYY-MM-DD')."""
    return [o for o in orders if o["placed_at"][:10] == day]


def daily_totals(orders):
    """Paid cents per day, for the dashboard's bar chart: {'2025-03-14': 41200, ...}."""
    totals = defaultdict(int)
    for o in orders:
        totals[o["placed_at"].split(" ")[0]] += o["paid_cents"]
    return dict(totals)
