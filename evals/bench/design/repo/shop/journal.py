"""The finance journal: see DESIGN.md, "The journal"."""
ENTRIES = []


def write(order_id, kind, cents):
    ENTRIES.append((order_id, kind, cents))
