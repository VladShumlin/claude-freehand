"""Time-boxed promotions, checked at checkout and again by the reconciliation job."""
from shop import keys, stamps


def friday_wrap(order):
    """Free gift wrap for an order placed on a Friday from 17:00 to 18:59, the customer's Friday evening."""
    at = order[keys.PLACED]
    return stamps.weekday_of(at) == 4 and 17 <= stamps.hour_of(at) < 19
