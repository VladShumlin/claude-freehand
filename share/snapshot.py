#!/usr/bin/env python3
"""Undo: the files of a folder before and after each turn, so `claude-freehand undo` can put back what a turn changed.

  snapshot.py begin < hook input      UserPromptSubmit: record the files before the turn
  snapshot.py end < hook input        Stop: record them after it
  snapshot.py undo [--list]           put back what the last turn changed, in the current folder

Adapted from Freehand's snapshots (MIT, Microsoft). Each folder has one private git repository under
~/.local/state/claude-freehand/snapshots/, whose work tree is the folder; in a git repository it borrows the project's
objects, so files already committed there are not stored again. Nothing is written to the project's own repository.
Left out: what the project ignores, files over 1 MB, nested repositories, and what can be made again. Commands change
files, so Claude Code's /rewind cannot put them back; this can. A file changed after the turn ended is not put back.
"""
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "claude-freehand" / "snapshots"
MAX_FILE_BYTES = 1024 * 1024
ALWAYS_LEFT_OUT = ["node_modules/", ".venv/", "venv/", "__pycache__/", "*.pyc", ".mypy_cache/", ".pytest_cache/",
                   ".ruff_cache/", ".tox/", ".DS_Store"]
# core.fsmonitor in a project's config would run a command it names
GIT = ["git", "-c", "core.fsmonitor=false", "-c", "core.quotePath=false", "-c", "user.name=claude-freehand",
       "-c", "user.email=claude-freehand@localhost", "-c", "commit.gpgsign=false"]


class Failed(Exception):
    pass


def store_for(folder: Path) -> Path:
    folder = folder.resolve()
    return STATE / f"{folder.name or 'root'}-{hashlib.sha256(str(folder).encode()).hexdigest()[:16]}"


class Store:
    def __init__(self, folder: Path):
        self.folder = folder.resolve()
        self.dir = store_for(self.folder)
        self.git_dir = self.dir / "git"
        self.turns_file = self.dir / "turns.json"

    def git(self, *args: str) -> str:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        try:
            out = subprocess.run([*GIT, f"--git-dir={self.git_dir}", f"--work-tree={self.folder}", *args],
                                 cwd=self.folder, capture_output=True, encoding="utf-8", errors="replace", env=env,
                                 timeout=300)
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
        fcntl.flock(f, fcntl.LOCK_EX)
        return f

    def turns(self) -> list:
        try:
            return json.loads(self.turns_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def save(self, turns: list) -> None:
        self.turns_file.write_text(json.dumps(turns[-200:], indent=1, ensure_ascii=False) + "\n", encoding="utf-8")

    def commit(self, message: str) -> str:
        if not (self.git_dir / "HEAD").exists():
            self.git("init", "-q")
            (self.git_dir / "info").mkdir(exist_ok=True)
            (self.git_dir / "info" / "exclude").write_text("\n".join(ALWAYS_LEFT_OUT) + "\n", encoding="utf-8")
            (self.dir / "folder").write_text(str(self.folder) + "\n", encoding="utf-8")
            self.borrow_objects()
        self.leave_out_new()
        self.git("add", "-A", "--", ".")
        self.git("commit", "-q", "--allow-empty", "--no-verify", "-m", message)
        return self.git("rev-parse", "HEAD").strip()

    def borrow_objects(self) -> None:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        out = subprocess.run(["git", "-c", "core.fsmonitor=false", "rev-parse", "--git-common-dir"], cwd=self.folder,
                             capture_output=True, text=True, env=env)
        objects = (self.folder / out.stdout.strip()).resolve() / "objects" if out.returncode == 0 else None
        if objects and objects.is_dir():
            (self.git_dir / "objects" / "info" / "alternates").write_text(f"{objects}\n", encoding="utf-8")

    def leave_out_new(self) -> None:
        """New files over MAX_FILE_BYTES and nested repositories (listed as "dir/") stay out for good, so undo never
        takes them for files a turn added."""
        out = []
        for path in self.git("ls-files", "--others", "--exclude-standard", "-z").split("\0"):
            try:
                if path.endswith("/") or (path and (self.folder / path).stat().st_size > MAX_FILE_BYTES):
                    out.append(path)
            except OSError:
                continue
        if out:
            with open(self.git_dir / "info" / "exclude", "a", encoding="utf-8") as f:
                f.write("".join("/" + literal(p) + "\n" for p in out))

    def changed(self, a: str, b: str) -> list:
        parts = [p for p in self.git("diff", "--name-status", "--no-renames", "-z", a, b).split("\0") if p]
        return [(parts[i], parts[i + 1]) for i in range(0, len(parts) - 1, 2)]


def literal(path: str) -> str:
    """A path as a gitignore pattern that matches only itself."""
    out = "".join("\\" + c if c in "*?[]\\!#" else c for c in path.rstrip("/"))
    return out[:-1] + "\\ " if out.endswith(" ") else out


def skipped(folder: Path) -> bool:
    return folder.resolve() in (Path.home().resolve(), Path("/")) or os.environ.get("CLAUDE_FREEHAND_UNDO") == "0"


def begin(event: dict) -> None:
    folder = Path(event.get("cwd") or os.getcwd())
    if skipped(folder):
        return
    store = Store(folder)
    with store.lock():
        start = store.commit("before: " + str(event.get("prompt", ""))[:200])
        store.save(store.turns() + [{"session": event.get("session_id"), "prompt": str(event.get("prompt", ""))[:200],
                                     "time": time.time(), "start": start}])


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
        checkout = []
        for status, path in back:
            target = store.folder / path
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            if status == "A":
                target.unlink(missing_ok=True)
                parent = target.parent
                while parent != store.folder and parent.is_dir() and not any(parent.iterdir()):
                    parent.rmdir()
                    parent = parent.parent
            else:
                checkout.append(path)
        for i in range(0, len(checkout), 200):
            store.git("checkout", last["start"], "--", *checkout[i:i + 200])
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
