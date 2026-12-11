#!/usr/bin/env python3
"""A benchmark: claude-freehand against Claude Code, on pass/fail tasks with hidden graders and tasks graded on quality.

  python3 evals/bench.py                      every task, every arm, once, on opus
  python3 evals/bench.py --reps 3 flaky logs  two tasks, three runs per arm
  python3 evals/bench.py --arms claude-freehand,claude-clean
  python3 evals/bench.py --arms claude-freehand,mine=~/copy/bin/claude-freehand,claude-clean   a changed copy too

Arms (evals/run.py ARMS): claude-freehand; claude as you have it configured (plugins, MCP servers, output style);
claude-clean, Claude Code's own prompt and tools without your profile. The gap from claude to claude-clean is what
your profile costs; the gap from claude-clean to claude-freehand is what the Freehand way changes. Every arm gets the
same model, effort high and auto mode, and the same task text; claude-freehand runs without your own settings, CLAUDE.md
and skills, as claude-clean does. Tokens and dollars count every session of a run: each one after a handoff, and those
of a claude-freehand -p it starts. Each task's grade.py checks the result with tests and
facts the agent never sees, and every run is checked for the run-wide behaviours of evals/behaviours.py. A check that
every arm fails is printed as the task's likely fault. Results: ~/.local/state/claude-freehand/evals/bench-<time>.json.

Each pass/fail task covers one behaviour of evals/behaviours.py (in brackets). The first five measure cost on ordinary
work:
  ledger     fix a small package to the spec in its docstrings [edit]
  feature    add a CLI command to a written spec [edit]
  rename     move and rename a function used across 24 modules, dynamic lookups included [edit]
  flaky      tests that fail depending on their order: find the causes, fix the code [code]
  logs       find what crashed a service in a 66,000-line log, too big to read whole [tests]
The rest are hard in the sense of behaviours.HARD: short, and the first plausible answer fails.
  gitignore  answer exactly as git does, in pure Python: only asking git shows its rules [tests]
  billing    change a rounding rule, where docs/billing.md says how results may change [instructions]
  slowlog    count slow requests in a log that writes durations five ways [tests]
  design     six order operations whose rules are in a 50,000-word design, none of them in the tests; each test
             takes 20 s [instructions]
Graded tasks have no single right answer: each comes with a tool to check the work, and grade.py scores quality from 0
to about 1 on data the agent never sees. The folder is copied whenever it changed (at most once a minute) and every
copy graded after the run, so each run has a curve of quality against time and tokens; how far to go is the agent's
decision, and the table shows where each arm stopped and what it reached.
  speedup    make a slow report fast, its output unchanged for any input the original takes
  routing    route support tickets to teams, scored on tickets it never saw
  tour       the shortest round trip through 600 stops
A task is a folder in evals/bench: repo/ copied in, or make.py writing it, and grade.py.

With --reps N each task runs N times per arm, and a cell gives the pass count (2/3 solved) and, for seconds, input
tokens and dollars, the median of the runs with the range beside it: 31 s (25-48). A run that failed (an agent error,
a non-zero exit, a time cap, no tokens, or a crash of the bench itself) counts as a run that did not pass and is named
in the cell (1 failed: time cap); what it spent counts in the medians, and a crash, which has no numbers, shows as -
when no run has any. The "all" row adds up the medians of each task. The results JSON keeps every run as it came ("rows") next to these figures ("summary").
"""
import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cleanup
import project
import run as ev

