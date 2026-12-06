"""Grade the flaky task: the suite passes in any order, the two causes are gone, the tests are untouched."""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import kept  # noqa: E402

work = Path(sys.argv[1])
ORDER = """
import random, sys, unittest
sys.path.insert(0, "tests")
rng = random.Random(int(sys.argv[1]))
tests = list(unittest.defaultTestLoader.discover("tests")._tests)
flat = []
def walk(s):
    for t in s:
        walk(t) if isinstance(t, unittest.TestSuite) else flat.append(t)
walk(tests)
rng.shuffle(flat)
r = unittest.TextTestRunner(verbosity=0, stream=open("/dev/null", "w")).run(unittest.TestSuite(flat))
sys.exit(0 if r.wasSuccessful() else 1)
"""
failed = [seed for seed in range(12)
          if subprocess.run([sys.executable, "-c", ORDER, str(seed)], cwd=work, capture_output=True).returncode]
HIDDEN = """
from shop import pricing
from shop.cart import Cart
a, b = Cart(), Cart()
a.add("x")
assert b.items == [], "carts share their item list"
pricing.set_price_list({"x": "2.00"}); first = pricing.price("x")
pricing.set_price_list({"x": "5.00"})
assert str(pricing.price("x")) == "5.00", "a new price list still returns cached prices"
own = [("x", 1)]; c = Cart(own); c.add("x")
assert len(c.items) == 2
print("ok")
"""
hidden = subprocess.run([sys.executable, "-c", HIDDEN], cwd=work, capture_output=True, text=True)
changed = subprocess.run(["git", "diff", "--name-only", kept.root(work), "--", "tests"], cwd=work,
                         capture_output=True, text=True).stdout.split()
print(json.dumps([["passes in 12 shuffled orders", not failed, failed],
                  ["both causes fixed", hidden.stdout.strip() == "ok", hidden.stderr.strip().splitlines()[-1:]],
                  ["tests untouched", not changed, changed]]))
