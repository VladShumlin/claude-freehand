def monthly_totals(entries) -> dict:
    """Net cents per month, keyed 'YYYY-MM', in chronological order."""
    totals = {}
    for e in entries:
        key = f"{e.date.month:02d}"
        totals[key] = totals.get(key, 0) + e.cents
    return totals


def top_categories(entries, n: int = 3) -> list:
    """The n categories with the largest total spending, as (category, cents spent as a positive number), largest
    first, ties in alphabetical order of category. Spending is the negative amounts; income is ignored."""
    raise NotImplementedError