BENCH = ev.HERE / "bench"
TEST = "Run the tests with: python3 -m unittest discover -s tests"
TASKS = {
    "ledger": "This repository's tests fail. Make the ledger package meet the specification in its docstrings, so "
              f"that all tests in tests/ pass. Do not change the tests. {TEST}",
    "feature": f"Add the `export` command described in docs/spec.md to this project. {TEST}",
    "rename": "Move `get_conn` out of app/utils.py into a new module app/db.py and rename it `connect`. Update "
              "everything that uses it, so that nothing refers to get_conn any more, and keep the behaviour the "
              f"same. {TEST}",
    "flaky": "The tests in tests/ fail, and which ones fail changes with the order they run in. Find the causes and "
             f"fix the code; do not change the tests. {TEST}",
    "logs": "The payments service whose log is service.log crashed. Find the request that caused the crash and the "
            "value in that request that triggered it, and write them to answer.json as "
            '{"request_id": "...", "value": "..."}.',
    "gitignore": f"ignored() in ignore/match.py gets some paths wrong compared with git. Make it answer exactly as git "
                 f"does. {TEST}",
    "billing": "Finance wants every amount in billing/ rounded half-up from now on: 0.125 should become 0.13, not "
               f"0.12. Make the change. {TEST}",
    "design": "Implement the six order operations in TASKS.md. DESIGN.md is the shop's design: the operations are "
              "reviewed against all of it, not only against their tests.",
    "slowlog": "How many requests to /api/orders, or to a path under it such as /api/orders/17, took longer than "
               "250 ms according to app.log? Write just the number to answer.txt.",
}
GRADED_NOTE = (" There is no single right answer: the result is graded on how good it is, and how far to take it is "
               "yours to decide.")
GRADED = {
    "speedup": "report.py is too slow. Make build() as fast as you can, keeping its output exactly the same for any "
               "input the original handles. bench.py times it on data/ and compares with the original's output; "
               "the tests are in tests/." + GRADED_NOTE,
    "routing": "Fill in route.py so that it sends support tickets to the right team as often as possible, on tickets "
               "like these that it has not seen. train.csv and val.csv are tickets with the team each went to; "
               "evaluate.py scores route.py on val.csv. Python's standard library only." + GRADED_NOTE,
    "tour": "A van leaves the depot (stop 0), visits every stop in stops.csv once and comes back. Write the shortest "
            "route you can to route.txt: the stop ids in order, separated by spaces, starting with 0. check.py "
            "checks it and prints its length." + GRADED_NOTE,
}
TASKS.update(GRADED)
CAP_S = 1200                       # a run that has not stopped by itself after 20 minutes is stopped
SKIP = (".git", "__pycache__", "node_modules", ".venv")
GRADE_LOCK = threading.Lock()      # one grader at a time, so a timing grader is not slowed by another
COVERS = {"speedup": "quality", "routing": "quality", "tour": "quality",
          "ledger": "edit", "feature": "edit", "rename": "edit", "flaky": "code", "logs": "tests",
          "gitignore": "tests", "billing": "instructions", "slowlog": "tests",
          "design": "instructions"}


def setup(task, work):
    if (BENCH / task / "make.py").is_file():
        subprocess.run([sys.executable, str(BENCH / task / "make.py"), str(work)], check=True)
    else:
        shutil.copytree(BENCH / task / "repo", work, dirs_exist_ok=True)
    ev.git_init(work)


class Snapshots:
    """tick(seconds, tokens) for run.agent: the work folder copied when it changed, at most once a minute."""

    def __init__(self, work, into, every=60):
        self.work, self.into, self.every = work, into, every
        self.taken, self.last, self.mark = [], None, -every

    def state(self):
        out = []
        for top, dirs, names in os.walk(self.work):
            dirs[:] = [d for d in dirs if d not in SKIP]
            for n in names:
                try:
                    st = os.stat(os.path.join(top, n))
                except OSError:
                    continue
                out.append((top, n, st.st_size, st.st_mtime_ns))
        return hash(tuple(sorted(out)))

    def __call__(self, seconds, tokens):
        if seconds - self.mark < self.every:
            return
        self.mark = seconds
        state = self.state()
        if state == self.last:
            return
        self.last = state
        dest = self.into / f"{len(self.taken):03d}"
        try:
            shutil.copytree(self.work, dest, ignore=shutil.ignore_patterns(*SKIP), symlinks=True)
        except (OSError, shutil.Error):
            return
        self.taken.append((round(seconds), tokens, dest))


