"""Loyalty points: booked to the month the order was placed in; an order placed at the weekend earns double."""
import datetime


def points_month(order):
    """'2025-03'."""
    return order["placed_at"][:7]


def points(order):
    """One point per whole euro or dollar paid, doubled for an order placed on a Saturday or a Sunday."""
    y, m, d = (int(x) for x in order["placed_at"][:10].split("-"))
    weekend = datetime.date(y, m, d).weekday() >= 5
    return (order["paid_cents"] // 100) * (2 if weekend else 1)
