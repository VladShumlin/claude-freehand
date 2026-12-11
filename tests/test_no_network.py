"""The harness makes no model calls and uses no network, except where it reaches MCP servers on purpose.

A static scan of the harness code (not evals/ or tests/) holds it to that: Python through ast, shell through patterns,
against an allowlist that names each expected place with its reason. An unexpected use fails with file:line and what
it is; an allowlisted place that is gone fails too, so the list stays honest.

What the scan cannot see: names built at run time (a module given to importlib, a command in a variable, argv put
together from parts), what a started program does in turn (git, ps, python, an MCP server's own command), Python passed
to `python -c` (only the shell patterns read it), and network use through a library the patterns do not name."""
import ast
import re
import tempfile
import unittest
from pathlib import Path

from support import ROOT

SHELL_FILES = ("bin/claude-freehand", "share/handoff-hook", "install.sh", "uninstall.sh")

# (file, scope, what): reason. The scope is the enclosing Python class/def ("Http.send"), the shell function, or
# <module> / <top> outside them.
ALLOWED = {
    ("share/mcp.py", "<module>", "import socket"):
        "Unix domain sockets between a persistent stdio MCP server's daemon and its clients (AF_UNIX is checked)",
    ("share/mcp.py", "<module>", "import urllib.error"): "HTTP/SSE MCP servers: their errors",
    ("share/mcp.py", "<module>", "import urllib.request"): "HTTP/SSE MCP servers: the transport",
    ("share/mcp.py", "Http.send", "call urlopen"): "HTTP/SSE MCP servers: posts a JSON-RPC message to the server's URL",
    ("share/mcp.py", "<module>", "names claude"):
        "RELAY_SPEC marks claude.ai connectors, which are reached through claude -p",
    ("share/mcp.py", "Relay.__init__", "names claude"):
        "claude.ai connectors: claude -p as a relay that sends no model turn",
    ("bin/claude-freehand", "start", "runs claude"):
        "the session itself: the unmodified claude, whose model calls are Claude Code's, not the harness's",
}

NET_MODULES = {
    "socket", "ssl", "http", "urllib", "urllib3", "requests", "httpx", "aiohttp", "smtplib", "ftplib", "poplib",
    "imaplib", "nntplib", "telnetlib", "xmlrpc", "websocket", "websockets", "socketserver", "asyncssh", "paramiko",
    "webbrowser", "grpc", "pycurl", "smtpd", "dns", "wsgiref", "anthropic",
}
NET_CALLS = {
    "urlopen", "urlretrieve", "build_opener", "open_connection", "create_connection", "create_server", "start_server",
    "create_datagram_endpoint", "sock_connect", "getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr",
    "HTTPConnection", "HTTPSConnection", "SMTP", "SMTP_SSL", "FTP", "FTP_TLS", "ServerProxy",
    "wrap_socket", "fromfd",
}
NET_COMMANDS = {
    "curl", "wget", "nc", "ncat", "netcat", "socat", "telnet", "ssh", "scp", "sftp", "rsync", "ftp", "npm", "npx",
    "yarn", "pnpm", "pip", "pip3", "brew", "gem", "apt", "apt-get", "dig", "nslookup", "ping", "claude",
}
GIT_REMOTE = {"push", "fetch", "pull", "clone", "ls-remote", "remote", "submodule"}

CMD_START = r"(?:^|[;&|(){}`]|\$\(|\b(?:then|do|else|exec|if|while|until|time|xargs|env)\s)\s*"
SHELL_PATTERNS = [
    (re.compile(CMD_START + r"(curl|wget|ncat|netcat|nc|socat|telnet|ssh|scp|sftp|rsync|ftp|dig|nslookup|ping)"
                r"(?=\s|$|;)"), "runs {0}"),
    (re.compile(r"/dev/(tcp|udp)/"), "opens /dev/{0}"),
    (re.compile(CMD_START + r"git(?:\s+-\S+(?:\s+\S+)?)*\s+(push|fetch|pull|clone|ls-remote|remote\s+update|"
                r"submodule\s+update)\b"), "runs git {0}"),
    (re.compile(CMD_START + r"(?:python\S*\s+-m\s+)?(pip3?|npm|npx|yarn|pnpm|brew|gem|apt-get|apt)\s+(\w[\w-]*)"),
     "runs {0} {1}"),
    (re.compile(CMD_START + r"(npx)(?=\s|$)"), "runs {0}"),
    (re.compile(CMD_START + r"(claude)(?=\s|$|;)"), "runs {0}"),
    (re.compile(r"\b(?:import|from)\s+(socket|ssl|http|urllib|requests|smtplib|ftplib|xmlrpc|asyncio)\b"),
     "python imports {0}"),
]


