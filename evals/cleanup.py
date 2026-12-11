"""What an eval leaves outside its temp folder, and taking it away.

A headless Claude Code run in a folder leaves, besides the folder itself (and its git worktree entry, if it is one):
  ~/.claude/projects/<the folder's path, every character but letters and digits as "-">/   its transcripts
  ~/.claude/<session-env, file-history, todos, debug...>/<session id>*                      per-session state
  /tmp/claude-<uid>/<the folder's path, the same way>/, /tmp/claude-<uid>/*<session id>*     task outputs, state

Every eval registers its temp folder in ~/.cache/claude-freehand/evals/<pid>-<folder>.json before it starts an agent,
and adds each worktree and session id it makes. discard() stops what an agent left running in those folders (a
server it started in the background), then removes exactly those: the worktrees (with `git worktree remove`) and a
branch one ends on that did not exist when the run made its first worktree in that repository, the temp folder (the
launcher's temp folders in it, its read-only copy of share/ too), the transcript folders of paths inside it, and the
files and folders named by those session ids. Nothing else is touched. sweep() does the same for a run that was
killed before it could (its process is gone), and for eval transcript folders of paths under the system temp folder
(cf-eval-*, cf-bench-*, cf-project-*) that no running eval owns.

  python3 evals/cleanup.py          what sweep() would remove
  python3 evals/cleanup.py --yes    remove it
"""
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CLAUDE = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
PROJECTS = CLAUDE / "projects"
REGISTRY = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "claude-freehand" / "evals"
SCRATCH = Path(os.path.realpath(f"/tmp/claude-{os.getuid()}"))
# Results of runs on this machine: outputs, not part of claude-freehand, so they live outside its folder.
RESULTS = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "claude-freehand" / "evals"
SNAPSHOTS = RESULTS.parent / "snapshots"      # undo's store per folder (share/snapshot.py)
PREFIXES = ("cf-eval-", "cf-bench-", "cf-project-")
SESSION = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def encoded(path) -> str:
    """Claude Code's folder name for a working directory's transcripts."""
    return re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(str(path)))


def session_ids(events) -> set:
    return {e["session_id"] for e in events if isinstance(e, dict) and SESSION.match(str(e.get("session_id", "")))}


class Run:
    """One eval's footprint: its temp folder and the sessions started in it. register() first, so that a killed run
    can be swept, and discard() at the end."""

    def __init__(self, root):
        self.root = Path(root)
        self.sessions: set = set()
        self.also: list = []                     # more folders of this run (short temp folders), removed with it
        self.worktrees: list = []                # (repository, path) of the git worktrees it made
        self.branches: dict = {}                 # repository: its branches before the first worktree
        self.entry = REGISTRY / f"{os.getpid()}-{self.root.name}.json"

    def register(self):
        REGISTRY.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.entry.write_text(json.dumps({"pid": os.getpid(), "root": str(self.root),
                                          "also": [str(p) for p in self.also], "worktrees": self.worktrees,
                                          "branches": self.branches,
                                          "sessions": sorted(self.sessions)}))
        return self

    def folder(self, prefix):
        """A new folder with a short path (/tmp/<prefix>XXXXXX), removed with the run: a tool's Unix socket under a
        deep temp folder goes past the 104-byte limit and fails."""
        path = Path(tempfile.mkdtemp(prefix=prefix, dir="/tmp"))
        self.also.append(path)
        self.register()
        return path

    def worktree(self, repo, path):
        """A detached git worktree of repo's HEAD at path, removed with the run. Registered first, so that a run
        killed while git works is still swept."""
        self.branches.setdefault(str(repo), sorted(branches(repo)))
        self.worktrees.append([str(repo), str(path)])
        self.register()
        out = subprocess.run(["git", "-C", str(repo), "worktree", "add", "--detach", "--quiet", str(path), "HEAD"],
                             capture_output=True, text=True)
        if out.returncode:
            raise RuntimeError(f"git worktree add failed: {out.stderr.strip()}")
        return Path(path)

    def saw(self, events):
        new = session_ids(events) - self.sessions
        if new:
            self.sessions |= new
            self.register()

    def leftovers(self) -> list:
        """What discard() would remove now."""
        found = [p for p in [self.root, *self.also] if p.exists()]
        found += [Path(w) for repo, w in self.worktrees if Path(w).exists() or Path(w).resolve() in listed(repo)]
        mark = encoded(self.root)
        for place in (PROJECTS, SCRATCH):
            for d in place.iterdir() if place.is_dir() else []:
                if d.name == mark or d.name.startswith(mark + "-"):
                    found.append(d)
                elif place == PROJECTS and d.is_dir():   # a transcript of ours that landed elsewhere (it should not)
                    found += [f for f in d.glob("*.jsonl") if f.stem in self.sessions]
        for sid in self.sessions:
            found += per_session(sid)
        ours = [os.path.realpath(p) for p in [self.root, *(w for _, w in self.worktrees)]]
        for store in SNAPSHOTS.glob("*/folder") if SNAPSHOTS.is_dir() else []:
            folder = os.path.realpath(store.read_text().strip())
            if any(folder == r or folder.startswith(r + os.sep) for r in ours):
                found.append(store.parent)
        return sorted(set(found))

    def discard(self) -> list:
        stop_processes_in([self.root, *self.also, *(Path(w) for _, w in self.worktrees)])
        gone = []
        for repo, w in self.worktrees:           # git removes links as links, never what they point to
            head = subprocess.run(["git", "-C", w, "symbolic-ref", "-q", "--short", "HEAD"], capture_output=True,
                                  text=True).stdout.strip() if Path(w).is_dir() else ""
            subprocess.run(["git", "-C", repo, "worktree", "remove", "--force", "--force", w], capture_output=True)
            if head and repo in self.branches and head not in self.branches[repo]:     # the agent's own branch
                subprocess.run(["git", "-C", repo, "branch", "-D", head], capture_output=True)
                gone.append(Path(repo) / ".git" / "refs" / "heads" / head)
        for p in self.leftovers():
            remove(p)
            gone.append(p)
        for repo in {repo for repo, _ in self.worktrees}:
            subprocess.run(["git", "-C", repo, "worktree", "prune"], capture_output=True)
        self.entry.unlink(missing_ok=True)
        return gone


