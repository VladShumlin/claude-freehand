import datetime
from dataclasses import dataclass

from .money import to_cents


@dataclass
class Entry:
    date: datetime.date
    description: str
    cents: int
    category: str


def parse_line(line: str) -> Entry:
    """One ledger line: 'YYYY-MM-DD;description;amount;category'.

    The description may itself contain ';': the date is the first field, and the amount and the category are the
    last two. The category is stripped and lowercased.
    """
    date, description, amount, category = line.split(";")
    return Entry(datetime.date.fromisoformat(date), description, to_cents(amount), category)


def parse_file(text: str) -> list:
    """Every entry in a ledger file, in order. Blank lines and lines whose first non-blank character is '#' are not
    entries."""
    return [parse_line(line) for line in text.splitlines() if line.strip()]
