#!/usr/bin/env python3
"""Undo: the files of a folder before and after each turn, so `claude-freehand undo` can put back what a turn changed.

  snapshot.py begin < hook input      UserPromptSubmit: record the files before the turn (and end an interrupted one)
  snapshot.py end < hook input        Stop: record them after it
  snapshot.py undo [--list]           put back what the last turn changed, in the current folder

Adapted from Freehand's snapshots (MIT, Microsoft). Each folder has one private git repository under
~/.local/state/claude-freehand/snapshots/, whose work tree is the folder and which keeps its own copy of every file it
records. Nothing is written to the project's own repository. Left out: what the project's repository ignores (its rules
above the folder too), nested repositories, and what can be made again. Commands change files, so Claude Code's
/rewind cannot put them back; this can. A file changed after the turn ended is not put back.
"""
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "claude-freehand" / "snapshots"
ALWAYS_LEFT_OUT = ["node_modules/", ".venv/", "venv/", "__pycache__/", "*.pyc", ".mypy_cache/", ".pytest_cache/",
                   ".ruff_cache/", ".tox/", ".DS_Store"]
# core.fsmonitor in a project's config would run a command it names; a path is never a pattern (":memory:", "*")
GIT = ["git", "--literal-pathspecs", "-c", "core.fsmonitor=false", "-c", "core.quotePath=false",
       "-c", "user.name=claude-freehand", "-c", "user.email=claude-freehand@localhost", "-c", "commit.gpgsign=false"]


class Failed(Exception):
    pass


def clean_env() -> dict:
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def store_for(folder: Path) -> Path:
    folder = folder.resolve()
    return STATE / f"{folder.name or 'root'}-{hashlib.sha256(str(folder).encode()).hexdigest()[:16]}"


