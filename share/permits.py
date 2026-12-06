#!/usr/bin/env python3
"""Your Bash(...) ask and allow rules for claude-freehand's bash tool (share/shell.py), as a PreToolUse hook: Claude
Code applies them to its own Bash tool only. Rules come from ~/.claude/settings.json and the folder's
.claude/settings.json and .claude/settings.local.json. A command is split at ;, &, &&, ||, | and new lines: ask if
any part matches an ask rule, allow only if every part matches an allow rule, none matches a deny rule and none runs a
command inside another ($(…), backquotes, <(…) or >(…)); otherwise Claude Code decides, as for any tool (auto mode's
check, or asking you). Deny rules do not block bash: matching text cannot hold a command back, since bash can say
the same command many ways. They only keep your allow rules from letting a command through. Rule forms, as in Claude
Code: Bash (every command), Bash(git push:*) (that command and its arguments), Bash(npm run *) (* matches anything),
Bash(make test) (exactly that)."""
import fnmatch
import json
import re
import sys
from pathlib import Path

ORDER = ("deny", "ask", "allow")


def rules(cwd: Path) -> dict:
    out = {kind: [] for kind in ORDER}
    for path in (Path.home() / ".claude" / "settings.json", cwd / ".claude" / "settings.json",
                 cwd / ".claude" / "settings.local.json"):
        try:
            permissions = json.loads(path.read_text(encoding="utf-8")).get("permissions") or {}
        except (OSError, ValueError, AttributeError):
            continue
        for kind in ORDER:
            for rule in permissions.get(kind) or []:
                m = re.fullmatch(r"Bash(?:\((.*)\))?", str(rule).strip(), re.S)
                if m:
                    out[kind].append((str(rule), (m.group(1) or "").strip()))
    return out


def matches(pattern: str, part: str) -> bool:
    if not pattern:
        return True
    if pattern.endswith(":*"):
        prefix = pattern[:-2].strip()
        return part == prefix or part.startswith(prefix + " ")
    if "*" in pattern:
        return fnmatch.fnmatchcase(part, pattern.replace("[", "[[]"))
    return part == pattern


def parts(command: str) -> list:
    pieces = re.split(r"&&|\|\||(?<![<>])&(?!>)|[;|\n]", command)          # 2>&1 and &> are not splits
    return [" ".join(p.split()) for p in pieces if p.strip()]


def decide(command: str, found: dict):
    split = parts(command)
    inner = [p for a, b, c in re.findall(r"\$\(([^()]*)\)|`([^`]*)`|[<>]\(([^()]*)\)", command)
             for p in parts(a or b or c)]
    for rule, pattern in found["ask"]:
        if any(matches(pattern, p) for p in split + inner):
            return "ask", rule
    nested = any(s in command for s in ("$(", "`", "<(", ">("))
    denied = any(matches(pattern, p) for _, pattern in found["deny"] for p in split + inner)
    if split and not nested and not denied and all(any(matches(pat, p) for _, pat in found["allow"]) for p in split):
        return "allow", "your allow rules"
    return None, None


def main() -> None:
    try:
        event = json.load(sys.stdin)
        command = str((event.get("tool_input") or {}).get("command") or "")
        kind, rule = decide(command, rules(Path(event.get("cwd") or ".")))
    except Exception:                                      # a hook must not stop the session: Claude Code decides
        return
    if kind:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": kind,
                                                 "permissionDecisionReason": f"{rule} (claude-freehand)"}}))


if __name__ == "__main__":
    main()
