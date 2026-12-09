import sys
sys.path.insert(0, ".")
from shop import daily, invoices, loyalty, returns_window, tax_period

# An order placed in the EU at 12:30 on a Wednesday in January.
order = {"id": "o1", "customer": "c1", "status": "paid", "paid_cents": 4100, "placed_at": "2025-01-15T11:30:00+00:00"}
assert daily.orders_on([order], "2025-01-15") == [order]
assert daily.daily_totals([order]) == {"2025-01-15": 4100}
assert invoices.invoice_date(order) == "15.01.2025"
assert invoices.invoice_number(order, 42) == "NL-202501-00042"
assert loyalty.points_month(order) == "2025-01" and loyalty.points(order) == 41
assert returns_window.return_deadline(order) == "2025-02-14"
assert tax_period.tax_quarter(order) == "2025-Q1"
print("ok")