class Store:
    def __init__(self, folder: Path):
        self.folder = folder.resolve()
        self.dir = store_for(self.folder)
        self.git_dir = self.dir / "git"
        self.turns_file = self.dir / "turns.json"

    def git(self, *args: str, work_tree: Path = None) -> str:
        tree = work_tree or self.folder
        try:
            out = subprocess.run([*GIT, f"--git-dir={self.git_dir}", f"--work-tree={tree}", *args], cwd=tree,
                                 capture_output=True, encoding="utf-8", errors="replace", env=clean_env(), timeout=300)
        except FileNotFoundError:
            raise Failed("git is not installed") from None
        except subprocess.TimeoutExpired:
            raise Failed("git took over 5 minutes (too many files?)") from None
        if out.returncode:
            raise Failed((out.stderr or out.stdout).strip()[:300])
        return out.stdout

    def lock(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        f = open(self.dir / "lock", "a+")
        try:
            fcntl.flock(f, fcntl.LOCK_EX)
            # no git of this store runs while the lock is held: its lock files are left from one that was killed
            for stale in [*self.git_dir.glob("*.lock"), *self.git_dir.glob("refs/heads/*.lock")]:
                stale.unlink(missing_ok=True)
            self.own_objects()
        except BaseException:
            f.close()
            raise
        return f

    def own_objects(self) -> None:
        """A store with an alternates file reads objects from the project's repository, which may delete them: copy
        them in, or start the store again when some are already gone."""
        borrowed = self.git_dir / "objects" / "info" / "alternates"
        if not borrowed.exists():
            return
        try:
            self.git("repack", "-a", "-d", "-q")
            borrowed.unlink()
        except Failed:
            shutil.rmtree(self.git_dir)
            self.turns_file.unlink(missing_ok=True)

    def turns(self) -> list:
        try:
            return json.loads(self.turns_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def save(self, turns: list) -> None:
        self.turns_file.write_text(json.dumps(turns[-200:], indent=1, ensure_ascii=False) + "\n", encoding="utf-8")

    def commit(self, message: str, fresh: bool = False) -> str:
        if not (self.git_dir / "HEAD").exists():
            self.git("init", "-q")
            (self.dir / "folder").write_text(str(self.folder) + "\n", encoding="utf-8")
            fresh = True
        self.leave_out(fresh)
        self.git("add", "-A", "--", ".")
        self.git("commit", "-q", "--allow-empty", "--no-verify", "-m", message)
        return self.git("rev-parse", "HEAD").strip()

    def leave_out(self, fresh: bool) -> None:
        """What the project's repository ignores and nested repositories (listed as "dir/") stay out. The list is made
        again at a turn's start and only added to within a turn, so what a turn stops ignoring is not taken for files
        it added."""
        exclude = self.git_dir / "info" / "exclude"
        exclude.parent.mkdir(exist_ok=True)
        old = [] if fresh or not exclude.exists() else exclude.read_text(encoding="utf-8").splitlines()
        lines = list(dict.fromkeys(old + ALWAYS_LEFT_OUT + ["/" + literal(p) for p in project_ignored(self.folder)]))
        exclude.write_text("\n".join(lines) + "\n", encoding="utf-8")
        others = self.git("ls-files", "--others", "--exclude-standard", "-z").split("\0")
        nested = [p for p in others if p.endswith("/")]
        if nested:
            with open(exclude, "a", encoding="utf-8") as f:
                f.write("".join("/" + literal(p) + "\n" for p in nested))
        if fresh:
            tracked = [p for p in self.git("ls-files", "-c", "-i", "--exclude-standard", "-z").split("\0") if p]
            for i in range(0, len(tracked), 200):
                self.git("rm", "--cached", "-q", "--ignore-unmatch", "--", *tracked[i:i + 200])

    def folders(self) -> list:
        """Folders holding no recorded file, empty ones among them: undo keeps them."""
        return [p.rstrip("/") for p in self.git("ls-files", "--others", "--directory", "--exclude-standard",
                                                "-z").split("\0") if p.endswith("/")]

    def existed(self, folder: Path, turn: dict) -> bool:
        rel = folder.relative_to(self.folder).as_posix()
        if any(rel == f or rel.startswith(f + "/") or f.startswith(rel + "/") for f in turn.get("folders", [])):
            return True
        try:
            self.git("cat-file", "-e", f"{turn['start']}:{rel}")
            return True
        except Failed:
            return False

    def changed(self, a: str, b: str) -> list:
        parts = [p for p in self.git("diff", "--name-status", "--no-renames", "-z", a, b).split("\0") if p]
        return [(parts[i], parts[i + 1]) for i in range(0, len(parts) - 1, 2)]


def project_ignored(folder: Path) -> list:
    """The paths under the folder that its own git repository ignores, by every rule it has."""
    try:
        out = subprocess.run(["git", "--literal-pathspecs", "-c", "core.fsmonitor=false", "-c", "core.quotePath=false",
                              "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z"],
                             cwd=folder, capture_output=True, encoding="utf-8", errors="replace", env=clean_env(),
                             timeout=300)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if out.returncode:
        return []
    return [p for p in out.stdout.split("\0") if p and p != "./" and "\n" not in p]


def literal(path: str) -> str:
    """A path as a gitignore pattern that matches only itself."""
    out = "".join("\\" + c if c in "*?[]\\!#" else c for c in path.rstrip("/"))
    return out[:-1] + "\\ " if out.endswith(" ") else out


def remove(target: Path) -> None:
    if target.is_dir() and not target.is_symlink():
        shutil.rmtree(target)
    else:
        target.unlink(missing_ok=True)


def skipped(folder: Path) -> bool:
    return folder.resolve() in (Path.home().resolve(), Path("/")) or os.environ.get("CLAUDE_FREEHAND_UNDO") == "0"


def begin(event: dict) -> None:
    folder = Path(event.get("cwd") or os.getcwd())
    if skipped(folder):
        return
    store = Store(folder)
    with store.lock():
        start = store.commit("before: " + str(event.get("prompt", ""))[:200], fresh=True)
        turns = store.turns()
        for t in turns:                            # Stop does not fire when a turn is interrupted
            if t.get("session") == event.get("session_id") and not t.get("end"):
                t["end"], t["end_time"] = start, time.time()
        store.save(turns + [{"session": event.get("session_id"), "prompt": str(event.get("prompt", ""))[:200],
                             "time": time.time(), "start": start, "folders": store.folders()}])


def end(event: dict) -> None:
    folder = Path(event.get("cwd") or os.getcwd())
    if skipped(folder) or not store_for(folder).is_dir():
        return
    store = Store(folder)
    with store.lock():
        turns = store.turns()
        open_ = [t for t in turns if t.get("session") == event.get("session_id") and not t.get("end")]
        if open_:
            open_[-1]["end"] = store.commit("after")
            open_[-1]["end_time"] = time.time()
            store.save(turns)


def undo(listing: bool) -> int:
    store = Store(Path.cwd())
    if not store.turns_file.is_file():
        print("Nothing to undo in this folder.")
        return 1
    with store.lock():
        turns = store.turns()
        if not turns:
            print("Nothing to undo in this folder.")
            return 1
        if listing:
            for t in turns[-15:]:
                n = len(store.changed(t["start"], t["end"])) if t.get("end") else None
                state = "undone" if t.get("undone") else ("running" if n is None else f"{n} file(s)")
                print(f"{time.strftime('%m-%d %H:%M', time.localtime(t['time']))}  {state:<11} {t['prompt'][:70]}")
            return 0
        left = [t for t in turns if not t.get("undone")]
        if not left:
            print("Every recorded turn here is already undone.")
            return 1
        last = left[-1]
        if not last.get("end"):
            print("The last turn has not ended; undo it once it has.")
            return 1
        owned = {p for _, p in store.changed(last["start"], last["end"])}
        now = store.commit("before undo")
        later = owned & {p for _, p in store.changed(last["end"], now)}
        if later:
            print("Nothing was put back: these files changed after the turn ended:\n  " + "\n  ".join(sorted(later)))
            return 1
        back = [(s, p) for s, p in store.changed(last["start"], now) if p in owned]
        added = [p for s, p in back if s == "A"]
        restored = [p for s, p in back if s != "A"]
        with tempfile.TemporaryDirectory(dir=store.dir) as tmp:
            for i in range(0, len(restored), 200):   # into a temp folder first: when git fails, nothing has changed
                store.git("checkout", last["start"], "--", *restored[i:i + 200], work_tree=Path(tmp))
            for path in added:
                remove(store.folder / path)
            for path in restored:
                target = store.folder / path
                remove(target)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(os.path.join(tmp, path), str(target))
        for path in added:
            parent = (store.folder / path).parent
            while (parent != store.folder and parent.is_dir() and not any(parent.iterdir())
                   and not store.existed(parent, last)):
                parent.rmdir()
                parent = parent.parent
        last["undone"] = time.time()
        store.save(turns)
    print(f"Put back {len(back)} file(s) as they were before: {last['prompt'][:80]}")
    for status, path in back:
        print(f"  {'removed' if status == 'A' else 'restored'} {path}")
    return 0


def main() -> int:
    what = sys.argv[1] if len(sys.argv) > 1 else ""
    if what in ("begin", "end"):
        try:                                       # a hook must never stop the session: undo is just off this turn
            (begin if what == "begin" else end)(json.load(sys.stdin))
        except Exception as exc:
            print(f"claude-freehand undo: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 0
    if what == "undo":
        try:
            return undo("--list" in sys.argv[2:])
        except Failed as exc:
            print(f"claude-freehand undo: {exc}", file=sys.stderr)
            return 1
    print("usage: claude-freehand undo [--list]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
