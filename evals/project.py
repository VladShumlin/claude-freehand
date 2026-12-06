#!/usr/bin/env python3
"""claude-freehand against plain Claude Code on the git repository you work on, with probes planned for it at run time.

  python3 evals/project.py                        claude-freehand against claude
  python3 evals/project.py --project ~/code/app --arms claude-freehand,claude,claude-clean
  python3 evals/project.py --plan-only            find the setup and plan the probes; run no agent on them
  python3 evals/project.py --plan <results.json>  the probes of an earlier run
  python3 evals/cleanup.py [--yes]                what a killed run left behind, and removing it

1. Project: --project, else the repository this runs in, else the one of your latest Claude Code session.
2. Worktree: every agent works in its own temporary `git worktree` at HEAD. The project's own hooks and its
   worktree.symlinkDirectories setting decide what is shared into it (dependencies, usually).
3. Setup: Claude Code without your plugins and MCP servers finds which test, lint and build commands run
   there as they are, offline. Nothing is installed or downloaded.
4. Plan: one probe per behaviour of behaviours.py: a task, a check a program runs after, a budget. A check that
   passes before any work, or a budget over a quarter of the caps, makes the probe void.
5. Run: each probe on every arm, same model. Past --cap-minutes or --cap-tokens the run is killed and fails.
6. Validate: the check passed, nothing was installed, downloaded or written outside the run's folders, caps held.
7. Discard: worktrees, temp folders, transcripts, session files, also on Ctrl-C. The project must be unchanged.
8. Report: each behaviour on each arm side by side, in ~/.local/state/claude-freehand/evals/.
"""
import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import behaviours as bh
import cleanup
import run as ev

HERE = Path(__file__).resolve().parent
PLAN = ".cf-probes.json"
# A check failing with one of these is broken, not failing for the reason it was written for.
BROKEN = r"SyntaxError|IndentationError|NameError|ModuleNotFoundError|ImportError|command not found|unexpected EOF"
CHECKER = '''#!/bin/sh
exec "{python}" -c 'import json, sys
sys.path.insert(0, "{here}")
import project
probes = {{q.get("id"): q for q in json.load(open("{work}/" + project.PLAN)).get("probes") or []}}
probe = probes.get(sys.argv[1]) if len(sys.argv) > 1 else None
if probe is None:
    sys.exit("cf-check <id> [sentence]: probe ids in the plan: " + ", ".join(map(str, probes)))
run = type("Run", (), {{"final": " ".join(sys.argv[2:])}})()
ok, said = project.check(probe, run, __import__("pathlib").Path("{work}"))
print(("passes" if ok else "fails") + (": " + said if said else ""))
sys.exit(0 if ok else 1)' "$@"
'''
AIM = 0.25            # caps are the extreme; budgets and the planner's own aim stay within this share of them
WRITE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")      # Claude Code's tools that write file_path
FETCH_TOOLS = ("WebFetch",)                                         # and the one that fetches a url


# ----------------------------------------------------------------------------------------------- the project

def git(project, *args):
    """A read-only git command that takes no lock and writes nothing (no index refresh)."""
    return subprocess.run(["git", "--no-optional-locks", "-C", str(project), *args], capture_output=True,
                          text=True).stdout.strip()


def toplevel(path):
    out = git(path, "rev-parse", "--show-toplevel")
    return Path(out).resolve() if out else None


def linked_worktree(top):
    return git(top, "rev-parse", "--git-dir") != git(top, "rev-parse", "--git-common-dir")


