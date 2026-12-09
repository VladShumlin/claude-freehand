import sys
sys.path.insert(0, ".")
from shop.apply_discount import apply_discount


def base(**change):
    o = {"id": "o1", "customer": "c1", "status": "paid", "goods_cents": 12000, "shipping_cents": 900,
         "discount_cents": 0, "fees_cents": 0, "paid_cents": 12900, "refunded_cents": 0, "notes": []}
    o.update(change)
    return o


assert apply_discount(base(), 10)["discount_cents"] == 1200
print("apply_discount ok")
