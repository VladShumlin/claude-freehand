"""Earlier sessions in this repository, searched: `claude-freehand --history <words>`.

  history.py <folder> <word>...

The transcripts of claude-freehand's earlier runs whose folder is in the folder's repository (its main working tree or
any worktree of it, gone ones too), and of the Claude Code sessions recorded for those folders. Every message that
holds all the words, case ignored, is printed newest first with its file and line, so the rest can be read from there.
A line is parsed only when its bytes hold the words, so large histories are searched in seconds.
"""
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

LIMIT = 20          # messages printed
WIDTH = 320         # characters of each, around the first word


def git(cwd: str, *args) -> str:
    try:
        out = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def places(cwd: str) -> list:
    """The folders of cwd's repository: its main working tree and its worktrees; cwd alone outside one."""
    common = git(cwd, "rev-parse", "--git-common-dir").strip()
    common = os.path.normpath(os.path.join(cwd, common)) if common else ""            # relative to cwd, on any git
    if not common:
        return sorted({os.path.realpath(cwd), os.path.abspath(cwd)})
    found = [str(Path(common).parent)] if Path(common).name == ".git" else []
    found += [line[9:] for line in git(cwd, "worktree", "list", "--porcelain").splitlines()
              if line.startswith("worktree ")]
    found = {os.path.realpath(p) for p in found} | set(found) | {os.path.abspath(cwd)}
    # macOS links /var, /tmp and /etc into /private: a folder may be recorded by either name
    return sorted(found | {p[len("/private"):] for p in found if p.startswith("/private/")})


def places_said(cwd: str) -> str:
    n = len([ln for ln in git(cwd, "worktree", "list", "--porcelain").splitlines() if ln.startswith("worktree ")])
    top = git(cwd, "rev-parse", "--show-toplevel") or os.path.abspath(cwd)
    return f"the repository of {top} ({n} working tree{'s' if n != 1 else ''})" if n else top


def inside(path: str, roots: list) -> bool:
    if not path:
        return False
    forms = {os.path.normpath(path), os.path.realpath(path)}
    return any(p == r or p.startswith(r.rstrip("/") + "/") for p in forms for r in roots)


def encoded(path: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def first_cwd(path: Path) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for _, line in zip(range(50), f):
                m = re.search(r'"cwd":\s*"([^"]*)"', line)
                if m:
                    return m.group(1)
    except OSError:
        pass
    return ""


def transcripts(roots: list, own: str) -> list:
    """Each session transcript of these folders, once, the current session's left out."""
    found = []

    def add(path):
        if path and Path(path).is_file() and Path(path).name != f"{own}.jsonl":
            real = os.path.realpath(path)
            if real not in found:
                found.append(real)

    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    runs = state / "claude-freehand" / "runs"
    for log in runs.iterdir() if runs.is_dir() else []:
        try:
            launch = json.loads((log / "launch.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not inside(str(launch.get("cwd") or ""), roots):
            continue
        try:
            for s in json.loads((log / "summary.json").read_text(encoding="utf-8")).get("sessions") or []:
                add(s.get("transcript"))
        except (OSError, ValueError):
            pass
        add(str(log / "transcript.jsonl"))
    projects = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    names = {encoded(r) for r in roots}
    for d in projects.iterdir() if projects.is_dir() else []:
        exact = d.name in names
        if not exact and not any(d.name.startswith(n + "-") for n in names):
            continue
        for f in d.glob("*.jsonl"):
            if exact or inside(first_cwd(f), roots):
                add(str(f))
    return found


def said(rec: dict) -> list:
    """(who, text) for each part of a transcript record."""
    msg, kind = rec.get("message"), rec.get("type")
    if not isinstance(msg, dict) or kind not in ("user", "assistant"):
        return []
    content = msg.get("content")
    if isinstance(content, str):
        return [(kind, content)]
    out = []
    for b in content or []:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "text":
            out.append((kind, str(b.get("text") or "")))
        elif b.get("type") == "tool_use":
            given = b.get("input") or {}
            out.append(("command", str(given.get("command") or json.dumps(given, ensure_ascii=False))))
        elif b.get("type") == "tool_result":
            c = b.get("content")
            text = c if isinstance(c, str) else "\n".join(str(x.get("text") or "") for x in c or []
                                                          if isinstance(x, dict))
            out.append(("output", text))
    return out


def snippet(text: str, at: int) -> str:
    start = max(0, at - WIDTH // 3)
    words = " ".join(text[start:start + WIDTH].split())
    return ("…" if start else "") + words + ("…" if start + WIDTH < len(text) else "")


def when(stamp: str) -> str:
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except (ValueError, AttributeError):
        return "?"


def search(files: list, words: list) -> list:
    """(time, who, file, line, snippet) of every message holding all the words."""
    low = [w.lower() for w in words]
    raw = [w.encode() for w in low if w.isascii()]      # bytes.lower() folds ASCII only: the rest is checked parsed
    hits, seen = [], set()
    for path in files:
        try:
            f = open(path, "rb")
        except OSError:
            continue
        with f:
            for n, line in enumerate(f, 1):
                folded = line.lower()
                if not all(w in folded for w in raw):
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                for who, text in said(rec):
                    lowered = text.lower()
                    if not all(w in lowered for w in low):
                        continue
                    part = snippet(text, lowered.find(low[0]))
                    if (who, part) in seen:              # a fork's transcript repeats what it was forked from
                        continue
                    seen.add((who, part))
                    hits.append((str(rec.get("timestamp") or ""), who, path, n, part))
    return sorted(hits, key=lambda h: h[0], reverse=True)


def main() -> None:
    if len(sys.argv) < 3:
        sys.exit("usage: claude-freehand --history <word>...")
    cwd, words = sys.argv[1], [w for w in sys.argv[2:] if w.strip()]
    roots = places(cwd)
    files = transcripts(roots, os.environ.get("CLAUDE_FREEHAND_SESSION", ""))
    hits = search(files, words)
    where = places_said(cwd)
    if not hits:
        print(f"no message of the {len(files)} earlier session(s) in {where} holds all of: {' '.join(words)}")
        return
    print(f"{len(hits)} message(s) of the {len(files)} earlier session(s) in {where} hold all of: {' '.join(words)}"
          + (f"; the newest {LIMIT}:" if len(hits) > LIMIT else ":"))
    for stamp, who, path, line, part in hits[:LIMIT]:
        print(f"\n{when(stamp)} · {who} · {path}:{line}\n  {part}")
    if len(hits) > LIMIT:
        print(f"\n{len(hits) - LIMIT} more; more words narrow it.")


if __name__ == "__main__":
    main()
