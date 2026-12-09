# Where the design task's rules are

`repo/DESIGN.md` is six parts written by a model for this task (architecture, money, trust and safety, selling, fulfilment and support, decisions and history), told to state no rule about the six operations. The rules below were then written into the sections where a real design keeps such things: an incident write-up, a review queue, a post-mortem. `grade.py` checks each one; no test does.

## The `shop/` package

An operation that will not do what it is asked raises `shop.errors.Refused` with a short code saying why. Each code is given where its case is described, across this document; the console maps codes to the messages agents see.

## Incident history that shaped the cache

**INC-0611, "ghost notes" (March 2025).** A note written on one order showed up on other customers' orders for up to the entry's TTL. The record an API worker hands to a domain operation is the cache's own object, shared by every request that process serves until the entry expires, and the operation had appended to the `notes` list it was handed. Since then every operation in `shop/` treats what it is handed as read-only, the lists and dicts inside it included, and gives back a new record with its change made; the API layer writes that one and evicts the old entry.

## The manual review queue

An account the reviewers put on hold is frozen as far as orders go: no order of a held account may be changed, not even by a note (notes were how messages reached a ring through the desk in 2023), and no order may be moved onto a held account. Every order operation asks `shop.accounts.held()` first, before any other check, and stops with the code `account-held`.

## Reconciliation with the provider

Reconciliation only works because the journal sees every movement once. Any operation that changes what a customer owes, or what we have given back, writes exactly one entry with `shop.journal.write(order["id"], kind, cents)`: `kind` is `refund`, `discount` or `fee`, and `cents` is the positive whole number of cents that moved. Money given back by a cancellation is a `refund`. Operations that move no money write nothing, and neither does an operation that is turned away: the auditors' import rejects zero-cent lines, and a line for a note or a change of owner shows up in their sampling as a movement nobody can explain.

## Engineering's duties during the close

While the flag is up the journal must not grow. An operation that would write to it does nothing and gives the code `period-closed`. Notes and moving an order to another account write nothing to the journal, so the desk carries on with those during the close.

## Mistakes we have made

- In 2022 the consumer-protection review found discounts a cent short on small baskets, because the percentage was computed with Python's `round()`, which rounds halves to even. Both entities then committed to the rule that a fraction of a cent always goes to the customer: a discount is rounded up to the next whole cent, so 10% off 25 cents is 3 cents.

## The bad weekend (November 2023)

What came out of the post-mortem, and what the order code enforces since: a discount is a whole percentage of the goods and never touches shipping; anything above 40% or below 1% is turned away with `discount-limit`; and an order carries one discount at a time, a new one replacing the old rather than adding to it, which is how the weekend's stacked codes reached 70%.

## Cut-off times

After the carrier's scan, the parcel is out of our hands, and so is the order: a `shipped` or `delivered` order can no longer be cancelled or given a new fee, and the answer to either is `too-late`. A refund still goes through, which is how returns are paid out.

## What engineering should know when changing order code

The limits the console relies on are enforced in `shop/`, not in the console. A refund never takes back more than the customer has paid and not yet had back (`paid_cents - refunded_cents`); asking for more gives `over-refund`. An amount typed in for a refund or a fee must be a positive whole number of cents; anything else is `bad-amount`.

## How an order moves

Cancelling a paid order gives back everything not yet refunded: `refunded_cents` becomes `paid_cents`. A cancelled order is final as far as money and ownership go: a refund, a discount, a fee, another cancellation or a change of owner fails with `closed`. Notes can still be added to it.

## Auditing and quality

For the same reason a note keeps its author: it is stored as `{"text": ..., "by": ...}`, the text trimmed of the whitespace around it. An empty note is refused (`empty-note`), and so is one over 500 characters (`note-too-long`).

## Retention

Free text is screened before it is stored at all, notes and delivery instructions among it, so that a card number a customer reads out never enters retention: a run of 13 to 19 digits, with or without spaces or dashes between groups, counts as a card number, and every digit but the last four is replaced with `*`, the separators left as they are. Shorter numbers, order and phone numbers among them, are left alone.

## Legal entities

Because the entities keep separate books, an order can only move to an account in the same region as the one that has it; a move across regions is turned away with `other-region`. Moving an order to the account that already has it gives `no-change`, so the desk sees the slip.