def remove(p: Path) -> None:
    """A file or a folder, read-only folders inside it included (the launcher's copy of share/ is one)."""
    if not p.is_dir() or p.is_symlink():
        p.unlink(missing_ok=True)
        return
    for top, dirs, _ in os.walk(p):
        for d in [top, *(os.path.join(top, n) for n in dirs)]:
            try:
                if not os.path.islink(d) and not os.stat(d).st_mode & stat.S_IWUSR:
                    os.chmod(d, os.stat(d).st_mode | stat.S_IWUSR)
            except OSError:
                pass
    shutil.rmtree(p, ignore_errors=True)


def stop_processes_in(folders) -> list:
    """Stop the processes whose working folder is inside one of folders; never this one."""
    try:
        out = subprocess.run(["lsof", "-a", "-d", "cwd", "-Fpn"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    roots = [os.path.realpath(str(f)) for f in folders]
    pids, pid = [], None
    for line in out.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("n") and pid and pid != os.getpid():
            where = os.path.realpath(line[1:])
            if any(where == r or where.startswith(r + os.sep) for r in roots):
                pids.append(pid)
    if not pids:
        return []
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in [p for p in pids if alive(p)]:
            try:
                os.kill(pid, sig)
            except OSError:
                pass
        time.sleep(0.5)
    return pids


def branches(repo) -> set:
    out = subprocess.run(["git", "-C", str(repo), "for-each-ref", "--format=%(refname:short)", "refs/heads"],
                         capture_output=True, text=True)
    return set(out.stdout.split())


def listed(repo) -> set:
    """The worktrees git knows for repo."""
    out = subprocess.run(["git", "-C", str(repo), "worktree", "list", "--porcelain"], capture_output=True, text=True)
    return {Path(line[9:]).resolve() for line in out.stdout.splitlines() if line.startswith("worktree ")}


def per_session(sid: str) -> list:
    """Claude Code's files named by one session id, outside its transcripts."""
    return ([p for p in CLAUDE.glob(f"*/{sid}*") if p.parent.name != "projects"]
            + (list(SCRATCH.glob(f"*{sid}*")) if SCRATCH.is_dir() else []))


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def stale() -> list:
    """Runs whose process is gone, and transcript folders of old evals in the system temp folder."""
    runs, live = [], []
    for entry in sorted(REGISTRY.glob("*.json")) if REGISTRY.is_dir() else []:
        try:
            data = json.loads(entry.read_text())
        except ValueError:
            continue
        if alive(int(data.get("pid", 0))):
            live.append(encoded(data["root"]))
        else:
            run = Run(data["root"])
            run.sessions = set(data.get("sessions") or [])
            run.also = [Path(p) for p in data.get("also") or [] if str(p).startswith(("/tmp/", "/private/tmp/"))]
            run.worktrees = [w for w in data.get("worktrees") or [] if Path(w[1]).is_relative_to(run.root)]
            run.branches = data.get("branches") or {}
            run.entry = entry
            runs.append(run)
    temp = encoded(tempfile.gettempdir())
    for d in [d for place in (PROJECTS, SCRATCH) if place.is_dir() for d in sorted(place.iterdir())]:
        rest = d.name[len(temp) + 1:] if d.name.startswith(temp + "-") else ""
        if rest.startswith(PREFIXES) and not any(d.name == m or d.name.startswith(m + "-") for m in live):
            run = Run(Path(tempfile.gettempdir()) / "gone")      # a root that no longer exists; the folder by name
            run.sessions = {f.stem for f in d.glob("*.jsonl") if SESSION.match(f.stem)}
            run.leftovers = (lambda d=d, run=run: [d] + [p for sid in run.sessions for p in per_session(sid)])
            runs.append(run)
    return runs


def sweep(really: bool) -> list:
    found = []
    for run in stale():
        found += run.discard() if really else run.leftovers()
    return found


if __name__ == "__main__":
    really = "--yes" in sys.argv[1:]
    paths = sweep(really)
    home = str(Path.home())
    for p in paths:
        print(("removed  " if really else "would remove  ") + str(p).replace(home, "~", 1))
    print(f"{len(paths)} {'removed' if really else 'to remove (run with --yes)'}.")