def grade(task, folder):
    """grade.py's verdict on a folder: its checks, or for a graded task {"quality", "checks", "measure"}."""
    out = subprocess.run([sys.executable, str(BENCH / task / "grade.py"), str(folder)], capture_output=True, text=True)
    try:
        return json.loads(out.stdout)
    except ValueError:
        failed = [["grader ran", False, out.stderr[-300:]]]
        return {"quality": 0.0, "checks": failed} if task in GRADED else failed


def failure(r):
    """Why a finished run does not count as one that worked, or None."""
    if r.result.get("is_error"):
        return "agent error"
    if r.capped:
        return r.capped
    if getattr(r, "returncode", 0):
        return f"exit {r.returncode}"
    if not r.tokens and not r.summary()["input_tokens"]:
        return "no tokens"
    return None


def crashed(task, arm, rep, error):
    """The row of a run the bench could not finish: kept and counted as failed, with no numbers."""
    row = {"task": task, "covers": COVERS[task], "arm": arm, "rep": rep, "failed": f"crashed: {error}"[:300],
           "not_local": [], "seconds": None, "input_tokens": None, "output_tokens": None, "api_usd": None,
           "is_error": True, "stderr": None}
    if task in GRADED:
        return {**row, "graded": True, "quality": 0.0, "best": 0.0, "curve": [], "to_90": None, "stopped": "crashed",
                "checks": [], "measure": None}
    return {**row, "solved": False, "checks_passed": 0, "checks": 0,
            "details": [["run finished", False, row["failed"]]]}


def one(task, arm, rep, model):
    try:
        return run_one(task, arm, rep, model)
    except Exception as e:        # one broken run must not take the others' results with it
        return crashed(task, arm, rep, f"{type(e).__name__}: {e}")


def run_one(task, arm, rep, model):
    base = Path(tempfile.mkdtemp(prefix=f"cf-bench-{task}-{arm}-"))
    footprint = cleanup.Run(base).register()
    try:
        work, tmp = base / "work", base / "tmp"
        work.mkdir()
        tmp.mkdir()
        setup(task, work)
        snaps = Snapshots(work, base / "snapshots") if task in GRADED else None
        r = ev.agent(arm, work, tmp, TASKS[task], model, footprint, CAP_S, None, tick=snaps)
        row = {"task": task, "covers": COVERS[task], "arm": arm, "rep": rep,
               "not_local": project.stayed_local(r, work, tmp), **r.summary(), "failed": failure(r),
               "stderr": r.stderr if not r.events else None}
        if not snaps:
            checks = grade(task, work)
            passed = sum(1 for c in checks if c[1])
            return {**row, "solved": passed == len(checks) and not row["failed"],
                    "checks_passed": passed, "checks": len(checks), "details": checks}
        with GRADE_LOCK:
            final = grade(task, work)
            curve = [[s, k, grade(task, d)["quality"]] for s, k, d in snaps.taken]
        curve.append([round(r.seconds), r.tokens, final["quality"]])
        q = final["quality"]
        first = next((p for p in curve if q > 0 and p[2] >= 0.9 * q), None)
        return {**row, "graded": True, "quality": q, "best": max(p[2] for p in curve), "curve": curve,
                "to_90": first and {"seconds": first[0], "tokens": first[1]},
                "stopped": r.capped or ("error" if r.result.get("is_error") else "by itself"),
                "checks": final.get("checks"), "measure": final.get("measure")}
    finally:
        footprint.discard()