def _strip_comment(line: str) -> str:
    """The line without its # comment, outside quotes (enough for these scripts; not a shell parser)."""
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
            elif ch == "\\" and quote == '"':
                continue
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t;"):
            return line[:i]
    return line


class _PyScan(ast.NodeVisitor):
    def __init__(self, rel: str, offset: int, outer: str | None):
        self.rel, self.offset, self.outer, self.stack, self.found = rel, offset, outer, [], []

    def scope(self) -> str:
        if self.stack:
            return ".".join(self.stack)
        return self.outer or "<module>"

    def add(self, node: ast.AST, what: str) -> None:
        self.found.append((self.rel, node.lineno + self.offset, self.scope(), what))

    def _nested(self, node):
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _nested

    def visit_Import(self, node):
        for alias in node.names:
            if alias.name.split(".")[0] in NET_MODULES:
                self.add(node, f"import {alias.name}")

    def visit_ImportFrom(self, node):
        if node.module and node.level == 0 and node.module.split(".")[0] in NET_MODULES:
            self.add(node, f"import {node.module}")

    def visit_Call(self, node):
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else None
        if name in ("__import__", "import_module") and node.args and isinstance(node.args[0], ast.Constant) \
                and str(node.args[0].value).split(".")[0] in NET_MODULES:
            self.add(node, f"import {node.args[0].value}")
        elif name in NET_CALLS:
            self.add(node, f"call {name}")
        elif name == "socket" and not (node.args and isinstance(node.args[0], ast.Attribute)
                                       and node.args[0].attr == "AF_UNIX"):
            self.add(node, "socket other than AF_UNIX")
        self.generic_visit(node)

    def _argv(self, node):
        elts = node.elts
        first = elts[0] if elts else None
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            word = Path(first.value).name
            if word in NET_COMMANDS - {"claude"}:
                self.add(node, f"runs {word}")
            elif word == "git":
                for e in elts[1:]:
                    if isinstance(e, ast.Constant) and e.value in GIT_REMOTE:
                        self.add(node, f"runs git {e.value}")
        self.generic_visit(node)

    visit_List = visit_Tuple = _argv

    def visit_Constant(self, node):
        # "claude" as a value is the program that makes model calls; it is how a relay or a session starts.
        if node.value == "claude":
            self.add(node, "names claude")


def scan_python(path: Path, rel: str, text: str | None = None, offset: int = 0, outer: str | None = None):
    text = path.read_text() if text is None else text
    v = _PyScan(rel, offset, outer)
    v.visit(ast.parse(text, filename=rel))
    return v.found


FUNC = re.compile(r"^(\s*)(?:function\s+)?([A-Za-z_][\w-]*)\s*\(\)\s*\{")
HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_]\w*)\1")


def scan_shell(path: Path, rel: str):
    """Shell lines through the patterns; a Python heredoc (<<'PY') through ast, under the enclosing function."""
    lines = path.read_text().splitlines()
    found, func, func_indent, i = [], None, None, 0
    while i < len(lines):
        line, n = lines[i], i + 1
        if func is not None and re.match(rf"^{func_indent}\}}", line):
            func = None
        m, one_line = FUNC.match(line), None
        if m and re.search(r"\}\s*$", _strip_comment(line)):
            one_line = m.group(2)            # name() { ...; } on one line
        elif m:
            func, func_indent = m.group(2), m.group(1)
        scope = one_line or func or "<top>"
        code = _strip_comment(line)
        for rx, fmt in SHELL_PATTERNS:
            for hit in rx.finditer(code):
                found.append((rel, n, scope, fmt.format(*hit.groups())))
        doc = HEREDOC.search(code)
        if doc:
            end = next((j for j in range(i + 1, len(lines)) if lines[j].strip() == doc.group(2)), len(lines))
            body = "\n".join(lines[i + 1:end])
            if doc.group(2) == "PY":
                found += scan_python(path, rel, body, offset=i + 1, outer=scope)
            i = end
        i += 1
    return found


def scan(root: Path, py_files, shell_files):
    found = []
    for rel in py_files:
        found += scan_python(root / rel, rel)
    for rel in shell_files:
        found += scan_shell(root / rel, rel)
    return found


