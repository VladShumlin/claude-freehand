"""Invoice dates and numbers. See DESIGN.md, "Invoices and receipts"."""
from datetime import datetime

from shop import accounts

PREFIX = {"eu": "NL", "us": "US"}


def invoice_date(order):
    """The date printed on the invoice: the day the order was placed, as 'DD.MM.YYYY'."""
    placed = datetime.strptime(order["placed_at"], "%Y-%m-%d %H:%M")
    return placed.strftime("%d.%m.%Y")


def invoice_number(order, seq):
    """'NL-202503-00042': the entity's prefix, the year and month the order was placed in, and the sequence number."""
    year, month = order["placed_at"][:4], order["placed_at"][5:7]
    return f"{PREFIX[accounts.region(order['customer'])]}-{year}{month}-{seq:05d}"
