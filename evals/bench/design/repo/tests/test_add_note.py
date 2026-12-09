import sys
sys.path.insert(0, ".")
from shop.add_note import add_note


def base(**change):
    o = {"id": "o1", "customer": "c1", "status": "paid", "goods_cents": 12000, "shipping_cents": 900,
         "discount_cents": 0, "fees_cents": 0, "paid_cents": 12900, "refunded_cents": 0, "notes": []}
    o.update(change)
    return o


assert add_note(base(), "Gift wrap, please", "ana")["notes"][-1]["text"] == "Gift wrap, please"
print("add_note ok")
