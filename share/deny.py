#!/usr/bin/env python3
"""The person's deny rules, `Bash(...)` entries of permissions.deny, applied by share/shell.py to each command and to
the commands it runs indirectly: a shell started with a command string (`bash -c '…'`, also through `env`, `sudo`,
`xargs` and the like), `eval`, command substitution (`$(…)`, backticks), a heredoc fed to a shell, and the string
literals in an interpreter's inline code (`python3 -c`, `node -e`, `perl -e`, `ruby -e`, `php -r`, `osascript -e`, or
a heredoc fed to one of them), each literal read as a command and a list of literals as one command's words.

Rules come from the --settings file the launcher wrote next to this file (your own and the ones you passed) and from
.claude/settings.json and .claude/settings.local.json in the session's folder and the folders above it up to its
repository's root. A rule is matched as Claude Code matches it: `Bash(git push:*)` a prefix at a word boundary,
`Bash(npm run *)` a pattern where * is anything, `Bash(ls)` the whole command, `Bash` every command.

Not covered, since it cannot be seen in the command's text: a script in a file the command runs, code built at run
time (a variable's value, decoded or concatenated text), a program that runs commands of its own, and aliases or
functions defined in a shell's startup files.

  deny.py <folder> <command>     prints the reason a command is refused, if it is
"""
import fnmatch
import json
import os
import re
import shlex
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish"}
# interpreter: the options whose next argument is inline code
INLINE = {"python": ("-c",), "node": ("-e", "--eval", "-p", "--print"), "deno": ("eval",), "bun": ("-e", "--eval"),
          "perl": ("-e", "-E"), "ruby": ("-e",), "php": ("-r",), "osascript": ("-e",), "lua": ("-e",),
          "Rscript": ("-e",), "tclsh": (), "awk": ()}
# words that run the rest of the line as a command, with how many arguments of their own come after their options
WRAPPERS = {"sudo": 0, "env": 0, "nohup": 0, "time": 0, "command": 0, "exec": 0, "nice": 0, "xargs": 0, "timeout": 1,
            "doas": 0, "caffeinate": 0, "stdbuf": 0, "watch": 0, "chronic": 0, "unbuffer": 0}
DEPTH = 6


def interpreter(word: str) -> str | None:
    name = os.path.basename(word)
    base = re.sub(r"[\d.]+$", "", name)                    # python3.14 -> python
    return base if base in INLINE else None


def rules(folder: str) -> list:
    """The Bash deny rules in force for commands run in folder."""
    files = [HERE / "settings.json"]
    here = Path(folder).resolve()
    for d in [here, *here.parents]:
        files += [d / ".claude" / "settings.json", d / ".claude" / "settings.local.json"]
        if (d / ".git").exists() or d == Path.home():
            break
    found = []
    for f in files:
        try:
            deny = json.loads(f.read_text(encoding="utf-8")).get("permissions", {}).get("deny") or []
        except (OSError, ValueError, AttributeError):
            continue
        found += [r for r in deny if isinstance(r, str) and re.fullmatch(r"Bash(\(.*\))?", r.strip(), re.S)
                  and r not in found]
    return found


def matches(rule: str, command: str) -> bool:
    inner = re.fullmatch(r"Bash(?:\((.*)\))?", rule.strip(), re.S).group(1)
    command = " ".join(command.split())
    if inner is None or inner.strip() in ("", "*", ":*"):
        return bool(command)
    inner = inner.strip()
    if inner.endswith(":*"):
        head = " ".join(inner[:-2].split())
        return command == head or command.startswith(head + " ")
    if "*" in inner:
        return fnmatch.fnmatchcase(command, " ".join(inner.split()).replace("[", "[[]"))
    return command == " ".join(inner.split())


def literals(code: str) -> list:
    """The string literals in some code, each read as a command, and each bracketed list of them as one."""
    strings = r"""'((?:[^'\\\n]|\\.)*)'|"((?:[^"\\\n]|\\.)*)"|`([^`]*)`"""
    out = [a or b or c for a, b, c in re.findall(strings, code)]
    for group in re.findall(r"[\[(]\s*((?:(?:" + strings + r")\s*,\s*)+(?:" + strings + r")?)\s*[\])]", code):
        words = [a or b or c for a, b, c in re.findall(strings, group[0])]
        out.append(" ".join(words))
    return [s for s in out if s.strip()]


