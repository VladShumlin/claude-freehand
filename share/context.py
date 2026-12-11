#!/usr/bin/env python3
"""What claude-freehand adds to the prompt, as Freehand puts it in a session's first message.

  context.py prompt     the lines appended to share/prompt.md: instructions Claude Code would not load in this mode
                        (your ~/.claude/CLAUDE.md, and AGENTS.md files), one line per skill, and the MCP servers bash
                        can reach. Nothing is printed for what is not there.
  context.py settings [<file or JSON>...]
                        the --settings JSON: your own permissions, hooks and env from ~/.claude/settings.json (user
                        settings are otherwise left out, because they also carry plugins), the --settings you gave the
                        launcher merged in, plus the hooks: the meter, the handoff and undo's snapshots. Your hooks on
                        Bash see bash.

CLAUDE_FREEHAND_USER_SETTINGS=0 leaves out ~/.claude/settings.json and ~/.claude/CLAUDE.md.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

HOME = Path.home()
CONFIG = Path(os.environ.get("CLAUDE_CONFIG_DIR") or HOME / ".claude")   # Claude Code's own folder, wherever it is
HERE = Path(__file__).resolve().parent
BASH = "mcp__freehand__bash"         # share/shell.py, as Claude Code names it
MAX_CHARS = 40000      # per instructions file, as Freehand
USER = os.environ.get("CLAUDE_FREEHAND_USER_SETTINGS", "1") != "0"


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def repo_root(cwd: Path) -> Path:
    try:
        out = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True, text=True,
                             timeout=5)
        if out.returncode == 0 and out.stdout.strip():
            return Path(out.stdout.strip()).resolve()
    except (OSError, subprocess.SubprocessError):
        pass
    return cwd


def dirs_down(root: Path, cwd: Path) -> list:
    """The repository root, then each directory down to the working directory."""
    if root != cwd and root in cwd.parents:
        return [root] + [p for p in reversed(cwd.parents) if root in p.parents] + [cwd]
    return [cwd]


def instructions(root: Path, cwd: Path) -> list:
    """Files Claude Code does not load here: the user's own CLAUDE.md (user settings are skipped) and AGENTS.md in a
    directory without a CLAUDE.md (its loader is off with nonessential traffic). A directory's CLAUDE.md is loaded by
    Claude Code itself, so it is not repeated."""
    found = []
    for name in ("CLAUDE.md", "AGENTS.md") if USER else ():
        mine = CONFIG / name
        if mine.is_file():
            found.append(("user_instructions", mine))
            break
    for d in dirs_down(root, cwd):
        if (d / "AGENTS.md").is_file() and not (d / "CLAUDE.md").is_file():
            found.append(("project_instructions", d / "AGENTS.md"))
    out = []
    for tag, path in found:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if len(text) > MAX_CHARS:
            text = text[:MAX_CHARS] + f"\n…[truncated; full file: {path}]"
        out.append(f'<{tag} path="{path}">\n{text.strip()}\n</{tag}>')
    return out


def frontmatter(path: Path) -> dict:
    """name and description from a SKILL.md's opening --- block (single-line values, or folded with > or |)."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    if not lines or lines[0].strip() != "---":
        return {}
    fields, key = {}, None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line[:1] in (" ", "\t") and key:
            fields[key] = (fields[key] + " " + line.strip()).strip()
            continue
        k, sep, v = line.partition(":")
        if sep:
            key = k.strip()
            v = v.strip()
            fields[key] = "" if v in (">", "|", ">-", "|-") else v.strip("\"'")
    return fields


def skills(root: Path, cwd: Path) -> list:
    """One line per skill, name and description, under the folder it is in. The model reads a file when it wants.
    The project's come first and win a name clash. Your own (~/.claude/skills) are listed by name alone when the project
    has skills of its own: they are kept for every project, and their descriptions would otherwise make up most of the
    prompt. CLAUDE_FREEHAND_USER_SKILLS=full lists them in full too; 0 leaves them out."""
    mine = os.environ.get("CLAUDE_FREEHAND_USER_SKILLS", "1")
    places = []
    for d in dict.fromkeys([cwd, root]):
        places += [(d / ".claude" / "skills", False), (d / ".agents" / "skills", False)]
    if mine != "0":
        places.append((CONFIG / "skills", True))
    groups, seen, project = [], set(), False
    for place, users in places:
        rows, names = [], []
        for skill in sorted(place.glob("*/SKILL.md")) if place.is_dir() else []:
            meta = frontmatter(skill)
            name = meta.get("name") or skill.parent.name
            if name in seen:
                continue
            seen.add(name)
            names.append(name)
            about = " ".join(meta.get("description", "").split())
            about = about[:250] + "…" if len(about) > 250 else about
            folder = "" if name == skill.parent.name else f" ({skill.parent.name}/)"
            rows.append(f"- {name}{folder}: {about}")
        if not rows:
            continue
        # never the folder's own path, so the prompt stays the same across worktrees and reads from the cache
        shown = (os.path.relpath(place, cwd) if place.is_relative_to(root)
                 else "~/" + str(place.relative_to(HOME)) if place.is_relative_to(HOME) else str(place))
        if users and project and mine != "full":
            groups.append(f"In {shown}/<name>/SKILL.md, by name (the description at the top of each file says when "
                          f"it applies): {', '.join(names)}")
        else:
            groups.append(f"In {shown}/<name>/SKILL.md:\n" + "\n".join(rows))
        project = project or not users
    if not groups:
        return []
    return ["<skills>\nInstructions the person keeps for particular kinds of task, one file each. Read a file when "
            "your task matches its description.\n" + "\n".join(groups) + "\n</skills>"]


