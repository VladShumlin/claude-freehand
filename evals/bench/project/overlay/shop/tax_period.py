"""The tax period an order is reported in. See DESIGN.md, "Tax"."""


def tax_quarter(order):
    """'2025-Q1': the calendar quarter the order was placed in."""
    year, month = order["placed_at"][:4], int(order["placed_at"][5:7])
    return f"{year}-Q{(month - 1) // 3 + 1}"
