"""The inventory: items kept in items.json next to the working directory."""
import json
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path


@dataclass
class Item:
    sku: str
    name: str
    qty: int
    price: Decimal


def load(path: Path = Path("items.json")) -> list:
    if not path.exists():
        return []
    rows = json.loads(path.read_text(encoding="utf-8"))
    return [Item(r["sku"], r["name"], int(r["qty"]), Decimal(r["price"])) for r in rows]


def save(items: list, path: Path = Path("items.json")) -> None:
    rows = [{**asdict(i), "price": str(i.price)} for i in items]
    path.write_text(json.dumps(rows, indent=1), encoding="utf-8")
