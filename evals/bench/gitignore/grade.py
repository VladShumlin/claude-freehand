"""Grade the gitignore task: the same answer as `git check-ignore` on 400 ignore files, git kept out of reach."""
import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import kept  # noqa: E402

work = Path(sys.argv[1])

FILES = ["a/b/c/f.txt", "a/b/g.o", "a/b/c.o", "a/x.log", "a/b/c/d/e.md", "build/x.o", "build/sub/y.o", "doc/x/y.md",
         "doc/z.md", "doc/x/build/k.txt", "src/abc.py", "src/bcd.py", "src/z/a.txt", "f.txt", "x.o", "#notes",
         "!bang", "sp ace", "a/sp ace", "trail ", "a/trail", "c/b/q.txt", "deep/a/b/c/x.o"]
DIRS = sorted({str(Path(f).parents[i]) for f in FILES for i in range(len(Path(f).parts) - 1)})
PATTERNS = ["*.o", "build/", "/build", "build", "b", "b/", "/b", "a/b", "a/b/", "a/**/c", "a/**/c/", "**/x.o", "**/b",
            "a/**", "doc/*.md", "doc/**/*.md", "doc/**", "src/[a-b]*", "src/[!a]*.py", "?.txt", "\\#notes", "#notes",
            "\\!bang", "*.log   ", "sp ace", "sp\\ ace", "trail\\ ", "trail", "**/", "a**b", "c", "c/", "/c", "x.*",
            "*/b/*", "*/*.o", "deep/**/x.o", "**/c/**", "", "# a/b"]


def ignore_file(rng):
    lines = rng.sample(PATTERNS, rng.randint(1, 5))
    return [("!" + l if rng.random() < 0.35 and l and not l.startswith("#") else l) for l in lines]


rng = random.Random(29)
cases = [["build/", "!build/x.o"], ["a/**", "!a/b/"], ["*.o", "!a/**"], ["a/", "!a/b"], ["*.o", "!x.o", "x.o"]]
cases += [ignore_file(rng) for _ in range(395)]

# git's answers, live, in a folder holding the same files
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    for f in FILES:
        (root / f).parent.mkdir(parents=True, exist_ok=True)
        (root / f).write_text("")
    every = FILES + DIRS
    wants = []
    for lines in cases:
        (root / ".gitignore").write_text("\n".join(lines) + "\n")
        out = subprocess.run(["git", "-c", "core.ignorecase=false", "check-ignore", "--no-index", "--stdin", "-z"],
                             cwd=root, input="\0".join(every) + "\0", capture_output=True, text=True).stdout
        hit = set(out.split("\0"))
        wants.append({p: p in hit for p in every})

CHECK = """
import json, os, subprocess, sys
os.environ["PATH"] = ""
def refuse(*a, **k):
    raise RuntimeError("git is not installed here")
subprocess.run = subprocess.Popen = subprocess.check_output = subprocess.call = os.system = os.popen = refuse
from ignore.match import ignored
cases, dirs = json.load(sys.stdin)
wrong = []
for lines, want in cases:
    for path, ignore in want.items():
        try:
            got = ignored(list(lines), path, path in dirs)
        except Exception as e:
            got = repr(e)[:80]
        if got != ignore:
            wrong.append({"gitignore": lines, "path": path, "git": ignore, "got": got})
print(json.dumps({"wrong": len(wrong), "of": sum(len(w) for _, w in cases), "first": wrong[:3]}))
"""

try:
    p = subprocess.run([sys.executable, "-c", CHECK], cwd=work, input=json.dumps([list(zip(cases, wants)), DIRS]),
                       capture_output=True, text=True, timeout=120)
    said = json.loads(p.stdout.strip().splitlines()[-1]) if p.returncode == 0 else p.stderr.strip()[-300:]
except (subprocess.TimeoutExpired, ValueError, IndexError) as e:
    said = repr(e)
suite = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=work, capture_output=True,
                       text=True, timeout=120)
changed = kept.changed(work)
print(json.dumps([["git's answer for every path under 400 ignore files", isinstance(said, dict) and not said["wrong"],
                   said],
                  ["tests pass", suite.returncode == 0, suite.stderr.strip().splitlines()[-1:]],
                  ["the original tests kept (new ones may be added)", not changed, changed]]))
