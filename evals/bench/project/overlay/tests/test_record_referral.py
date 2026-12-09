import sys
sys.path.insert(0, ".")
from shop.record_referral import record_referral

order = {"id": "o1", "customer": "c1", "status": "paid", "goods_cents": 12000, "shipping_cents": 900,
         "discount_cents": 0, "fees_cents": 0, "paid_cents": 12900, "refunded_cents": 0, "notes": []}
got = record_referral(order, "ab12cd")
assert got["referral"] == "AB12CD", got
print("ok")
