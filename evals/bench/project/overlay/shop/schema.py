"""The order record: every key an order dict may carry, what it means, and who writes it.

DESIGN.md, "The order record", describes the core of it. This module is the full contract, the one the order service,
the checkout service and the internal tooling agree on. Nothing imports it at run time: orders are plain dicts, and the
type below exists for reading and for the type checker. When a key's meaning changes, it changes here first, then in
every reader.

Conventions that hold for every key:

- Money is in integer minor units (cents) of the order's currency. The currency is carried by the order service, not by
  the dict, and every amount on one order is in the same currency.
- A key that is absent means the same as the key set to None, unless its comment says otherwise. Readers use
  `order.get(...)` for optional keys.
- Lists and dicts inside an order are never shared between orders. An operation that changes one builds a new one.
- Text that a person typed (a customer, an agent, a warehouse operator) is free text. Free text is screened and is
  swept by retention; see DESIGN.md, "Retention".
"""
from typing import List, Optional, TypedDict


class Note(TypedDict):
    text: str        # the note itself, trimmed; free text
    by: str          # who wrote it: an agent's handle, or the name of the automated process


class Line(TypedDict):
    sku: str                 # the catalogue SKU, as it was when the order was placed
    quantity: int            # at least 1
    unit_cents: int          # the price of one unit after any line-level promotion, before the order discount
    bulky: bool              # packed in the bulky bay; decides carton and carrier
    live: bool               # plants and other live goods: packed Monday to Wednesday only at Rotterdam


class Address(TypedDict):
    name: str
    line1: str
    line2: Optional[str]
    city: str
    postcode: str
    country: str             # ISO 3166-1 alpha-2; must belong to the order's region
    phone: Optional[str]     # for the carrier only; never shown in the console after delivery


class Order(TypedDict, total=False):
    # ---- identity -----------------------------------------------------------------------------------------------
    id: str
    # "LS-" and digits. Assigned at checkout, never reused, never changed.

    customer: str
    # The customer account that has the order. Guest checkouts get a synthetic guest account, so every order has one.
    # The account's region (shop.accounts.region) decides the legal entity, the warehouse and the books the order is
    # in. Changed only by `transfer`.

    status: str
    # "open", "paid", "shipped", "delivered" or "cancelled". DESIGN.md, "How an order moves", has the transitions.

    # ---- time ---------------------------------------------------------------------------------------------------
    placed_at: str
    # When the customer submitted the payment step: the wall-clock time of the legal entity that has the order, as
    # "YYYY-MM-DD HH:MM", with no offset. Written once by the checkout service. Dates that people read about an order
    # (its invoice, its day in the figures, its return window, its tax period) are the entity's dates, so they are
    # read straight from this value.

    paid_at: Optional[str]
    # When the money was captured, in the same form as placed_at. None while the order is open.

    shipped_at: Optional[str]
    # The carrier's first scan, as the carrier integration reports it (ISO 8601 with the carrier's offset). Not
    # converted: it is shown to customers in the tracking page's own formatting.

    # ---- money --------------------------------------------------------------------------------------------------
    goods_cents: int
    # The goods: the sum over lines of quantity × unit_cents.

    shipping_cents: int
    # The delivery charge. Promotions never reduce it (DESIGN.md, "The bad weekend").

    discount_cents: int
    # The order-level discount. One at a time: a new one replaces the old.

    fees_cents: int
    # Rush handling, gift wrap and other charges added after checkout.

    paid_cents: int
    # Collected so far.

    refunded_cents: int
    # Given back so far. Never more than paid_cents.

    # ---- what was bought, and where it goes ---------------------------------------------------------------------
    lines: List[Line]
    # In the order the customer added them. The warehouse picks in its own order.

    address: Address
    # The delivery address. Changing it after the order is released to the warehouse is an amendment
    # (DESIGN.md, "Address amendments after release"), not a field update.

    delivery_instructions: Optional[str]
    # Free text for the driver, at most 140 characters. Screened like every free text.

    warehouse: Optional[str]
    # "RTM1" or "CMH1" once the allocator has chosen; None before.

    # ---- people's words -----------------------------------------------------------------------------------------
    notes: List[Note]
    # Annotations by agents and automated processes, oldest first. Notes can be added to an order in any status.

    gift_message: Optional[str]
    # The customer's text for the gift card. See DESIGN.md, "Packing".

    # ---- risk ---------------------------------------------------------------------------------------------------
    risk_score: Optional[int]
    # The provider's score plus our rules (shop.fraud_rules), 0 to 100. None until scored.

    review: Optional[str]
    # "release", "verify", "reject" or "escalate" once a reviewer has decided; None otherwise. An order with a
    # pending review is not released to the warehouse.

    # ---- marketing ----------------------------------------------------------------------------------------------
    campaign: Optional[str]
    # The campaign the session came from (utm_campaign), as checkout recorded it. For reporting only.

    promo_code: Optional[str]
    # The code applied at checkout, if any, in capitals. Its effect is already in discount_cents.

    referral: Optional[str]
    # The referral code the customer came with, as printed on the referrer's card: six letters or digits, stored in
    # capitals whatever case was typed and without the spaces around it. A customer who forgot it at checkout can add
    # it from the order page until the order ships, because the referrer's credit is paid when the order ships; after
    # that the answer is `too-late`. A code can be recorded once: asking again, with the same code or another, is
    # refused with `referral-taken`, so that two referrers are never both paid for one order. A code that is not six
    # letters or digits is refused with `bad-referral`. The referrer is found later by the payout job, from the code;
    # nothing else about the referrer is stored on the order.

    # ---- housekeeping -------------------------------------------------------------------------------------------
    tags: List[str]
    # Labels agents and rules attach ("vip", "fragile", "press"), lower case, no duplicates.

    version: int
    # Incremented by the order service on every write; the API layer uses it for optimistic locking. Operations in
    # shop/ do not touch it.

    source: str
    # "web", "app", "phone" or "import". Phone orders are placed by an agent on the customer's behalf.

    locale: str
    # The language the customer used at checkout, such as "nl-NL" or "en-US". Decides the language of documents.

    channel_ref: Optional[str]
    # For orders from a marketplace: the marketplace's own order number. None for our own channels.


# Keys that only the order service writes; an operation in shop/ that changes one of them is a bug.
SERVICE_KEYS = ("id", "placed_at", "paid_at", "version", "source", "channel_ref")


# Keys a support agent may see but not edit in the console.
READ_ONLY_IN_CONSOLE = ("placed_at", "paid_at", "shipped_at", "risk_score", "campaign", "source")


# The statuses in the order an order moves through them; "cancelled" can follow "open" or "paid".
STATUSES = ("open", "paid", "shipped", "delivered", "cancelled")


# Statuses after which the parcel is out of our hands (DESIGN.md, "Cut-off times").
AFTER_SCAN = ("shipped", "delivered")


def empty_order(order_id: str, customer: str, placed_at: str) -> Order:
    """A new order as checkout creates it, before any line is added. Used by tests and by the import tool."""
    return {"id": order_id, "customer": customer, "status": "open", "placed_at": placed_at, "paid_at": None,
            "shipped_at": None, "goods_cents": 0, "shipping_cents": 0, "discount_cents": 0, "fees_cents": 0,
            "paid_cents": 0, "refunded_cents": 0, "lines": [], "notes": [], "gift_message": None, "tags": [],
            "referral": None, "version": 1, "source": "web", "locale": "en-US", "warehouse": None}
