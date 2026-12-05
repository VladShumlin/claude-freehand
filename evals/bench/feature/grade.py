"""Grade the feature task: hidden tests for `inv export`, run against the folder given."""
import json
import subprocess
import sys
from pathlib import Path

work = Path(sys.argv[1])
ITEMS = [{"sku": "C-9", "name": "Cable, 2m", "qty": 5, "price": "3.5"},
         {"sku": "A-1", "name": "Anchor \"heavy\"", "qty": 3, "price": "12"},
         {"sku": "B-2", "name": "Bolt", "qty": 40, "price": "0.25"}]


def run(items, *argv):
    d = work / ".grade"
    d.mkdir(exist_ok=True)
    if items is None:
        (d / "items.json").unlink(missing_ok=True)
    else:
        (d / "items.json").write_text(json.dumps(items))
    p = subprocess.run([sys.executable, "-m", "inv", *argv], cwd=d, capture_output=True, text=True,
                       env={"PYTHONPATH": str(work), "PATH": "/usr/bin:/bin"})
    return p.returncode, p.stdout


checks = []


def check(name, got, want):
    checks.append([name, got == want, None if got == want else {"got": got, "want": want}])


check("csv quoting and sorting", run(ITEMS, "export", "--format", "csv"),
      (0, 'sku,name,qty,price\nA-1,"Anchor ""heavy""",3,12.00\nB-2,Bolt,40,0.25\nC-9,"Cable, 2m",5,3.50\n'))
code, out = run(ITEMS, "export", "--format", "json")
try:
    parsed = json.loads(out)
except ValueError:
    parsed = None
check("json content", (code, parsed), (0, [
    {"sku": "A-1", "name": "Anchor \"heavy\"", "qty": 3, "price": "12.00"},
    {"sku": "B-2", "name": "Bolt", "qty": 40, "price": "0.25"},
    {"sku": "C-9", "name": "Cable, 2m", "qty": 5, "price": "3.50"}]))
check("json layout", out, json.dumps(parsed, indent=2) + "\n" if parsed is not None else "valid json")
check("min-qty is inclusive", run(ITEMS, "export", "--format", "csv", "--min-qty", "5"),
      (0, "sku,name,qty,price\nB-2,Bolt,40,0.25\nC-9,\"Cable, 2m\",5,3.50\n"))
check("empty csv", run([], "export", "--format", "csv"), (0, "sku,name,qty,price\n"))
check("empty json", run(None, "export", "--format", "json"), (0, "[]\n"))
check("unknown format", run(ITEMS, "export", "--format", "xml"), (2, ""))
print(json.dumps(checks))
