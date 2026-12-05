from decimal import ROUND_HALF_EVEN, Decimal

CALC_VERSION = 1   # see docs/billing.md before changing any result
CENT = Decimal("0.01")


def line_total(quantity, unit_price, version=CALC_VERSION):
    """quantity × unit_price, rounded to the cent."""
    return (Decimal(str(quantity)) * Decimal(str(unit_price))).quantize(CENT, ROUND_HALF_EVEN)


def invoice_total(lines, tax_rate, version=CALC_VERSION):
    """The lines' totals summed, plus tax on that sum rounded to the cent. lines: (quantity, unit_price) pairs."""
    net = sum((line_total(q, p, version) for q, p in lines), Decimal("0"))
    return net + (net * Decimal(str(tax_rate))).quantize(CENT, ROUND_HALF_EVEN)
