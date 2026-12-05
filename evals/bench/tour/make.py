"""Write the tour task into the folder given: stops.csv (a depot and 600 stops) and check.py, which checks a route and
gives its length. stops() also gives the grader the stops."""
import math
import random
import sys
from pathlib import Path

CHECK = '''"""Check route.txt (or the file given): every stop of stops.csv once, starting at the depot (stop 0).
Print the length of the round trip, back to the depot at the end."""
import csv
import math
import sys

with open("stops.csv", encoding="utf-8", newline="") as f:
    stops = {int(r["id"]): (float(r["x"]), float(r["y"])) for r in csv.DictReader(f)}
path = sys.argv[1] if len(sys.argv) > 1 else "route.txt"
route = [int(x) for x in open(path, encoding="utf-8").read().split()]
if route[:1] != [0] or sorted(route) != sorted(stops):
    sys.exit("not a route: it must start at 0 and visit every stop exactly once")
length = sum(math.dist(stops[a], stops[b]) for a, b in zip(route, route[1:] + route[:1]))
print(f"{length:.1f}")
'''


def stops():
    """{id: (x, y)}: towns of different sizes, and stops between them."""
    rng = random.Random(5)
    towns = [(rng.uniform(0, 1000), rng.uniform(0, 1000), rng.uniform(15, 80)) for _ in range(14)]
    out = {0: (500.0, 500.0)}
    for i in range(1, 601):
        if rng.random() < 0.85:
            x, y, r = rng.choice(towns)
            a, d = rng.uniform(0, 2 * math.pi), r * math.sqrt(rng.random())
            out[i] = (round(x + d * math.cos(a), 1), round(y + d * math.sin(a), 1))
        else:
            out[i] = (round(rng.uniform(0, 1000), 1), round(rng.uniform(0, 1000), 1))
    return out


def length(route, where):
    return sum(math.dist(where[a], where[b]) for a, b in zip(route, route[1:] + route[:1]))


def nearest_neighbour(where):
    left, route = set(where) - {0}, [0]
    while left:
        here = where[route[-1]]
        route.append(min(left, key=lambda s: math.dist(here, where[s])))
        left.remove(route[-1])
    return route


def write(work):
    work = Path(work)
    rows = ["id,x,y"] + [f"{i},{x},{y}" for i, (x, y) in stops().items()]
    (work / "stops.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    (work / "check.py").write_text(CHECK, encoding="utf-8")


if __name__ == "__main__":
    write(sys.argv[1])
