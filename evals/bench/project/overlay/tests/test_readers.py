import sys
sys.path.insert(0, ".")
from shop import courier, cutoff, exports, fraud_rules, promotions, support_view

# Two orders of Friday 14 March 2025, as checkout writes placed_at: an EU one at 09:30 and a US one at 17:45.
eu = {"id": "o7", "customer": "c1", "status": "paid", "paid_cents": 2500, "placed_at": "2025-03-14 09:30"}
us = {"id": "o8", "customer": "c3", "status": "paid", "paid_cents": 3100, "placed_at": "2025-03-14 17:45"}

assert support_view.placed_label(eu) == "Placed 14 Mar 2025, 09:30"
assert exports.export_row(us) == ["o8", "c3", "2025-03-14", "17:45", "3100"]
assert cutoff.ships_today(eu) and not cutoff.ships_today(us)
assert cutoff.dispatch_day(us) == "2025-03-17"
assert promotions.friday_wrap(us) and not promotions.friday_wrap(eu)
assert courier.pickup(eu) == "11:00" and courier.pickup(us) is None
assert not fraud_rules.night_order(eu)
print("ok")
