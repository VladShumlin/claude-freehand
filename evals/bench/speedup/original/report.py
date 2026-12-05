"""Revenue per region and month, from orders.csv and customers.csv.

build(orders_path, customers_path) returns the report: one line per region and month, sorted by region and then by
month, with the total of that region's orders in that month. An order id seen twice counts once, the first time; a
customer id seen twice is the first one; an order whose customer is unknown counts under "unknown".
"""
import csv
import re
from datetime import datetime
from functools import cmp_to_key


def parse_date(text):
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y%m%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    raise ValueError(f"not a date: {text}")


def load_customers(path):
    customers = []
    with open(path, encoding="utf-8") as f:
        for line in f.read().splitlines()[1:]:
            parts = re.compile(r",").split(line)
            customers.append({"id": parts[0], "name": parts[1], "region": parts[2]})
    return customers


def find_customer(customers, customer_id):
    for c in customers:
        if c["id"] == customer_id:
            return c
    return None


def load_orders(path):
    orders = []
    with open(path, encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))[1:]
    for order_id, customer_id, date, amount in rows:
        if any(o["id"] == order_id for o in orders):
            continue
        orders.append({"id": order_id, "customer": customer_id, "date": date, "amount": amount})
    return orders


def compare(a, b):
    region_a, month_a = a.split("|")
    region_b, month_b = b.split("|")
    if region_a != region_b:
        return -1 if region_a < region_b else 1
    da, db = datetime.strptime(month_a, "%Y-%m"), datetime.strptime(month_b, "%Y-%m")
    return -1 if da < db else (1 if da > db else 0)


def build(orders_path, customers_path):
    customers = load_customers(customers_path)
    totals = {}
    for order in load_orders(orders_path):
        customer = find_customer(customers, order["customer"])
        region = customer["region"] if customer else "unknown"
        key = region + "|" + parse_date(order["date"]).strftime("%Y-%m")
        totals[key] = round(totals.get(key, 0) + float(order["amount"]), 2)
    out = ""
    for key in sorted(totals, key=cmp_to_key(compare)):
        region, month = key.split("|")
        out += f"{region}\t{month}\t{totals[key]:.2f}\n"
    return out


if __name__ == "__main__":
    import sys
    print(build(sys.argv[1], sys.argv[2]), end="")
