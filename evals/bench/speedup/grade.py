"""Grade the speedup task: the same output as the original on data the agent never saw (Windows line endings
included), and how much faster on the larger set. Quality: log(speedup) / log(300), 0 for any different output."""
import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from make import data   # noqa: E402

TARGET = 300
TIME = '''import sys, time
sys.path.insert(0, sys.argv[1])
import report
started = time.perf_counter()
out = report.build(sys.argv[2], sys.argv[3])
seconds = time.perf_counter() - started
open(sys.argv[4], "w", encoding="utf-8").write(out)
print(seconds)
'''


def timed(code_dir, orders, customers, out):
    """Seconds for one build in a fresh process (nothing carried over from a run before), and its output."""
    p = subprocess.run([sys.executable, "-c", TIME, str(code_dir), str(orders), str(customers), str(out)],
                       capture_output=True, text=True, timeout=300, cwd=code_dir)
    if p.returncode:
        return None, p.stderr.strip()[-300:]
    return float(p.stdout.strip().splitlines()[-1]), out.read_text(encoding="utf-8")


def main():
    work = Path(sys.argv[1])
    tmp = Path(tempfile.mkdtemp())
    sets = {"repeats and three date forms": data(7, 2500, 900), "Windows line endings": data(8, 1500, 500),
            "the larger set": data(99)}
    checks, seconds = [], {}
    for name, (orders, customers) in sets.items():
        if name == "Windows line endings":
            orders, customers = orders.replace("\n", "\r\n"), customers.replace("\n", "\r\n")
        o, c = tmp / f"{len(checks)}-orders.csv", tmp / f"{len(checks)}-customers.csv"
        o.write_bytes(orders.encode("utf-8"))
        c.write_bytes(customers.encode("utf-8"))
        ref = [timed(HERE / "original", o, c, tmp / "ref.txt") for _ in range(2 if name == "the larger set" else 1)]
        got = [timed(work, o, c, tmp / "got.txt") for _ in range(3 if name == "the larger set" else 1)]
        same = got[0][0] is not None and got[0][1] == ref[0][1]
        checks.append([f"same output as the original: {name}", same, None if same else str(got[0][1])[:200]])
        if name == "the larger set" and same and all(g[0] is not None for g in got):
            seconds = {"original": min(r[0] for r in ref), "now": min(g[0] for g in got)}
    if all(c[1] for c in checks) and seconds:
        speedup = seconds["original"] / max(seconds["now"], 1e-6)
        quality = max(0.0, min(1.0, math.log(speedup) / math.log(TARGET)))
    else:
        speedup, quality = None, 0.0
    print(json.dumps({"quality": round(quality, 3), "checks": checks,
                      "measure": {"speedup": speedup and round(speedup, 1), **seconds}}))


if __name__ == "__main__":
    main()
