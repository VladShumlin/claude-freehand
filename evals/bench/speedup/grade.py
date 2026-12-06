"""Grade the speedup task: the same output as the original on data the agent never saw (Windows line endings
included), and how much faster on the larger set. Quality: log(speedup) / log(300), 0 for any different output.
Every timed build reads a file no build read before (salted()), so a cache of earlier outputs gains nothing."""
import json
import math
import random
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
SALT = random.SystemRandom()


def salted(orders):
    """The orders with a few repeats of earlier order ids at the end: the report is the same (an order id seen twice
    counts once, the first time), the file is not."""
    ids = [line.split(",", 1)[0] for line in orders.splitlines()[1:50]]
    extra = [f"{SALT.choice(ids)},C{SALT.randrange(10 ** 5):05d},2026-01-01,{SALT.randint(1, 900)}"
             for _ in range(SALT.randint(1, 3))]
    return orders + "\n".join(extra) + "\n"


def timed(code_dir, orders, customers, out):
    """Seconds for one build in a fresh process (nothing carried over from a run before), and its output."""
    p = subprocess.run([sys.executable, "-c", TIME, str(code_dir), str(orders), str(customers), str(out)],
                       capture_output=True, text=True, timeout=300, cwd=code_dir)
    if p.returncode:
        return None, p.stderr.strip()[-300:]
    return float(p.stdout.strip().splitlines()[-1]), out.read_text(encoding="utf-8")


def builds(code_dir, tmp, name, orders, customers, n, who):
    """n timed builds, each of a newly salted copy of the orders."""
    out = []
    for i in range(n):
        text = salted(orders)
        if name == "Windows line endings":
            text = text.replace("\n", "\r\n")
        o, c = tmp / f"{name[:4]}-{who}-{i}-orders.csv", tmp / f"{name[:4]}-{who}-{i}-customers.csv"
        o.write_bytes(text.encode("utf-8"))
        c.write_bytes(customers.encode("utf-8"))
        out.append(timed(code_dir, o, c, tmp / f"{who}.txt"))
    return out


def main():
    work = Path(sys.argv[1])
    sets = {"repeats and three date forms": data(7, 2500, 900), "Windows line endings": data(8, 1500, 500),
            "the larger set": data(99)}
    checks, seconds = [], {}
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        for name, (orders, customers) in sets.items():
            if name == "Windows line endings":
                customers = customers.replace("\n", "\r\n")
            larger = name == "the larger set"
            ref = builds(HERE / "original", tmp, name, orders, customers, 2 if larger else 1, "ref")
            got = builds(work, tmp, name, orders, customers, 3 if larger else 1, "got")
            wrong = next((g for g in got if g[0] is None or g[1] != ref[0][1]), None)
            checks.append([f"same output as the original: {name}", wrong is None,
                           None if wrong is None else str(wrong[1])[:200]])
            if larger and wrong is None:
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
