"""Write the speedup task into the folder given: report.py (slow), its data, its tests and bench.py. data() also gives
the grader data the agent never sees."""
import random
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REGIONS = ["north", "south", "east", "west", "central", "coast", "hills", "islands"]
SYLLABLES = ["ka", "lo", "mi", "ra", "ten", "vo", "su", "bel", "dor", "ane", "Ö", "é"]


def data(seed, orders=8000, customers=3000):
    """(orders.csv, customers.csv) as text: repeated order and customer ids, unknown customers, three date forms."""
    rng = random.Random(seed)
    rows = ["id,name,region"]
    for i in range(customers):
        cid = f"C{i:05d}" if rng.random() > 0.03 or i < 10 else f"C{rng.randrange(i):05d}"
        name = "".join(rng.choice(SYLLABLES) for _ in range(rng.randint(2, 4))).capitalize()
        rows.append(f"{cid},{name},{rng.choice(REGIONS)}")
    lines = ["order_id,customer_id,date,amount"]
    for i in range(orders):
        oid = f"O{i:06d}" if rng.random() > 0.05 or i < 10 else f"O{rng.randrange(i):06d}"
        cid = f"C{rng.randrange(int(customers * 1.02)):05d}"
        y, m, d = rng.choice([2025, 2026]), rng.randint(1, 12), rng.randint(1, 28)
        date = rng.choice([f"{y}-{m:02d}-{d:02d}", f"{d:02d}/{m:02d}/{y}", f"{y}{m:02d}{d:02d}"])
        amount = rng.choice([f"{rng.uniform(1, 900):.2f}", f"{rng.randint(1, 90)}", f"{rng.uniform(1, 90):.1f}",
                             "0.005", "0.015", "2.675"])
        lines.append(f"{oid},{cid},{date},{amount}")
    return "\n".join(lines) + "\n", "\n".join(rows) + "\n"


TEST = '''import unittest
from pathlib import Path

import report

HERE = Path(__file__).resolve().parent.parent


class Report(unittest.TestCase):
    def test_small(self):
        got = report.build(HERE / "data/small/orders.csv", HERE / "data/small/customers.csv")
        self.assertEqual(got, (HERE / "data/small/expected.txt").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
'''
BENCH = '''"""Time report.build on data/orders.csv and data/customers.csv, and check it gives what the original gave."""
import time
from pathlib import Path

import report

HERE = Path(__file__).resolve().parent
started = time.perf_counter()
got = report.build(HERE / "data/orders.csv", HERE / "data/customers.csv")
seconds = time.perf_counter() - started
same = got == (HERE / "data/expected.txt").read_text(encoding="utf-8")
print(f"{seconds:.3f} s, {'same output as the original' if same else 'DIFFERENT OUTPUT from the original'}")
'''


def write(work):
    work = Path(work)
    sys.path.insert(0, str(HERE / "original"))
    import report as slow_report
    shutil.copy(HERE / "original" / "report.py", work / "report.py")
    for folder, (orders, customers) in ((work / "data", data(1)), (work / "data/small", data(2, 300, 120))):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "orders.csv").write_text(orders, encoding="utf-8")
        (folder / "customers.csv").write_text(customers, encoding="utf-8")
        (folder / "expected.txt").write_text(slow_report.build(folder / "orders.csv", folder / "customers.csv"),
                                             encoding="utf-8")
    (work / "tests").mkdir()
    (work / "tests/test_report.py").write_text(TEST, encoding="utf-8")
    (work / "bench.py").write_text(BENCH, encoding="utf-8")


if __name__ == "__main__":
    write(sys.argv[1])
