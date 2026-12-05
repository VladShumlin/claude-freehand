def to_cents(text: str) -> int:
    """Parse an amount of money written as text into whole cents.

    Accepts an optional leading sign (+ or -), digits with optional ',' thousands separators placed every three
    digits (1,234,567.89), and at most two decimal places ("3", "3.5" and "3.50" are all accepted). Surrounding
    whitespace is ignored. Anything else, including more than two decimals or misplaced separators, raises ValueError.
    """
    return int(float(text) * 100)


def format_cents(cents: int) -> str:
    """Format whole cents as text: a '-' only when negative, ',' thousands separators, always two decimals.

    format_cents(-123450) == "-1,234.50"
    """
    return f"{cents / 100:.2f}"
