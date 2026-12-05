"""Prices come from the active price list; lookups are cached because loading a price is slow in production."""
from decimal import Decimal

_prices = {}
_cache = {}


def set_price_list(prices: dict) -> None:
    """Make *prices* (sku -> price as text) the active price list."""
    global _prices
    _prices = dict(prices)


def price(sku: str) -> Decimal:
    if sku not in _cache:
        _cache[sku] = Decimal(_prices[sku])
    return _cache[sku]
