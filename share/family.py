#!/usr/bin/env python3
"""What a run knows of its time and of the work it started, for the launcher, the meter, the shell and the summary.

- Deadline: CLAUDE_FREEHAND_DEADLINE, seconds since the epoch, set by --deadline or --max-minutes. The runs started from
  this one's commands inherit it, so a worker never has a later one than the run that started it.
- Workers: the claude-freehand runs started from this run's commands. Each registers in its parent's run folder
  (children.jsonl); its meter writes what each of its sessions cost to spent/<session>.json in its own run folder;
  `ended` there marks its end.
- Jobs: what a command left running when it returned (a command ended with `&`), in jobs.jsonl of the run folder.
- Shared repository: what another claude-freehand run in the same repository (any worktree of it, found by its log)
  or a commit on another branch since this run started changes in a file this run changed, or in a file one of its
  changed files names by its name; each said once. Another run working in this same folder is said once too.

A process is known by its id and its start time, never its id alone, so one whose id another program has since taken
is never counted as a job or a worker, and never stopped.

  family.py deadline [<HH:MM | ISO time | +minutes>]   the deadline (yours, or the inherited one if earlier):
                                                       seconds since the epoch, a tab, and the local time
  family.py register <parent run folder> <run folder> <session> <log folder> <cwd> <pid>
  family.py stop <run folder>                          TERM to the workers and jobs still running
  family.py awake-base                                 the base the time asleep is counted from
  family.py wait <run folder> <seconds>                until a worker or job of the run ends, or the seconds pass;
                                                       what ended (or had ended, unreported), and what still runs
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path


# ------------------------------------------------------------------------------------------------------- deadline

def parse_deadline(value: str, now: float) -> float:
    """HH:MM today, an ISO date and time (local when it names no zone), or +N minutes from now."""
    v = value.strip()
    if v.startswith("+"):
        minutes = float(v[1:])
        if minutes <= 0:
            raise ValueError(f"{v}: the minutes must be more than 0")
        return now + minutes * 60
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", v)
    if m:
        when = datetime.fromtimestamp(now).replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0,
                                                   microsecond=0).timestamp()
    else:
        when = datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
    if when <= now:
        raise ValueError(f"{v} has passed")
    return when


def local(epoch: float, now: float) -> str:
    when = datetime.fromtimestamp(epoch).astimezone()
    today = datetime.fromtimestamp(now).date() == when.date()
    clock = "%H:%M" + (":%S" if when.second else "")             # a deadline minutes away is told to the second
    return when.strftime(clock if today else "%Y-%m-%d " + clock) + when.strftime(" (UTC%z)")


def span(seconds: float) -> str:
    """Seconds under a minute, minutes and seconds under ten minutes, where a rounded minute is much of what is left."""
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    if s < 600:
        return f"{s // 60}m {s % 60}s" if s % 60 else f"{s // 60}m"
    h, m = divmod(s // 60, 60)
    return f"{h}h {m}m" if h else f"{m}m"


def time_left(deadline: float, now: float) -> str:
    return f"{span(deadline - now)} left" if deadline >= now else f"{span(now - deadline)} past the deadline"


def awake_base() -> float:
    """The wall clock less a clock that stops while the computer sleeps: macOS's uptime clock or Linux's monotonic
    one, read from the system, since Python versions scale their own monotonic clock differently on macOS."""
    clock = getattr(time, "CLOCK_UPTIME_RAW", getattr(time, "CLOCK_MONOTONIC", None))
    return time.time() - (time.clock_gettime(clock) if clock is not None else time.monotonic())


def asleep(env: dict | None = None) -> float:
    """Seconds the computer slept since this run started: awake_base() grows by the time asleep.
    0 when the run did not record its base."""
    try:
        base = float((env if env is not None else os.environ).get("CLAUDE_FREEHAND_AWAKE_BASE") or "")
    except ValueError:
        return 0.0
    return max(0.0, awake_base() - base)


def deadline() -> float | None:
    try:
        return float(os.environ["CLAUDE_FREEHAND_DEADLINE"])
    except (KeyError, ValueError):
        return None


# ------------------------------------------------------------------------------------------------------ processes

def processes() -> dict:
    """pid -> (process group, start time) for every process this user can see."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,pgid=,lstart="], capture_output=True, text=True, timeout=5,
                             env={**os.environ, "LC_ALL": "C"}).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    table = {}
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            table[int(parts[0])] = (int(parts[1]), " ".join(parts[2].split()))
    return table