def heredocs(text: str) -> list:
    """(the line that starts it, its body) for each heredoc in a command."""
    out = []
    for m in re.finditer(HEREDOC, text, re.S | re.M):
        out.append((m.group(1).splitlines()[-1] if m.group(1) else "", m.group(4)))
    return out


HEREDOC = r"^(.*?)<<-?\s*(['\"]?)([A-Za-z_][\w.-]*)\2[^\n]*\n(.*?)^\s*\3\s*$"


def simple_commands(text: str) -> list:
    """The words of each simple command in a command line, split at ; & | && || ( ) and new lines; heredoc bodies,
    which are data, left out."""
    text = re.sub(HEREDOC, lambda m: m.group(0).split("\n", 1)[0], text, flags=re.S | re.M)
    try:
        lex = shlex.shlex(text, posix=True, punctuation_chars=";&|()<>\n")
        lex.whitespace = " \t\r"
        lex.whitespace_split = True
        lex.commenters = "#"
        tokens = list(lex)
    except ValueError:                                     # unbalanced quotes: what words there are
        tokens = text.split()
    out, words, target = [], [], False
    for t in tokens:
        if t and set(t) <= set(";&|()\n"):
            out.append(words)
            words, target = [], False
        elif t and set(t) <= set("<>&"):                   # a redirection: its target is not a word of the command
            target = True
        elif target:
            target = False
        else:
            words.append(t)
    out.append(words)
    return [ws for ws in out if ws]


def check(text: str, deny: list, depth: int = 0, via: str = "") -> tuple | None:
    """(rule, the command it matched, how it was run) for the first denied command in text, else None."""
    if depth > DEPTH or not text.strip():
        return None
    for start, body in heredocs(text):
        words = start.split()
        first = os.path.basename(words[0]) if words else ""
        if first in SHELLS:
            hit = check(body, deny, depth + 1, f"a heredoc fed to {first}")
        elif first and interpreter(first):
            hit = code(body, deny, depth, f"a heredoc fed to {first}")
        else:
            hit = None
        if hit:
            return hit
    for found in re.findall(r"\$\(([^()]*)\)|`([^`]*)`", text):
        hit = check(found[0] or found[1], deny, depth + 1, "command substitution")
        if hit:
            return hit
    for words in simple_commands(text):
        hit = words_check(words, deny, depth, via)
        if hit:
            return hit
    return None


def code(text: str, deny: list, depth: int, via: str) -> tuple | None:
    for lit in literals(text):
        hit = check(lit, deny, depth + 1, via)
        if hit:
            return hit
    return None


def words_check(words: list, deny: list, depth: int, via: str) -> tuple | None:
    while words and re.fullmatch(r"[A-Za-z_]\w*=.*", words[0], re.S):      # FOO=1 cmd
        words = words[1:]
    if not words:
        return None
    first = os.path.basename(words[0])
    line = " ".join([first, *words[1:]])
    for rule in deny:
        if matches(rule, line) or matches(rule, " ".join(words)):
            return rule, line, via
    rest = words[1:]
    if first in WRAPPERS:
        while rest and (rest[0].startswith("-") or re.fullmatch(r"[A-Za-z_]\w*=.*", rest[0], re.S)):
            rest = rest[1:]
        return words_check(rest[WRAPPERS[first]:], deny, depth + 1, via or f"run through {first}")
    if first == "eval":
        return check(" ".join(rest), deny, depth + 1, "eval")
    if first in SHELLS:
        for i, w in enumerate(rest[:-1]):
            if w.startswith("-") and not w.startswith("--") and "c" in w:
                return check(rest[i + 1], deny, depth + 1, f"{first} {w}")
        return None
    kind = interpreter(first)
    if kind:
        for i, w in enumerate(rest[:-1]):
            if w in INLINE[kind] or (kind == "python" and w.startswith("-") and w.endswith("c") and "-" != w):
                return code(rest[i + 1], deny, depth, f"{first} {w}")
    return None


def refused(folder: str, command: str) -> str | None:
    """Why the command is refused, naming the rule, or None."""
    deny = rules(folder)
    hit = check(command, deny) if deny else None
    if not hit:
        return None
    rule, line, via = hit
    return f"the deny rule {rule} matches `{line[:200]}`" + (f", run inside {via}" if via else "")


if __name__ == "__main__":
    print(refused(sys.argv[1], sys.argv[2]) or "")