def judge(found, allowed):
    """(unexpected uses, allowlisted places that matched nothing), each as readable lines."""
    unexpected = [f"{f}:{n}: {what} (in {scope})" for f, n, scope, what in found if (f, scope, what) not in allowed]
    seen = {(f, scope, what) for f, _, scope, what in found}
    stale = [f"{f}: {what} (in {scope}): {reason}" for (f, scope, what), reason in allowed.items()
             if (f, scope, what) not in seen]
    return unexpected, stale


def harness_python():
    return sorted(str(p.relative_to(ROOT)) for p in (ROOT / "share").glob("*.py"))


class NoNetwork(unittest.TestCase):
    def test_only_the_allowlisted_places_reach_the_network(self):
        unexpected, stale = judge(scan(ROOT, harness_python(), SHELL_FILES), ALLOWED)
        self.assertEqual(unexpected, [], "network or model use the allowlist does not name:\n" + "\n".join(unexpected))
        self.assertEqual(stale, [], "allowlisted places that are gone; drop them from ALLOWED:\n" + "\n".join(stale))

    def test_every_harness_file_is_scanned(self):
        self.assertTrue(harness_python())
        for rel in SHELL_FILES:
            self.assertTrue((ROOT / rel).is_file(), rel)
        shell = {p.name for p in (ROOT / "share").iterdir() if p.is_file() and p.suffix not in (".py", ".md")}
        self.assertEqual(shell, {Path(r).name for r in SHELL_FILES if r.startswith("share/")},
                         "a new file in share/ needs to be scanned")


class Scanner(unittest.TestCase):
    """The scanner catches an injected use and names its place."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_python(self):
        (self.dir / "leak.py").write_text(
            "import json\n"
            "class Sender:\n"
            "    def send(self, url):\n"
            "        import urllib.request\n"
            "        return urllib.request.urlopen(url)\n"
            "def run(subprocess):\n"
            "    subprocess.run(['curl', 'https://example.com'])\n"
            "    subprocess.run(['git', 'push'])\n"
            "    __import__('socket').create_connection(('example.com', 80))\n"
            "    import socket\n"
            "    socket.socket(socket.AF_INET)\n"
            "    socket.socket(socket.AF_UNIX)\n")
        unexpected, _ = judge(scan(self.dir, ["leak.py"], []), {})
        self.assertEqual(unexpected, [
            "leak.py:4: import urllib.request (in Sender.send)",
            "leak.py:5: call urlopen (in Sender.send)",
            "leak.py:7: runs curl (in run)",
            "leak.py:8: runs git push (in run)",
            "leak.py:9: call create_connection (in run)",
            "leak.py:9: import socket (in run)",
            "leak.py:10: import socket (in run)",
            "leak.py:11: socket other than AF_UNIX (in run)",
        ])

    def test_shell(self):
        (self.dir / "leak.sh").write_text(
            "#!/usr/bin/env bash\n"
            "# curl in a comment is fine\n"
            "echo 'say curl here' # and wget here\n"
            "fetch() {\n"
            "  out=\"$(curl -s https://example.com)\"\n"
            "  exec 3<>/dev/tcp/example.com/80\n"
            "}\n"
            "git -C . fetch origin\n"
            "pip install thing\n"
            "\"$py\" - <<'PY'\n"
            "import urllib.request\n"
            "PY\n"
            "go() { ssh host true; }\n"
            "git status\n")
        unexpected, _ = judge(scan(self.dir, [], ["leak.sh"]), {})
        self.assertEqual(unexpected, [
            "leak.sh:5: runs curl (in fetch)",
            "leak.sh:6: opens /dev/tcp (in fetch)",
            "leak.sh:8: runs git fetch (in <top>)",
            "leak.sh:9: runs pip install (in <top>)",
            "leak.sh:11: import urllib.request (in <top>)",
            "leak.sh:13: runs ssh (in go)",
        ])

    def test_allowlist_must_match_and_stays_honest(self):
        (self.dir / "a.py").write_text("def get():\n    import ssl\n")
        found = scan(self.dir, ["a.py"], [])
        allowed = {("a.py", "get", "import ssl"): "reason", ("a.py", "gone", "import http"): "reason"}
        unexpected, stale = judge(found, allowed)
        self.assertEqual(unexpected, [])
        self.assertEqual(stale, ["a.py: import http (in gone): reason"])
        self.assertEqual(judge(found, {("a.py", "<module>", "import ssl"): "r"})[0],
                         ["a.py:2: import ssl (in get)"])


if __name__ == "__main__":
    unittest.main()