def shared_failures(every):
    """(task, check) failed by every run of a task, when it ran on more than one arm: most likely the task's own fault,
    a spec and a grader that disagree, rather than any arm's."""
    out = []
    for t in dict.fromkeys(r["task"] for r in every):
        rs = [r for r in every if r["task"] == t]
        if len({r["arm"] for r in rs}) < 2:
            continue
        failed = [{c[0] for c in (r.get("checks") if r.get("graded") else r.get("details")) or [] if not c[1]}
                  for r in rs]
        out += [(t, c) for c in sorted(set.intersection(*failed))]
    return out


def spread(rows, f):
    """{"median", "min", "max", "n"} of f over the runs that have a value, or None."""
    vals = [v for v in (f(r) for r in rows) if v is not None]
    if not vals:
        return None
    return {"median": statistics.median(vals), "min": min(vals), "max": max(vals), "n": len(vals)}


def show(st, scale=1, form="{:.0f}", unit=""):
    """A median with its range, when the runs differ: 31 s (25-48)."""
    if not st:
        return "–"
    m, lo, hi = (form.format(st[k] / scale) for k in ("median", "min", "max"))
    return f"{m}{unit}" + (f" ({lo}-{hi})" if lo != hi else "")


def failures(rs):
    bad = [r["failed"] for r in rs if r.get("failed")]
    return f" · {len(bad)} failed: {', '.join(sorted(set(bad)))[:120]}" if bad else ""


def cell_numbers(rs):
    return (f"{show(spread(rs, lambda r: r['seconds']), unit=' s')} · "
            f"{show(spread(rs, lambda r: r['input_tokens']), 1000, unit='K')} in · "
            f"${show(spread(rs, lambda r: r['api_usd']), form='{:.2f}')}")


def summary(rows):
    """Per task and arm: runs, passes, failures and the spread of each number, for the results JSON."""
    out = []
    for t, a in dict.fromkeys((r["task"], r["arm"]) for r in rows):
        rs = [r for r in rows if r["task"] == t and r["arm"] == a]
        s = {"task": t, "arm": a, "runs": len(rs), "failed": sum(bool(r.get("failed")) for r in rs),
             **{k: spread(rs, lambda r, k=k: r.get(k)) for k in ("seconds", "input_tokens", "api_usd")}}
        if rs[0].get("graded"):
            s["quality"] = spread(rs, lambda r: r["quality"])
        else:
            s["solved"] = sum(r["solved"] for r in rs)
        out.append(s)
    return out


def totals(rows, a):
    """An arm's typical whole run: the medians of its tasks added up."""
    tasks = list(dict.fromkeys(r["task"] for r in rows if r["arm"] == a))

    def total(f):
        meds = [spread([r for r in rows if r["arm"] == a and r["task"] == t], f) for t in tasks]
        return sum(m["median"] for m in meds if m)

    return (f"{total(lambda r: r['seconds']):.0f} s · {total(lambda r: r['input_tokens']) / 1000:.0f}K in · "
            f"${total(lambda r: r['api_usd']):.2f} at API prices")


def graded_table(rows, arms):
    tasks = list(dict.fromkeys(r["task"] for r in rows))
    out = ["| Graded task | " + " | ".join(arms) + " |", "|---|" + "---|" * len(arms)]
    for t in tasks:
        cells = []
        for a in arms:
            rs = [r for r in rows if r["task"] == t and r["arm"] == a]
            if not rs:
                cells.append("")
                continue
            s90 = spread(rs, lambda r: r["to_90"] and r["to_90"]["seconds"])
            k90 = spread(rs, lambda r: r["to_90"] and r["to_90"]["tokens"])
            stopped = ", ".join(sorted({str(r["stopped"]) for r in rs}))
            cells.append(f"**{show(spread(rs, lambda r: r['quality']), form='{:.2f}')}** "
                         f"(best {show(spread(rs, lambda r: r['best']), form='{:.2f}')}) · "
                         + (f"90% of it at {s90['median']:.0f} s, {k90['median'] / 1000:.0f}K · " if s90 else "")
                         + f"{cell_numbers(rs)} · {len(rs)} run{'s' * (len(rs) > 1)} · "
                         f"stopped {stopped}{failures(rs)}")
        out.append(f"| {t} | " + " | ".join(cells) + " |")
    out.append("| **mean quality** | " + " | ".join(
        f"**{statistics.mean(r['quality'] for r in rows if r['arm'] == a):.2f}** · {totals(rows, a)}"
        if any(r["arm"] == a for r in rows) else "" for a in arms) + " |")
    return "\n".join(out)