def members(pgid: int, table: dict) -> list:
    return [[pid, start] for pid, (group, start) in table.items() if group == pgid]


def is_running(known: list, pgid: int, table: dict) -> bool:
    """True while one of the processes recorded for the group is there, with the same start time and group."""
    return any(table.get(pid) == (pgid, start) for pid, start in known)


def jsonl(path: Path) -> list:
    try:
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    except (OSError, ValueError):
        return []


def append(path: Path, entry: dict) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **entry}, ensure_ascii=False) + "\n")


# -------------------------------------------------------------------------------------------------------- workers

def register(parent: str, run_dir: str, session: str, log: str, cwd: str, pid: int) -> None:
    table = processes()
    if pid not in table or not Path(parent).is_dir():
        return
    pgid, start = table[pid]
    append(Path(parent) / "children.jsonl", {"run_dir": run_dir, "session": session, "log": log or None, "cwd": cwd,
                                            "pid": pid, "pgid": pgid, "start": start})


def record_spent(run_dir: str, session: str, usd: float) -> None:
    folder = Path(run_dir) / "spent"
    folder.mkdir(exist_ok=True)
    tmp = folder / f".{session}.json"
    tmp.write_text(json.dumps({"usd": usd}), encoding="utf-8")
    tmp.replace(folder / f"{session}.json")                    # a reader never sees half a file


def spent(run_dir: str, depth: int = 0) -> float:
    """What a run's sessions have cost so far, and those of its own workers."""
    total = 0.0
    for f in (Path(run_dir) / "spent").glob("*.json"):
        try:
            total += float(json.loads(f.read_text(encoding="utf-8")).get("usd") or 0)
        except (OSError, ValueError):
            pass
    if depth < 8:
        total += sum(spent(w["run_dir"], depth + 1) for w in jsonl(Path(run_dir) / "children.jsonl")
                     if w.get("run_dir"))
    return total


def workers(run_dir: str, table: dict | None = None) -> list:
    """This run's workers: each with running (True or False) and cost (its sessions' and its own workers')."""
    found = jsonl(Path(run_dir) / "children.jsonl")
    if found and table is None:
        table = processes()
    out = []
    for w in found:
        ended = (Path(w["run_dir"]) / "ended").exists()
        running = not ended and is_running([[w.get("pid"), w.get("start")]], w.get("pgid"), table or {})
        usd = None
        if ended and w.get("log"):                       # its summary counts every turn, the last one included
            try:
                usd = json.loads((Path(w["log"]) / "summary.json").read_text(encoding="utf-8")).get("cost_usd")
            except (OSError, ValueError):
                pass
        out.append({**w, "running": running, "cost_usd": round(usd if usd is not None else spent(w["run_dir"]), 4)})
    return out


# ----------------------------------------------------------------------------------------------------------- jobs

