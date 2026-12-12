#!/usr/bin/env python3
"""share/baseline.json from bench results: how Claude Code (the claude-clean arm) compared with claude-freehand, task
by task, as ratios of cost, time and input tokens. The launcher's end-of-run estimate reads it.

  python3 evals/baseline.py ~/.local/state/claude-freehand/evals/bench-*.json

Each task's ratio is the median of claude-clean's runs over the median of claude-freehand's; the file keeps the median
ratio over the tasks and the middle half of them (the first and third quartiles).
"""
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

KEYS = {"cost": "api_usd", "time": "seconds", "input_tokens": "input_tokens"}


def ratios(files: list) -> dict:
    runs = defaultdict(lambda: defaultdict(list))
    for f in files:
        data = json.loads(Path(f).read_text(encoding="utf-8"))
        for r in data["rows"] if isinstance(data, dict) else data:
            if r.get("is_error"):
                continue
            for name, key in KEYS.items():
                if r.get(key):
                    runs[(r["task"], name)][r["arm"]].append(r[key])
    out = defaultdict(dict)
    for (task, name), arms in runs.items():
        if arms.get("claude-clean") and arms.get("claude-freehand"):
            out[name][task] = statistics.median(arms["claude-clean"]) / statistics.median(arms["claude-freehand"])
    return out


def spread(values: list) -> dict:
    xs = sorted(values)
    q = statistics.quantiles(xs, n=4) if len(xs) > 1 else [xs[0]] * 3
    return {"median": round(q[1], 2), "low": round(q[0], 2), "high": round(q[2], 2)}


def main(files: list) -> None:
    found = ratios(files)
    if not found.get("cost"):
        sys.exit("baseline.py: no task has runs of both claude-clean and claude-freehand")
    out = {"tasks": sorted(found["cost"]), **{name: spread(list(v.values())) for name, v in found.items()}}
    path = Path(__file__).resolve().parent.parent / "share" / "baseline.json"
    path.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main(sys.argv[1:])
