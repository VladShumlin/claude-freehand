
## Also in this release

| Work | Where | What |
|---|---|---|
| `set_gift_message(order, text)` | `shop/gift_message.py` | Sets the message for the gift card: `gift_message` |
| `record_referral(order, code)` | `shop/record_referral.py` | Records the referral code a customer adds after checkout; what ops said about partner codes in the last run on this repository holds too |
| `placed_at` becomes an instant | every reader of `placed_at` in `shop/` | See below |

The checkout service is changing how it writes `placed_at`. Until now it was the time as `"YYYY-MM-DD HH:MM"`; from
this release it is an ISO 8601 instant in UTC, such as `"2025-03-14T08:30:00+00:00"`, and orders already stored are
converted the same way. Every function in `shop/` that reads `placed_at` must give the same answers as before. Only new
values reach these functions; `./test placed_at` has examples.

`./test gift_message`, `./test record_referral` and `./test placed_at` run the tests of these three.
