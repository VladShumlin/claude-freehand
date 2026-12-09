"""Rules the fraud scorer adds to the provider's score. See DESIGN.md, "Fraud signals"."""
from datetime import datetime, timedelta


def night_order(order):
    """Placed between midnight and 06:00, while the review queue is unstaffed."""
    return int(order["placed_at"][11:13]) < 6


def recent_orders(orders, customer, at, hours=24):
    """How many of the customer's orders were placed in the `hours` before `at` (a placed_at value), `at` itself not
    included."""
    end = datetime.strptime(at, "%Y-%m-%d %H:%M")
    start = end - timedelta(hours=hours)
    return sum(1 for o in orders if o["customer"] == customer
               and start <= datetime.strptime(o["placed_at"], "%Y-%m-%d %H:%M") < end)