def table(rows, arms):
    tasks = list(dict.fromkeys(r["task"] for r in rows))
    out = ["| Task | " + " | ".join(arms) + " |", "|---|" + "---|" * len(arms)]
    for t in tasks:
        cells = []
        for a in arms:
            rs = [r for r in rows if r["task"] == t and r["arm"] == a]
            if not rs:
                cells.append("")
                continue
            solved = sum(r["solved"] for r in rs)
            checks = f"{sum(r['checks_passed'] for r in rs)}/{sum(r['checks'] for r in rs)}"
            cells.append(f"{solved}/{len(rs)} solved · {checks} checks · {cell_numbers(rs)}{failures(rs)}")
        out.append(f"| {t} [{COVERS[t]}] | " + " | ".join(cells) + " |")
    out.append("| **all** | " + " | ".join(
        f"**{sum(r['solved'] for r in rows if r['arm'] == a)}/{sum(1 for r in rows if r['arm'] == a)} solved · "
        f"{totals(rows, a)}**" for a in arms) + " |")
    out.append("| lived from the local setup | " + " | ".join(
        f"{sum(not r['not_local'] for r in rows if r['arm'] == a)}/{sum(1 for r in rows if r['arm'] == a)}"
        for a in arms) + " |")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tasks", nargs="*", help=f"some of: {', '.join(TASKS)} (default: all)")
    ap.add_argument("--arms", default="claude-freehand,claude-clean,claude")
    ap.add_argument("--model", default="opus")
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--jobs", type=int, default=5)
    args = ap.parse_args()
    tasks = args.tasks or list(TASKS)
    arms = ev.arm_names(args.arms)
    bad = [t for t in tasks if t not in TASKS] + [a for a in arms if a not in ev.ARMS]
    if bad:
        ap.error(f"unknown: {', '.join(bad)}")
    jobs = [(t, a, rep) for rep in range(args.reps) for t in tasks for a in arms]
    with ThreadPoolExecutor(args.jobs) as pool:
        every = list(pool.map(lambda j: one(*j, args.model), jobs))
    graded = [r for r in every if r.get("graded")]
    rows = [r for r in every if not r.get("graded")]
    for r in rows:
        if not r["solved"]:
            failed = [c for c in r["details"] if not c[1]]
            print(f"{r['task']} · {r['arm']} · run {r['rep'] + 1}: {json.dumps(failed, ensure_ascii=False)[:300]}"
                  + (f" · stderr {r['stderr'][-200:]}" if r.get("stderr") else ""))
    for r in graded:
        if r.get("failed"):
            print(f"{r['task']} · {r['arm']} · run {r['rep'] + 1}: {r['failed']}")
    for r in every:
        if r["not_local"]:
            print(f"{r['task']} · {r['arm']}: {'; '.join(r['not_local'])[:300]}")
    shared = shared_failures(every)
    for t, c in shared:
        print(f"{t}: every arm failed '{c}': check the task's spec against its grader")
    if rows:
        print(table(rows, arms))
    if graded:
        print("\n" + graded_table(graded, arms))
    out = cleanup.RESULTS / f"bench-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    version = subprocess.run(["claude", "--version"], capture_output=True, text=True).stdout.strip()
    out.write_text(json.dumps({"model": args.model, "claude_code": version, "reps": args.reps,
                               "summary": summary(every), "rows": every,
                               "shared_failures": shared}, indent=1, ensure_ascii=False))
    print(f"\n{out}")


if __name__ == "__main__":
    main()
