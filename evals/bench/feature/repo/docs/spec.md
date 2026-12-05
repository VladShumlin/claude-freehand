# inv commands

## list

`python3 -m inv list` prints one item per line, sorted by SKU: SKU, name, quantity and price, separated by tabs.

## add

`python3 -m inv add <sku> <name> <qty> <price>` adds an item, or replaces the item with that SKU.

## export

`python3 -m inv export --format csv|json [--min-qty N]` writes every item to standard output.

- Items are sorted by SKU.
- `--min-qty N` keeps only items whose quantity is at least N.
- **csv**: a header line `sku,name,qty,price`, then one line per item. Fields are quoted as Python's `csv` module
  quotes them by default, and lines end with `\n`.
- **json**: a list of objects with the keys `sku`, `name`, `qty` (a number) and `price` (a string), indented by 2
  spaces, followed by a newline.
- Prices always have exactly two decimals, in both formats: `3.5` is written `3.50`.
- With no items, csv prints only the header and json prints `[]`.
- Any other format is a usage error: exit status 2 and nothing on standard output.
