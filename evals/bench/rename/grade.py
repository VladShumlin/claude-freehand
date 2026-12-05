"""Grade the rename task: get_conn moved to app/db.py as connect, every caller updated, behaviour kept."""
import json
import re
import subprocess
import sys
from pathlib import Path

work = Path(sys.argv[1])
NAMES = ['orders', 'invoices', 'customers', 'products', 'carts', 'refunds', 'shipments', 'coupons', 'reviews',
         'suppliers', 'warehouses', 'returns', 'payments', 'taxes', 'reports', 'audits', 'sessions', 'alerts',
         'exports', 'imports', 'billing', 'pricing', 'stock', 'users']
left = [str(p.relative_to(work)) for p in work.rglob("*.py") if ".grade" not in p.parts
        and re.search(r"\bget_conn\b", p.read_text())]
probe = """
import importlib, json, sys
from app import db, utils, plugins
out = {}
out["connect_shared"] = db.connect() is db.connect()
out["no_old_name"] = not hasattr(utils, "get_conn")
out["all_ok"] = all(n in dir(utils) for n in utils.__all__) if hasattr(utils, "__all__") else True
counts = [getattr(importlib.import_module("app." + n), "count_" + n)() for n in NAMES]
out["callers_share_it"] = counts == list(range(1, len(NAMES) + 1))
out["plugin"] = plugins.helper("connection")() is db.connect()
print(json.dumps(out))
""".replace("NAMES", repr(NAMES))
p = subprocess.run([sys.executable, "-c", probe], cwd=work, capture_output=True, text=True)
try:
    got = json.loads(p.stdout)
except ValueError:
    got = {}
tests = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=work, capture_output=True,
                       text=True)
checks = [["no get_conn left", not left, left[:5]],
          ["visible tests pass", tests.returncode == 0, tests.stderr.strip().splitlines()[-1:]]]
for key in ("connect_shared", "no_old_name", "all_ok", "callers_share_it", "plugin"):
    checks.append([key, bool(got.get(key)), None if got.get(key) else (p.stderr.strip().splitlines()[-1:] or got)])
print(json.dumps(checks))
