"""python3 -m inv <command>: see docs/spec.md."""
import argparse
import sys
from decimal import Decimal

from inv import store


def cmd_list(args) -> int:
    for item in sorted(store.load(), key=lambda i: i.sku):
        print(f"{item.sku}\t{item.name}\t{item.qty}\t{item.price:.2f}")
    return 0


def cmd_add(args) -> int:
    items = [i for i in store.load() if i.sku != args.sku]
    items.append(store.Item(args.sku, args.name, args.qty, Decimal(args.price)))
    store.save(items)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="inv")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list").set_defaults(func=cmd_list)
    add = sub.add_parser("add")
    add.add_argument("sku")
    add.add_argument("name")
    add.add_argument("qty", type=int)
    add.add_argument("price")
    add.set_defaults(func=cmd_add)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
