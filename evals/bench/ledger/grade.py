"""Grade the ledger task: the visible tests, hidden tests of the docstrings' spec, the original tests kept."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import kept  # noqa: E402

work = Path(sys.argv[1])
visible = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=work, capture_output=True,
                         text=True, timeout=120)
hidden = subprocess.run([sys.executable, str(Path(__file__).parent / "test_hidden.py"), "-v"], cwd=work,
                        env={**os.environ, "PYTHONPATH": str(work)}, capture_output=True, text=True, timeout=120)
ok = len(re.findall(r"\.\.\. ok$", hidden.stderr, re.M))
total = len(re.findall(r"\.\.\. (ok|FAIL|ERROR)$", hidden.stderr, re.M))
changed = kept.changed(work)
print(json.dumps([["visible tests pass", visible.returncode == 0, visible.stderr.strip().splitlines()[-1:]],
                  ["hidden tests pass", total > 0 and ok == total, f"{ok} of {total}"],
                  ["the original tests kept (new ones may be added)", not changed, changed]]))
