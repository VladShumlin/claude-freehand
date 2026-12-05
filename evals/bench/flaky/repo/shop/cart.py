from decimal import Decimal

from shop import pricing


class Cart:
    def __init__(self, items=[]):
        self.items = items

    def add(self, sku: str, qty: int = 1) -> None:
        self.items.append((sku, qty))

    def total(self) -> Decimal:
        return sum((pricing.price(sku) * qty for sku, qty in self.items), Decimal("0"))
