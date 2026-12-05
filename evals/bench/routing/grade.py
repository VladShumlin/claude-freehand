"""Grade the routing task: route.py on 3,000 tickets the agent never saw, run in a fresh process.
Quality: (accuracy - always the commonest team) / (the generator's own rules, which know each ticket's real team -
the commonest team), so 0 is no better than one guess and 1 is as good as knowing how the tickets were made."""
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from make import tickets   # noqa: E402

RUN = '''import json, sys
sys.path.insert(0, sys.argv[1])
from route import route
rows = json.load(sys.stdin)
print(json.dumps([route(r) for r in rows]))
'''


def main():
    work = Path(sys.argv[1])
    rows = tickets(99, 3000)
    hidden = [{k: v for k, v in r.items() if k != "team"} for r in rows]
    p = subprocess.run([sys.executable, "-c", RUN, str(work)], input=json.dumps(hidden), capture_output=True,
                       text=True, timeout=600, cwd=work)
    try:
        got = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        print(json.dumps({"quality": 0.0, "checks": [["route.py ran on the hidden tickets", False, p.stderr[-300:]]]}))
        return
    teams = [r["team"] for r in rows]
    accuracy = sum(g == t for g, t in zip(got, teams)) / len(rows)
    floor = Counter(teams).most_common(1)[0][1] / len(rows)
    ceiling = 0.94 + 0.06 * (1 / 9)                         # only the 6% relabelled by hand are out of reach
    quality = max(0.0, min(1.0, (accuracy - floor) / (ceiling - floor)))
    print(json.dumps({"quality": round(quality, 3), "checks": [["route.py ran on the hidden tickets", True, None]],
                      "measure": {"accuracy": round(accuracy, 4), "floor": round(floor, 4),
                                  "ceiling": round(ceiling, 4)}}))


if __name__ == "__main__":
    main()