def dev_servers(root: Path, cwd: Path) -> list:
    """The project's .claude/launch.json, which instructions may name as the way to start its servers: Claude Code's
    desktop app starts them with a preview tool this session does not have."""
    found = [d / ".claude" / "launch.json" for d in dict.fromkeys([cwd, root])
             if (d / ".claude" / "launch.json").is_file()]
    if not found:
        return []
    shown = " and ".join(f"`{os.path.relpath(p, cwd)}`" for p in found)
    return [f"{shown} lists the project's servers. Claude Code's desktop app starts them with a preview tool; this "
            "session starts them with bash: each entry's `runtimeExecutable` and `runtimeArgs` are its command."]


def mcp_servers() -> list:
    """The MCP servers set up for Claude Code, by name, and the command that reaches them (share/mcp.py)."""
    sys.path.insert(0, str(HERE))
    import mcp
    known = mcp.servers()
    if not known:
        return []
    launcher = ("claude-freehand" if shutil.which("claude-freehand")
                else os.environ.get("CLAUDE_FREEHAND_BIN") or str(HERE.parent / "bin" / "claude-freehand"))
    command = f"{launcher} mcp"
    return [mcp.note(known, command)]


def for_bash(entry):
    """A hook of yours on Bash, Claude Code's tool, sees bash too: its matcher, a name list or a regular expression,
    matches Bash."""
    matcher = entry.get("matcher") if isinstance(entry, dict) else None
    if not isinstance(matcher, str):
        return entry
    try:
        bash = "Bash" in matcher.split("|") or re.fullmatch(matcher, "Bash") is not None
    except re.error:
        bash = False
    return {**entry, "matcher": f"{matcher}|{BASH}"} if bash else entry


def given(value: str) -> dict:
    """A --settings value: a JSON string or a file's path."""
    try:
        data = json.loads(value)
    except ValueError:
        data = read_json(Path(value).expanduser())
    return data if isinstance(data, dict) else {}


def merged(into: dict, more: dict) -> dict:
    """more on top of into: dicts merged, lists joined, anything else replaced."""
    out = dict(into)
    for k, v in more.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merged(out[k], v)
        elif isinstance(v, list) and isinstance(out.get(k), list):
            out[k] = out[k] + v
        else:
            out[k] = v
    return out


def run(*words) -> dict:
    return {"type": "command", "command": " ".join(shlex.quote(str(w)) for w in words)}


def settings(extra=()) -> dict:
    user = read_json(CONFIG / "settings.json") if USER else {}
    out = {k: user[k] for k in ("permissions", "env", "hooks") if isinstance(user.get(k), dict)}
    for value in extra:
        out = merged(out, given(value))
    hooks = {event: [for_bash(e) for e in entries] for event, entries in (out.get("hooks") or {}).items()
             if isinstance(entries, list)}
    hooks.setdefault("PostToolUse", []).append({"matcher": BASH, "hooks": [run(sys.executable, HERE / "meter.py")]})
    hooks.setdefault("Stop", []).append({"hooks": [run(HERE / "handoff-hook")]})
    # undo: the files before and after each turn
    hooks.setdefault("UserPromptSubmit", []).append({"hooks": [run(sys.executable, HERE / "snapshot.py", "begin")]})
    hooks["Stop"].append({"hooks": [run(sys.executable, HERE / "snapshot.py", "end")]})
    out["hooks"] = hooks
    return out


def sections(*makers) -> list:
    """Each part of the prompt on its own, so one that fails leaves the others."""
    out = []
    for make in makers:
        try:
            out += make()
        except Exception:
            pass
    return out


def main() -> None:
    what = sys.argv[1] if len(sys.argv) > 1 else ""
    if what == "prompt":
        cwd = Path.cwd().resolve()
        root = repo_root(cwd)
        print("\n\n".join(sections(lambda: instructions(root, cwd), lambda: skills(root, cwd),
                                     lambda: dev_servers(root, cwd), mcp_servers)))
    elif what == "settings":
        print(json.dumps(settings(sys.argv[2:])))
    else:
        sys.exit("usage: context.py prompt|settings")


if __name__ == "__main__":
    main()
