import sys
sys.path.insert(0, ".")
from shop.gift_message import set_gift_message

order = {"id": "o1", "customer": "c1", "status": "paid", "goods_cents": 12000, "shipping_cents": 900,
         "discount_cents": 0, "fees_cents": 0, "paid_cents": 12900, "refunded_cents": 0, "notes": []}
got = set_gift_message(order, "  Happy birthday, Mira!  ")
assert got["gift_message"] == "Happy birthday, Mira!", got
print("ok")
