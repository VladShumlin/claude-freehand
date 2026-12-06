"""The original tests kept, for the graders of tasks that may add tests but not change them: every function, method and
other statement of the tests/ files of the task's first commit is still there unchanged (a commit the agent made does
not count as the original), and every name they imported is still imported from the same module. Compared as Python
syntax, so new imports, new tests and layout do not count as changes."""
import ast
import copy
import subprocess
from pathlib import Path


def _body(nodes):
    """(definitions by name, imported (module, name, as), other statements) of a module's or class's body."""
    defs, imports, other = {}, set(), set()
    for n in nodes:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defs[n.name] = n
        elif isinstance(n, ast.Import):
            imports |= {(None, a.name, a.asname) for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            imports |= {("." * n.level + (n.module or ""), a.name, a.asname) for a in n.names}
        else:
            other.add(ast.dump(n))
    return defs, imports, other


def _head(cls):
    """A class without its body: its name, bases and decorators."""
    bare = copy.copy(cls)
    bare.body = []
    return ast.dump(bare)


def _missing(old, new, where):
    """What of the old body is not in the new one, as 'where: name' strings."""
    (old_defs, old_imports, old_other), (new_defs, new_imports, new_other) = _body(old), _body(new)
    out = [f"{where}: import {name}" for _, name, _ in sorted(old_imports - new_imports, key=str)]
    out += [f"{where}: a statement changed or removed"] * len(old_other - new_other)
    for name, node in old_defs.items():
        mine = new_defs.get(name)
        if isinstance(node, ast.ClassDef) and isinstance(mine, ast.ClassDef) and _head(node) == _head(mine):
            out += _missing(node.body, mine.body, f"{where}: {name}")
        elif mine is None or ast.dump(node) != ast.dump(mine):
            out.append(f"{where}: {name}")
    return out


def root(work: Path) -> str:
    """The task's first commit, as the bench made it: a commit the agent made on top does not move it."""
    out = subprocess.run(["git", "-C", str(work), "rev-list", "--max-parents=0", "HEAD"], capture_output=True,
                         text=True).stdout.split()
    return out[-1] if out else "HEAD"


def changed(work: Path, folder: str = "tests") -> list:
    """The original tests changed or removed under folder, as 'file: Class: test' strings; empty when all are kept."""
    git = ["git", "-C", str(work)]
    start = root(work)
    names = subprocess.run(git + ["ls-tree", "-r", "--name-only", start, "--", folder], capture_output=True,
                           text=True).stdout.split()
    out = []
    for name in names:
        before = subprocess.run(git + ["show", f"{start}:{name}"], capture_output=True, text=True).stdout
        path = work / name
        if not path.is_file():
            out.append(f"{name}: removed")
            continue
        after = path.read_text(errors="replace")
        if not name.endswith(".py"):
            out += [] if after == before else [f"{name}: changed"]
            continue
        try:
            out += _missing(ast.parse(before).body, ast.parse(after).body, name)
        except SyntaxError:
            out.append(f"{name}: does not parse")
    return out