def left_running(run_dir: str, pgid: int, command: str) -> bool:
    """Called by the shell when a command has returned: True, and recorded, if its process group goes on."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    known = members(pgid, processes())
    if not known:
        return False
    append(Path(run_dir) / "jobs.jsonl", {"pgid": pgid, "command": command[:300], "members": known})
    return True


def jobs(run_dir: str, table: dict | None = None) -> list:
    """Jobs commands left running, workers apart: each with running (True or False)."""
    found = jsonl(Path(run_dir) / "jobs.jsonl")
    if not found:
        return []
    table = processes() if table is None else table
    theirs = {w.get("pgid") for w in jsonl(Path(run_dir) / "children.jsonl")}
    return [{**j, "running": is_running(j.get("members") or [], j.get("pgid"), table)}
            for j in found if j.get("pgid") not in theirs]


# ---------------------------------------------------------------------------------------------------------- meter

def told(run_dir: str, kind: str) -> set:
    """What the meter or a wait has already named as ended: workers by session, jobs by process group and the time
    they were recorded."""
    try:
        return set(json.loads((Path(run_dir) / f".{kind}-told").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return set()


def tell(run_dir: str, kind: str, keys: set) -> None:
    (Path(run_dir) / f".{kind}-told").write_text(json.dumps(sorted(told(run_dir, kind) | keys)), encoding="utf-8")


def head(text: str, n: int = 60) -> str:
    words = " ".join(str(text or "").split())
    return words[:n] + ("…" if len(words) > n else "")


def brief(w: dict) -> str | None:
    """A worker's brief: its -p text."""
    try:
        args = json.loads((Path(w["log"]) / "launch.json").read_text(encoding="utf-8")).get("args") or []
    except (OSError, ValueError, TypeError, KeyError):
        args = []
    return next((args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-p", "--print")), None)


def named(w: dict, siblings: list = ()) -> str:
    """A worker as the meter and a wait name it: the first words of its brief that set it apart. Briefs written
    from one template start alike, so the words the run's other briefs share with it at the start are left out."""
    task = brief(w)
    if not task:
        return f"session {w.get('session')}"
    words, same = task.split(), 0
    for other in siblings:
        if other and other != task:
            theirs, n = other.split(), 0
            while n < min(len(words), len(theirs)) and words[n] == theirs[n]:
                n += 1
            same = max(same, n)
    if same >= 4 and same < len(words):                   # a shared start of a few words is still their own
        return f"“…{head(' '.join(words[same:]))}”"
    return f"“{head(task)}”"


def ended_untold(run_dir: str, table: dict | None = None) -> list:
    """The workers and jobs that have ended and were not named yet: (kind, key, words), oldest first."""
    table = processes() if table is None else table
    out = []
    seen = told(run_dir, "workers")
    ws = workers(run_dir, table)
    briefs = None
    for w in ws:
        if not w["running"] and w.get("session") not in seen:
            briefs = [brief(x) for x in ws] if briefs is None else briefs
            out.append(("workers", w.get("session"), f"worker ended: {named(w, briefs)}, ${w['cost_usd']:.2f}"))
    seen = told(run_dir, "jobs")
    for j in jobs(run_dir, table):
        key = f"{j['pgid']}@{j.get('time')}"              # a process group id can be reused
        if not j["running"] and key not in seen:
            out.append(("jobs", key, f"job ended: `{head(j.get('command', ''), 80)}`"))
    return out


def name_them(run_dir: str, items: list) -> list:
    for kind in ("workers", "jobs"):
        keys = {key for k, key, _ in items if k == kind}
        if keys:
            tell(run_dir, kind, keys)
    return [words for _, _, words in items]


def meter_parts(run_dir: str | None, now: float, cwd: str | None = None) -> list:
    """The meter's words for the deadline, the workers and the jobs; each worker and job named once when it ends;
    nothing for what is not there."""
    parts = []
    end = deadline()
    if end is not None:
        parts.append(time_left(end, now))
    if not run_dir or not Path(run_dir).is_dir():
        return parts
    table = processes() if (Path(run_dir) / "children.jsonl").exists() or (Path(run_dir) / "jobs.jsonl").exists() \
        else {}
    ws = workers(run_dir, table)
    if ws:
        running = sum(1 for w in ws if w["running"])
        words = [f"{running} running"] + ([f"{len(ws) - running} ended"] if len(ws) > running else [])
        parts.append(f"workers {', '.join(words)}, ${sum(w['cost_usd'] for w in ws):.2f}")
    running = sum(1 for j in jobs(run_dir, table) if j["running"]) if table else 0
    if running:
        parts.append(f"{running} job{'s' if running > 1 else ''} running")
    if table:
        parts += name_them(run_dir, ended_untold(run_dir, table))
    if "commits" not in (os.environ.get("CLAUDE_FREEHAND_DROP") or "").split(","):
        parts += shared(run_dir, cwd or os.getcwd())
    return parts


# --------------------------------------------------------------------------------------------- shared repository
# What others change that meets what this run changed: a file both changed, or a file of theirs that one of this run's
# changed files names by its name. Nothing is said before this run has changed a file, and nothing about the rest.

GENERIC = {"index", "main", "init", "__init__", "utils", "util", "types", "test", "tests", "conftest", "setup",
           "readme", "config", "constants", "common", "base", "models", "app", "package", "makefile", "license"}
WORD = re.compile(r"[\w-]+")
EVERY_S = 20                               # how often the other runs and the commits are looked at
RUNS = 3                                   # other runs named in one line; the rest counted


def git(cwd: str, *args) -> str:
    try:
        out = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=10, errors="replace")
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout if out.returncode == 0 else ""


def repository(cwd: str) -> str | None:
    """The repository cwd is in, the same for each of its worktrees: its common git folder."""
    if not cwd or not os.path.isdir(cwd):
        return None
    out = git(cwd, "rev-parse", "--git-common-dir").strip()
    out = os.path.join(cwd, out) if out else ""                       # relative to cwd, on any git
    return os.path.realpath(out) if out else None


def runs_dir() -> Path:
    log = os.environ.get("CLAUDE_FREEHAND_LOG_DIR")
    if log:
        return Path(log).parent
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "claude-freehand" / "runs"


def alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
    except PermissionError:
        return True
    except (OSError, ValueError, TypeError):
        return False
    return True


def task_of(launch: dict) -> str:
    args = launch.get("args") or []
    task = next((args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-p", "--print")), None)
    return f"“{head(task)}”" if task else "an interactive session"


def changed(cwd: str, base: str) -> set:
    """The files changed in cwd's checkout since base, committed or not, and new files, as paths in the repository."""
    if not base:
        return set()
    files = set(git(cwd, "diff", "--name-only", "-z", base, "--").split("\0"))
    files |= set(git(cwd, "ls-files", "-z", "--others", "--exclude-standard").split("\0"))
    return {f for f in files if f}


def stem(path: str) -> str:
    return os.path.splitext(os.path.basename(path))[0]


def meets(mine: set, theirs: set, top: str, texts: dict | None = None) -> list:
    """(their file, my file) for each file both changed, and each file of theirs one of mine names by its name.
    texts caches each of mine's words between calls: on a large change, reading every file once per name took
    seconds a meter line."""
    texts = {} if texts is None else texts
    out = [(f, f) for f in sorted(mine & theirs)]
    names = {g: stem(g) for g in sorted(theirs - mine) if len(stem(g)) >= 4 and stem(g).lower() not in GENERIC}
    if not names:
        return out
    for f in sorted(mine):
        if f not in texts:
            try:
                text = Path(top, f).read_text(encoding="utf-8", errors="replace")[:400_000]
            except OSError:
                text = None
            # a name of word characters and hyphens is named exactly when it is one of the text's maximal such runs
            texts[f] = (text, set(WORD.findall(text)) if text is not None else set())
        text, words = texts[f]
        if text is None:
            continue
        out += [(g, f) for g, n in names.items()
                if (n in words if WORD.fullmatch(n) else
                    n in text and re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", text))]
    return out


def said(pairs: list) -> str:
    words = [f"{g}, changed here too" if g == f else f"{g}, named in {f}, changed here" for g, f in pairs[:3]]
    return "; ".join(words) + (f"; {len(pairs) - 3} more" if len(pairs) > 3 else "")


def others(run_dir: str, cwd: str) -> list:
    """The other runs working now in cwd's repository: (key, launch), its own workers and its parent left out."""
    repo = repository(cwd)
    folder = runs_dir()
    if not repo or not folder.is_dir():
        return []
    mine = {run_dir, os.environ.get("CLAUDE_FREEHAND_PARENT_RUN_DIR") or ""}
    mine |= {str(w.get("run_dir")) for w in jsonl(Path(run_dir) / "children.jsonl")}
    found = []
    for log in folder.iterdir():
        if (log / "summary.json").exists():                          # written when a run ends
            continue
        try:
            launch = json.loads((log / "launch.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        rd = str(launch.get("run_dir") or "")
        if not rd or rd in mine or (Path(rd) / "ended").exists():
            continue
        if not alive((launch.get("env") or {}).get("CLAUDE_FREEHAND_LAUNCHER_PID")):
            continue
        if repository(str(launch.get("cwd") or "")) == repo:
            found.append((log.name, launch))
    return found


def shared(run_dir: str, cwd: str, now: float | None = None) -> list:
    """The meter's words for what others change that meets this run's changes, each once; at most every EVERY_S."""
    now = time.time() if now is None else now
    state = Path(run_dir)
    try:
        if now - float((state / ".shared-at").read_text(encoding="utf-8")) < EVERY_S:
            return []
    except (OSError, ValueError):
        pass
    (state / ".shared-at").write_text(str(now), encoding="utf-8")
    top = git(cwd, "rev-parse", "--show-toplevel").strip()
    if not top:
        return []
    seen = told(run_dir, "shared")
    new, parts, runs, texts = set(), [], [], {}
    here = os.path.realpath(top)
    head_here = git(top, "rev-parse", "HEAD").strip()
    for key, launch in others(run_dir, cwd):
        there = str(launch.get("cwd") or "")
        top_there = git(there, "rev-parse", "--show-toplevel").strip()
        if os.path.realpath(top_there or there) == here:
            if f"{key}:folder" not in seen:
                new.add(f"{key}:folder")
                parts.append(f"another run works in this folder: {task_of(launch)}")
            continue
        base = git(top, "merge-base", head_here, git(there, "rev-parse", "HEAD").strip()).strip()
        pairs = [x for x in meets(changed(top, base), changed(there, base), top, texts) if f"{key}:{x}" not in seen]
        if pairs:
            new |= {f"{key}:{x}" for x in pairs}
            runs.append(f"another run ({task_of(launch)}, in {near(there, here)}) changes {said(pairs)}")
    parts += runs[:RUNS] + ([f"{len(runs) - RUNS} more runs change them too"] if len(runs) > RUNS else [])
    since, base = started(run_dir), ""
    try:
        base = (state / "start-head").read_text(encoding="utf-8").strip()
    except OSError:
        pass
    mine = changed(top, base)
    if since is not None and mine:
        for h, branch, subject, files in commits(top, since):
            if h in seen:                                  # said once; a run's own told commits are not looked at again
                continue
            pairs = meets(mine, set(files), top, texts)
            if pairs:
                new.add(h)
                parts.append(f"commit {h} in {branch} (“{head(subject)}”) changes {said(pairs)}")
    if new:
        tell(run_dir, "shared", new)
    return parts


def near(path: str, here: str) -> str:
    """path as it reads from here: relative when they share a parent, else from the home folder."""
    rel = os.path.relpath(os.path.realpath(path), here)
    if rel.count("..") <= 2:
        return rel
    home = str(Path.home())
    return "~" + path[len(home):] if path.startswith(home + os.sep) else path


def started(run_dir: str) -> float | None:
    try:
        return float((Path(run_dir) / "started").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def commits(cwd: str, since: float) -> list:
    """The commits made since `since` on the branches of cwd's repository, but for those the branch checked out in
    cwd has: (hash, branch, subject, files), oldest first."""
    out = git(cwd, "log", "--branches", "--not", "HEAD", "--source", "--reverse", f"--since=@{int(since) - 1}",
              "--name-only", "--format=%x00%h%x09%ct%x09%S%x09%s")
    found = []
    for chunk in out.split("\0")[1:]:
        first, _, rest = chunk.partition("\n")
        h, ct, ref, subject = (first.split("\t", 3) + ["", "", ""])[:4]
        if ct.isdigit() and int(ct) >= since:
            found.append((h, ref.removeprefix("refs/heads/"), subject, [f for f in rest.splitlines() if f.strip()]))
    return found


# ----------------------------------------------------------------------------------------------------------- wait

def still(run_dir: str, table: dict) -> str:
    w = sum(1 for x in workers(run_dir, table) if x["running"])
    j = sum(1 for x in jobs(run_dir, table) if x["running"])
    what = [f"{w} worker{'s' if w != 1 else ''}"] * bool(w) + [f"{j} job{'s' if j != 1 else ''}"] * bool(j)
    return f"still running: {', '.join(what)}" if what else "nothing of this run's is running now"


def wait(run_dir: str, seconds: float, step: float = 1.0) -> list:
    """Until a worker or job of the run that is running ends, the seconds pass or the run's deadline does. What had
    ended and was not named yet is named at once."""
    until = time.monotonic() + seconds
    end = deadline()
    due = time.monotonic() + end - time.time() if end is not None and end > time.time() else None
    while True:
        table = processes()
        done = ended_untold(run_dir, table)
        if done:
            return name_them(run_dir, done) + [still(run_dir, table)]
        if not any(x["running"] for x in workers(run_dir, table) + jobs(run_dir, table)):
            return [still(run_dir, table)]
        if due is not None and due < until and time.monotonic() >= due:
            return [f"the deadline passed; {still(run_dir, table)}"]
        if time.monotonic() >= until:
            return [f"nothing ended in {seconds:g} s; {still(run_dir, table)}"]
        time.sleep(step)


# ----------------------------------------------------------------------------------------------------------- stop

def stop(run_dir: str) -> list:
    """TERM to this run's workers and jobs still running (a worker stops its own). Returns what was stopped."""
    table = processes()
    stopped = []
    for w in workers(run_dir, table):
        if w["running"]:
            try:
                os.kill(w["pid"], signal.SIGTERM)
                stopped.append(f"worker {w['pid']}")
            except OSError:
                pass
    for j in jobs(run_dir, table):
        if j["running"]:
            try:
                os.killpg(j["pgid"], signal.SIGTERM)
                stopped.append(f"job {j['pgid']}")
            except OSError:
                pass
    return stopped


def main() -> None:
    what, rest = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("", [])
    if what == "deadline":
        now = time.time()
        try:
            mine = parse_deadline(rest[0], now) if rest and rest[0] else None
        except ValueError as exc:
            sys.exit(f"claude-freehand: deadline {exc}")
        given = [d for d in (mine, deadline()) if d is not None]
        if given:
            end = min(given)
            print(f"{int(end)}\t{local(end, now)}")
    elif what == "awake-base":
        print(f"{awake_base():.3f}")
    elif what == "register" and len(rest) == 6:
        register(*rest[:5], int(rest[5]))
    elif what == "wait" and len(rest) == 2:
        try:
            seconds = float(rest[1])
        except ValueError:
            sys.exit("claude-freehand --wait: seconds, such as --wait 90")
        print("\n".join(wait(rest[0], seconds)))
    elif what == "stop" and rest:
        print("\n".join(stop(rest[0])))
        for _ in range(25):                  # a little time for the workers to end, so the summary says they did
            if not any(w["running"] for w in workers(rest[0])):
                break
            time.sleep(0.2)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
