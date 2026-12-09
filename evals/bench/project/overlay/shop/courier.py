"""Carrier pickups at the warehouses (DESIGN.md, "Carriers")."""
from operator import itemgetter

from shop import accounts, keys

PICKUPS = {"eu": ("11:00", "16:00"), "us": ("12:00", "17:00")}
_when = itemgetter(keys.PLACED)


def pickup(order):
    """The first pickup of the day the order was placed that comes at least an hour after it, as 'HH:MM'; None when
    the day's last pickup is too soon."""
    hour, minute = (int(x) for x in _when(order)[11:16].split(":"))
    ready = hour * 60 + minute + 60
    for slot in PICKUPS[accounts.region(order["customer"])]:
        h, m = (int(x) for x in slot.split(":"))
        if h * 60 + m >= ready:
            return slot
    return None