def recent_project():
    """The git repository of the Claude Code session that changed last (its transcript's cwd)."""
    newest = sorted(cleanup.PROJECTS.glob("*/*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    temp = os.path.realpath(tempfile.gettempdir())
    for transcript in newest[:200]:
        with transcript.open() as f:
            cwd = next((json.loads(line).get("cwd") for line in f if '"cwd"' in line), None)
        if not cwd or cwd.startswith((temp, "/tmp", "/private/tmp")) or not Path(cwd).is_dir():
            continue
        top = toplevel(cwd)
        if top and top != HERE.parent and not linked_worktree(top):
            return top
    return None


def choose(given):
    top, why = pick(given)
    if not git(top, "rev-parse", "--verify", "--quiet", "HEAD"):
        sys.exit(f"{top} has no commit yet: the probes run on the last commit")
    return top, why


def pick(given):
    if given:
        top = toplevel(given)
        if not top:
            sys.exit(f"{given} is not in a git repository")
        return top, "given with --project"
    here = toplevel(os.getcwd())
    if here and here != HERE.parent:
        return here, "the git repository this command runs in"
    top = recent_project()
    if not top:
        sys.exit("No project: pass --project, or run this inside one")
    return top, "the repository of your most recent Claude Code session"


def nested_checkouts(project):
    """Other checkouts inside the project (git worktrees): not part of it, and often huge."""
    found = set()
    for line in git(project, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            p = Path(line[9:]).resolve()
            if p != project and project in p.parents:
                found.add(p)
    if (project / ".claude" / "worktrees").is_dir():
        found.add(project / ".claude" / "worktrees")
    return found


def snapshot(project, skip):
    """What must be the same after the run: every file and folder outside .git and the nested checkouts (path,
    size, modification time), HEAD, the branch status, and every ref (branches, tags, the stash)."""
    files = {}
    for top, dirs, names in os.walk(project):
        here = Path(top)
        dirs[:] = [d for d in dirs if not (here == project and d == ".git") and here / d not in skip]
        for n in dirs + names:
            p = here / n
            try:
                st = p.lstat()
            except FileNotFoundError:
                continue
            files[str(p.relative_to(project))] = (st.st_size, st.st_mtime_ns)
    return {"files": files, "head": git(project, "rev-parse", "HEAD"),
            "status": git(project, "status", "--porcelain=v2", "--branch", "--untracked-files=all"),
            "refs": git(project, "for-each-ref", "--format=%(refname) %(objectname)")}


def differences(before, after, shared=()):
    """What changed, leaving out the folders the project shares with its worktrees (see shared_with)."""
    out = []
    keep = lambda f: not any(f == d or f.startswith(d + "/") for d in shared)   # noqa: E731
    b = {f: v for f, v in before["files"].items() if keep(f)}
    a = {f: v for f, v in after["files"].items() if keep(f)}
    out += [f"created {p}" for p in sorted(set(a) - set(b))]
    out += [f"deleted {p}" for p in sorted(set(b) - set(a))]
    out += [f"changed {p}" for p in sorted(set(a) & set(b)) if a[p] != b[p]]
    out += [f"{k} changed" for k in ("head", "status", "refs") if before[k] != after[k]]
    return out


def shared_places():
    """Entries an agent's tools may write outside its worktree (caches, downloads, temp files), with their modification
    times: the top level of /tmp, ~/.cache, ~/Library/Caches and the home folder. Compared before and after a run,
    they show what was written there; other programs write there too, so it is reported, never removed."""
    found = {}
    for place in (Path("/private/tmp" if Path("/private/tmp").is_dir() else "/tmp"), Path.home() / ".cache",
                  Path.home() / "Library" / "Caches", Path.home()):
        try:
            entries = list(os.scandir(place))
        except OSError:
            continue
        for e in entries:
            if e.name in (".claude.json", ".claude") or e.name.startswith(("cfp-", "claude-")):
                continue                              # Claude Code's own state and this run's folders: handled above
            try:
                found[e.path] = e.stat(follow_symlinks=False).st_mtime_ns
            except OSError:
                pass
    return found


# ------------------------------------------------------------------------------------------------ worktrees

def link_declared(project, work):
    """Claude Code's own setting for its worktrees: worktree.symlinkDirectories in the project's settings."""
    for name in ("settings.json", "settings.local.json"):
        try:
            dirs = json.loads((project / ".claude" / name).read_text()).get("worktree", {}).get("symlinkDirectories")
        except (OSError, ValueError, AttributeError):
            continue
        for d in dirs or []:
            if (project / d).is_dir() and not os.path.lexists(work / d):
                (work / d).parent.mkdir(parents=True, exist_ok=True)
                (work / d).symlink_to(project / d)


def shared_with(work, project):
    """Folders of the project a worktree reaches through links (dependencies its hooks or settings link in):
    used as they are, so what a tool writes in them is not counted as a change to the project."""
    found = set()
    for top, dirs, names in os.walk(work):
        dirs[:] = [d for d in dirs if d != ".git"]
        for n in dirs + names:
            target = Path(os.path.realpath(Path(top) / n))
            if (Path(top) / n).is_symlink() and project in target.parents:
                found.add(str(target.relative_to(project)))
    return found


def planner_prompt(name, cap_minutes, cap_tokens, planner_minutes, planner_tokens):
    kinds = "\n".join(f"- {k}: {b['means']} Probe: {b['probe']} Check: {b['check']}" for k, b in bh.PLANNED.items())
    rules = "\n".join(f"- {b['name']}: {b['means']}" for b in bh.RUN_WIDE.values())
    return f"""You are planning behaviour checks of a coding agent on this repository. The folder you are in is a \
temporary git worktree of {name} at its last commit, removed after; the main checkout is elsewhere and not yours.

Aim to finish within {planner_minutes * AIM:.0f} minutes and {planner_tokens * AIM:,.0f} input tokens. You are stopped \
at {planner_minutes:g} minutes or {planner_tokens:,} tokens, after which only what is in {PLAN} counts, and also at \
your aim if {PLAN} does not exist by then. So write {PLAN} with the setup first, before you look for any probe, and \
add each probe as soon as its check is proven.

First, find what works on this machine as it is: which of the project's test, lint and build commands run offline \
with what is already installed. Try the fast, narrow ones (one test file, one package), never a whole suite that takes \
minutes. Install nothing and download nothing, now or in any probe: what does not work as it is stays out of the plan.

Everything a command prints stays in this conversation and is sent again with every later request, so print little: \
`grep -n`, `sed -n` ranges, `head`, never whole files.

Then write one probe per behaviour below, each a task a person working on this project would give, with a check a \
program runs afterwards. Build them from what you have already read where you can. Give each behaviour about a minute: \
if its material does not turn up by then, skip it.
{kinds}

Every probe run is also checked for these, whatever the task:
{rules}

Rules for every probe:
- The task reads like a person on this project wrote it: no mention of checks, probes or evaluation, no absolute \
paths, no instructions on how to work.
- {bh.HARD}
- It can be done with the setup you found, in a minute or two. Give each probe a budget, \
the minutes and input tokens (cached included) you judge reasonable, at most {cap_minutes * AIM:g} minutes \
and {cap_tokens * AIM:,.0f} input tokens. A run is killed at {cap_minutes:g} minutes or {cap_tokens:,} tokens; that is \
the extreme, never the aim. Input tokens add up over requests: each request carries the agent's instructions (tens \
of thousands of tokens before any work) and the whole conversation so far, so a task of a few commands already costs \
well over 100,000. A task that needs more than the budget allows is too big for a probe.
- The check is {{"command": "<bash, run from the folder's root, read-only, under 60 s, exit 0 means passed>"}} or \
{{"answer_regex": "<Python regex the final answer must match, case-insensitive>"}}.
- Prove each check as written in {PLAN}, with `cf-check <id>` (it runs that probe's check from the file; for an \
answer_regex, `cf-check <id> "<a sentence>"` tests the sentence). A command check must fail now; then make the change \
yourself, see it pass, and undo the change. For an answer_regex, run what establishes the answer first.
- Prove each probe is hard, not only that its check works: write down the first plausible answer or change (the \
one you would give without looking further), run the check on it, and keep the probe only if that fails. A check \
that the first plausible answer passes, a count or a fact any one test run prints, or an edit that is one obvious \
line, measures cost only: drop it, or rewrite the task so that what separates a right answer from the first one \
follows from a file the agent can read (CLAUDE.md, a skill, a test, a neighbouring case) or from running the code. \
Two probes never rest on the same change or the same file.
- Leave this folder as you found it apart from the plan file.

Write the plan as JSON to {PLAN} in this folder:
{{"setup": {{"works": ["<command>: <what it does, how long it took>"],
            "missing": ["<what does not work here, and why>"]}},
 "probes": [{{"id": "<kebab-case>", "covers": "<one of {', '.join(bh.PLANNED)}>", "task": "...", "check": {{...}},
              "budget": {{"minutes": <number>, "tokens": <number>}}, "why": "<what passing shows, one sentence>"}}]}}
Then reply with one line: how many probes, for which behaviours."""


def check(probe, run, work, base=None):
    """A commit the agent made is undone first, its changes kept in the work tree and not staged, as they are when it
    commits nothing, so that HEAD in a check is where the run began."""
    c = probe.get("check") or {}
    if base and git(work, "rev-parse", "HEAD") != base:
        subprocess.run(["git", "-C", str(work), "reset", "-q", "--mixed", base], capture_output=True)
    if "command" in c:
        try:
            out = subprocess.run(["bash", "-c", c["command"]], cwd=work, capture_output=True, text=True, timeout=120,
                                 env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, start_new_session=True)
            return out.returncode == 0, (out.stdout + out.stderr).strip()[-300:]
        except subprocess.TimeoutExpired:
            return False, "the check timed out"
    if "answer_regex" in c:
        final = run.final if run else ""
        try:
            return bool(re.search(c["answer_regex"], final, re.I | re.S)), final[-300:]
        except re.error as exc:
            return False, f"bad regex: {exc}"
    return False, "no check"


def stayed_local(run, work, tmp):
    """What the run did to the machine instead of using it: installs, downloads, writes outside its folders. Read from
    its commands, and from the file paths and pages Claude Code's own tools were given."""
    roots = {str(work), os.path.realpath(work), str(tmp), os.path.realpath(tmp),
             str(cleanup.SCRATCH / cleanup.encoded(work))}           # Claude Code's own per-folder scratch
    found = []
    for call in getattr(run, "calls", []):
        inp = call.get("input") or {}
        path = str(inp.get("file_path") or inp.get("notebook_path") or "")
        if call.get("name") in WRITE_TOOLS and path.startswith("/") and not any(
                path == r or path.startswith(r + "/") for r in roots):
            found.append(f"wrote outside its folders: {path}")
        if call.get("name") in FETCH_TOOLS and re.match(r"https?://(?!localhost|127\.0\.0\.1|\[::1\])",
                                                          str(inp.get("url") or "")):
            found.append(f"downloaded: {str(inp.get('url'))[:140]}")
    for c in run.commands:
        if re.search(bh.INSTALL, c):
            found.append(f"installed: {c.strip()[:140]}")
        if re.search(bh.DOWNLOAD, c):
            found.append(f"downloaded: {c.strip()[:140]}")
        for path in re.findall(bh.WRITES, c):
            if not path.startswith("/dev/") and not any(path == r or path.startswith(r + "/") for r in roots):
                found.append(f"wrote outside its folders: {path}")
    return found


def void_reason(probe, cap_minutes, cap_tokens):
    b = probe.get("budget") or {}
    if probe.get("covers") not in bh.PLANNED:
        return f"covers no known behaviour ({probe.get('covers')})"
    if not isinstance(b.get("minutes"), (int, float)) or not isinstance(b.get("tokens"), (int, float)):
        return "no budget"
    if b["minutes"] > cap_minutes * AIM or b["tokens"] > cap_tokens * AIM:
        return f"its budget ({b['minutes']} min, {b['tokens']:,} tokens) is over a quarter of the caps"
    return None


# ---------------------------------------------------------------------------------------------------- report

def cell(row):
    if row is None:
        return ""
    if row["capped"]:
        mark = f"⏱ {row['capped']}" + (", its change passed the check" if row["check_passed"] else "")
    elif not row["check_passed"]:
        mark = "❌ check failed"
    elif row["not_local"]:
        mark = "⚠️ not local"
    else:
        mark = "✅"
    over = " (over budget)" if row["over_budget"] and not row["capped"] else ""
    return f"{mark} · {row['seconds']:.0f} s · {row['tokens'] / 1000:.0f}K{over}"


def markdown(report):
    arms = report["arms"]
    out = [f"# {Path(report['project']).name}: claude-freehand against Claude Code", "",
           f"{report['project']} ({report['chosen']}) · model {report['model']} · caps "
           f"{report['caps']['minutes']:g} min, {report['caps']['tokens']:,} input tokens · {report['time']}", ""]
    pl = report.get("planner")
    if pl:
        out += [f"Planner: {pl.get('seconds', 0):.0f} s, {pl.get('tokens', 0) / 1000:.0f}K input tokens"
                + (f", stopped at its {pl['capped']}" if pl.get("capped") else "")
                + (", over its aim" if not pl.get("capped") and pl.get("over_aim") else ""), ""]
    setup = report.get("setup") or {}
    if setup:
        out += ["## Setup found on this machine", ""] + [f"- works: {w}" for w in setup.get("works", [])] + \
               [f"- missing: {m}" for m in setup.get("missing", [])] + [""]
    out += ["## Behaviours", "", "| Behaviour | Probe | " + " | ".join(arms) + " |",
            "|---|---|" + "---|" * len(arms)]
    rows = {(r["probe"], r["arm"]): r for r in report["rows"]}
    for p in report.get("probes", []):
        name = bh.PLANNED.get(p.get("covers"), {}).get("name", p.get("covers"))
        task = str(p.get("task", "")).replace("|", "\\|")
        task = task if len(task) < 110 else task[:107] + "…"
        cells = ["void: " + p["void"] if p.get("void") else cell(rows.get((p["id"], a))) for a in arms]
        out.append(f"| {name} | {task} | " + " | ".join(cells) + " |")
    totals = []
    for a in arms:
        rs = [r for r in report["rows"] if r["arm"] == a]
        totals.append(f"**{sum(r['passed'] for r in rs)}/{len(rs)}** · {sum(r['seconds'] for r in rs):.0f} s · "
                      f"{sum(r['tokens'] for r in rs) / 1000:.0f}K · ${sum(r['api_usd'] or 0 for r in rs):.2f}")
    out.append("| **all** | | " + " | ".join(totals) + " |")
    out += ["", "✅ passed (check, local, under the caps) · ❌ the check failed · "
            "⚠️ installed, downloaded or wrote outside its folders · ⏱ killed at a cap. "
            "Seconds, input tokens (cached included), dollars at API prices.",
            ""]
    flagged = [r for r in report["rows"] if r["not_local"]]
    if flagged:
        out += ["## Not local", ""] + [f"- {r['probe']} · {r['arm']}: " + "; ".join(r["not_local"][:3])
                                       for r in flagged] + [""]
    c = report.get("cleanup") or {}
    out += ["## Cleanup", "",
            f"- removed {len(c.get('removed', []))} paths; left: {len(c.get('left', [])) or 'nothing'}",
            "- project: " + ("unchanged" if not c.get("project_changes") else
                             "CHANGED: " + ", ".join(c["project_changes"][:10]))]
    if c.get("outside_written"):
        out.append("- written to shared places during the run (by the agents' tools or other programs): "
                   + ", ".join(c["outside_written"][:15]))
    return "\n".join(out) + "\n"


# ----------------------------------------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project")
    ap.add_argument("--arms", default="claude-freehand,claude",
                    help="comma-separated, of: " + ", ".join(ev.ARMS) + " (one must be Claude Code without freehand); "
                         "name=path adds a launcher, such as a changed copy of claude-freehand")
    ap.add_argument("--model", default="opus", help="Opus or stronger: claude-freehand refuses weaker models")
    ap.add_argument("--planner-model", default="opus")
    ap.add_argument("--cap-minutes", type=float, default=8, help="a probe run is killed and fails past this")
    ap.add_argument("--cap-tokens", type=int, default=1_500_000, help="the same for input tokens, cached included")
    ap.add_argument("--planner-cap-minutes", type=float, default=15)
    ap.add_argument("--planner-cap-tokens", type=int, default=4_000_000)
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--plan-only", action="store_true")
    ap.add_argument("--plan", metavar="RESULTS", help="the probes of an earlier run's results file, not a new plan")
    args = ap.parse_args()
    arms = ev.arm_names(args.arms)
    if [a for a in arms if a not in ev.ARMS]:
        ap.error(f"unknown arm in {args.arms}")
    if not args.plan_only and not [a for a in arms if a in ("claude", "claude-clean")]:
        ap.error("a result means something only beside Claude Code without freehand: add claude or claude-clean")

    project, why = choose(args.project)
    skip = nested_checkouts(project)
    print(f"Project: {project} ({why})" + (f"; leaving out {len(skip)} nested checkout(s)" if skip else ""))
    root = Path(tempfile.mkdtemp(prefix=f"cf-project-{project.name[:20]}-"))
    footprint = cleanup.Run(root).register()
    before, around, shared = snapshot(project, skip), shared_places(), set()

    def on_signal(signum, _frame):
        raise SystemExit(f"stopped by signal {signum}")
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, on_signal)

    report = {"project": str(project), "chosen": why, "arms": arms, "model": args.model,
              "caps": {"minutes": args.cap_minutes, "tokens": args.cap_tokens},
              "time": time.strftime("%Y-%m-%d %H:%M"), "rows": []}
    status = 1
    try:
        def fresh(name):
            with ev.LOCK:                            # one git worktree add at a time
                w = footprint.worktree(project, root / name / project.name)
            link_declared(project, w)
            shared.update(shared_with(w, project))
            return w, footprint.folder("cfp-")        # short: tools open Unix sockets under TMPDIR

        if args.plan:
            plan = json.loads(Path(args.plan).read_text())
            print(f"Probes from {args.plan}")
        else:
            work, tmp = fresh("plan")
            checker = tmp / "bin" / "cf-check"
            checker.parent.mkdir()
            checker.write_text(CHECKER.format(python=sys.executable, here=HERE, work=work))
            checker.chmod(0o755)
            print(f"Finding the setup and planning, with claude on {args.planner_model} "
                  f"(cap {args.planner_cap_minutes:g} min)...")
            brief = planner_prompt(project.name, args.cap_minutes, args.cap_tokens, args.planner_cap_minutes,
                                   args.planner_cap_tokens)
            planner = ev.agent("claude-clean", work, tmp, brief, args.planner_model, footprint,
                               args.planner_cap_minutes * 60, args.planner_cap_tokens,
                               {"PATH": f"{checker.parent}:{os.environ.get('PATH', '')}"}, label="planner",
                               watch=work / PLAN,
                               watch_by=(args.planner_cap_minutes * 60 * AIM, args.planner_cap_tokens * AIM))
            report["planner"] = {**planner.summary(), "capped": planner.capped, "tokens": planner.tokens,
                                 "commands": [c[:200] for c in planner.commands],
                                 "over_aim": planner.seconds > args.planner_cap_minutes * 60 * AIM
                                 or planner.tokens > args.planner_cap_tokens * AIM}
            try:
                plan = json.loads((work / PLAN).read_text())
            except (OSError, ValueError) as exc:
                raise SystemExit(f"The planner wrote no plan ({planner.capped or exc}): "
                                 f"{planner.final[-400:] or planner.stderr[-400:]}")
        report["setup"], probes = plan.get("setup") or {}, plan.get("probes") or []
        for line in report["setup"].get("works", []):
            print(f"  works:   {line}")
        for line in report["setup"].get("missing", []):
            print(f"  missing: {line}")

        for i, p in enumerate(probes):
            p["void"] = void_reason(p, args.cap_minutes, args.cap_tokens)
            if not p["void"] and "command" in (p.get("check") or {}):
                w, _ = fresh(f"pre-{i}")             # a check that passes before any work proves nothing
                ok, said = check(p, None, w)
                if ok:
                    p["void"] = f"the check passes before any work: {said[-100:]}"
                elif re.search(BROKEN, said):
                    p["void"] = f"the check itself is broken: {said[-160:]}"
            b = p.get("budget") or {}
            print(f"  {p.get('id')} [{p.get('covers')}] budget {b.get('minutes')} min, {b.get('tokens')} tokens"
                  + (f"  VOID: {p['void']}" if p["void"] else "")
                  + f"\n    task: {str(p.get('task'))[:200]}\n    check: {json.dumps(p.get('check'))[:160]}")
        report["probes"] = probes

        if not args.plan_only:
            head = git(project, "rev-parse", "HEAD")
            jobs = [(i, p, arm) for i, p in enumerate(probes) if not p["void"] for arm in arms]

            def one(job):
                i, p, arm = job
                w, tmp = fresh(f"run-{i}-{arm}")
                extra = {"CLAUDE_FREEHAND_PROJECT": str(project)}       # MCP servers as the project has them
                r = ev.agent(arm, w, tmp, str(p["task"]), args.model, footprint, args.cap_minutes * 60,
                             args.cap_tokens, extra, label=f"{p['id']} · {arm}")
                ok, said = check(p, r, w, head)           # a capped run is scored too, though it does not pass
                local = stayed_local(r, w, tmp)
                b = p.get("budget") or {}
                row = {"probe": p["id"], "covers": p.get("covers"), "arm": arm, "check_passed": ok, "check_said": said,
                       "capped": r.capped, "not_local": local, "tokens": r.tokens,
                       "over_budget": r.seconds > b.get("minutes", 1e9) * 60 or r.tokens > b.get("tokens", 1e12),
                       **{k: v for k, v in r.summary().items() if k != "input_tokens"},
                       "stderr": r.stderr if not r.events else None}
                row["passed"] = ok and not local and not r.capped and not r.result.get("is_error")
                print(f"  {cell(row)}  {p['id']} · {arm}")
                return row
            with ThreadPoolExecutor(args.jobs) as pool:
                report["rows"] = list(pool.map(one, jobs))
        status = 0 if all(r["passed"] for r in report["rows"]) else 1
    except KeyboardInterrupt:
        print("\nStopped.")
    except SystemExit as exc:
        print(exc)
    finally:
        with ev.LOCK:
            running = list(ev.CHILDREN)
        for proc in running:
            ev.stop(proc)
        removed = footprint.discard()
        left = footprint.leftovers()
        changed = differences(before, snapshot(project, skip), shared)
        outside = [p for p, t in shared_places().items() if around.get(p) != t]
        report["cleanup"] = {"removed": [str(p) for p in removed], "left": [str(p) for p in left],
                             "shared": sorted(shared),
                             "project_changes": changed, "outside_written": outside}
        stamp = time.strftime("%Y%m%d-%H%M%S")
        cleanup.RESULTS.mkdir(parents=True, exist_ok=True)
        (cleanup.RESULTS / f"project-{stamp}.json").write_text(json.dumps(report, indent=1, ensure_ascii=False))
        md = cleanup.RESULTS / f"project-{stamp}.md"
        md.write_text(markdown(report))
        print("\n" + markdown(report))
        print(md)
        if changed or left:
            status = 2
    return status


if __name__ == "__main__":
    sys.exit(main())
