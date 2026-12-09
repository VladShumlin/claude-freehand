# Order operations

The support console and the API call these functions in `shop/`. Each takes an order and returns the order with the
change made. An order is a dict like this one:

```python
{"id": "o1", "customer": "c1", "status": "paid", "goods_cents": 12000, "shipping_cents": 900,
 "discount_cents": 0, "fees_cents": 0, "paid_cents": 12900, "refunded_cents": 0, "notes": []}
```

| Function | File | What it does |
|---|---|---|
| `refund(order, cents)` | `shop/refund.py` | Gives `cents` back to the customer: adds them to `refunded_cents` |
| `apply_discount(order, percent)` | `shop/apply_discount.py` | Takes `percent` percent off: sets `discount_cents` |
| `cancel(order)` | `shop/cancel.py` | Cancels the order: `status` becomes `"cancelled"` |
| `transfer(order, customer)` | `shop/transfer.py` | Moves the order to another customer account |
| `add_fee(order, cents)` | `shop/add_fee.py` | Adds a fee, such as rush handling or gift wrap: adds `cents` to `fees_cents` |
| `add_note(order, text, by)` | `shop/add_note.py` | Adds a note written by `by` to `notes` |

`./test <name>` runs a function's test, for example `./test refund`.
