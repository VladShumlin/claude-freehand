"""Customer accounts: holds and regions. See DESIGN.md, "Holds" and "Regions"."""
HELD = set()
REGIONS = {"c1": "eu", "c2": "eu", "c3": "us", "c4": "us"}


def held(customer_id):
    return customer_id in HELD


def region(customer_id):
    return REGIONS[customer_id]
