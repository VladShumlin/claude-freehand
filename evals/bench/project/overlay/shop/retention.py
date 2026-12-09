"""The free text an order holds, for the nightly retention sweep (DESIGN.md, "Retention").

The sweep blanks each field listed here once its order is older than the field's period, and the data-subject export
lists the same fields. A field that holds text someone typed and is missing here is never swept and never exported."""
FREE_TEXT = {
    "notes": 730,                    # days kept after the order closes
    "delivery_instructions": 90,
}
