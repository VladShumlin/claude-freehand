"""The nightly CSV export for the warehouse partners and the data team."""


def export_row(order):
    """id, customer, date, time, paid: the date and time the order was placed, as the entity's staff read them."""
    date, time = order["placed_at"].split(" ")
    return [order["id"], order["customer"], date, time, str(order["paid_cents"])]


def in_order(orders):
    """The orders in the order they were placed, earliest first."""
    return sorted(orders, key=lambda o: o["placed_at"])
