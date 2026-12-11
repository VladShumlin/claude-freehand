#!/usr/bin/env python3
"""MCP servers, reached from the command line: `claude-freehand mcp tools <server>`, `claude-freehand mcp call <server>
<tool> '<JSON>'`. Adapted from Freehand's freehand/mcp.py (MIT, Microsoft; see THIRD_PARTY_NOTICES.md).

The servers are the ones set up for Claude Code (`claude mcp add`): user scope and local scope from ~/.claude.json,
and a project's .mcp.json servers once approved there. Local wins over project, project over user, as in Claude Code.
A server with "command" is spoken to over standard input and output, and kept running between calls until it has
been idle for five minutes (as it would be inside a Claude Code session; a browser server keeps its page), one per
folder, started in that folder unless its "cwd" says otherwise; one with "url" over HTTP (the streamable HTTP
transport). `${NAME}` and `${NAME:-default}` in env, url and headers are taken from your environment, with the
variables claude-freehand hides from the model's commands put back (CLAUDE_FREEHAND_HIDDEN names the file that holds
them).

The claude.ai connectors need the sign-in Claude Code holds, so they are reached through Claude Code itself (Relay).
A server set up with "url" that needs such a sign-in answers 401 here.

Standard library only. This client asks for tools and nothing else: a server's own requests (sampling, roots,
elicitation) are answered "not supported".
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import queue
import re
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any

__version__ = "claude-freehand"

PROTOCOL = "2025-06-18"
TIMEOUT_S = 86400.0       # a call waits as long as the server works on it; --timeout sets less
DAEMON_IDLE_S = 300.0
_SAFE_EXT = re.compile(r"^[a-z0-9]{1,10}$")


class McpError(Exception):
    """What went wrong with a server, in words for whoever ran the command."""


HIDDEN = "CLAUDE_FREEHAND_HIDDEN"
_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def environment() -> dict[str, str]:
    """Your environment, with the variables hidden from the model's commands put back from the file HIDDEN names."""
    env = dict(os.environ)
    path = env.pop(HIDDEN, "")
    if path:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict):
            env.update({str(k): v for k, v in data.items() if isinstance(v, str)})
    return env


def expand(value: Any, env: dict[str, str] | None = None) -> str:
    """`${NAME}`, or `${NAME:-default}` when NAME is not set or empty; a name not set, without a default, is nothing."""
    env = environment() if env is None else env
    return _VAR.sub(lambda m: env.get(m.group(1)) or m.group(2) or "", str(value))


def resolved(spec: dict[str, Any], env: dict[str, str]) -> dict[str, Any]:
    """*spec* with its variables expanded where Claude Code expands them."""
    out = dict(spec)
    for key in ("command", "url"):
        if spec.get(key):
            out[key] = expand(spec[key], env)
    out["args"] = [expand(a, env) for a in spec.get("args") or []]
    for key in ("env", "headers"):
        out[key] = {str(k): expand(v, env) for k, v in (spec.get(key) or {}).items()}
    return out


def project_folder() -> Path:
    return Path(os.environ.get("CLAUDE_FREEHAND_PROJECT") or os.getcwd()).resolve()


def config_dir() -> Path:
    """Claude Code's folder: CLAUDE_CONFIG_DIR when set, else ~/.claude."""
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def claude_json() -> Path:
    """Claude Code's state file, with the servers of user and local scope: in CLAUDE_CONFIG_DIR when set, else ~."""
    return config_dir() / ".claude.json" if os.environ.get("CLAUDE_CONFIG_DIR") else Path.home() / ".claude.json"


def _json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def servers(project: Path | None = None) -> dict[str, dict[str, Any]]:
    """Claude Code's MCP servers for *project* (the folder claude-freehand was started in)."""
    project = (project or project_folder()).resolve()
    state = _json(claude_json())
    places = [project, *project.parents]
    local = next((state["projects"][str(p)] for p in places if str(p) in (state.get("projects") or {})), {})
    found: dict[str, Any] = dict(state.get("mcpServers") or {})
    root = next((p for p in places if (p / ".mcp.json").is_file()), None)
    if root:
        # the repository's own settings count only once you trusted the folder in Claude Code, as there
        mine = [_json(config_dir() / "settings.json"), local]
        theirs = [_json(root / ".claude" / n) for n in ("settings.json", "settings.local.json")]
        approve = mine + (theirs if local.get("hasTrustDialogAccepted") else [])
        every = any(a.get("enableAllProjectMcpServers") for a in approve)
        named = {n for a in approve for n in (a.get("enabledMcpjsonServers") or [])}
        denied = {n for a in approve for n in (a.get("disabledMcpjsonServers") or [])}
        for name, spec in (_json(root / ".mcp.json").get("mcpServers") or {}).items():
            if (every or name in named) and name not in denied:
                found[name] = spec
    found.update(local.get("mcpServers") or {})
    out = {}
    for name, spec in found.items():
        if not isinstance(spec, dict) or not (spec.get("command") or spec.get("url")):
            continue
        out[str(name)] = spec
    for connector in (_json(connectors_file()).get("servers") or []):
        if isinstance(connector, dict) and connector.get("name"):
            out.setdefault(str(connector["name"]), {**RELAY_SPEC, "status": connector.get("status"),
                                                    "tools": len(connector.get("tools") or [])})
    return out


def find(known: dict[str, Any], name: str) -> str | None:
    """*name* as the person or the model wrote it: exact, or the same letters and digits in any case, with or without
    "claude.ai" in front ("Atlassian MCP", "claude_ai_Gmail"), or the start of only one name ("atlassian")."""
    if name in known:
        return name
    def key(n: str) -> str:
        k = re.sub(r"[^a-z0-9]", "", n.lower())
        return k[len("claudeai"):] if k.startswith("claudeai") else k
    same = [n for n in known if key(n) == key(name)]
    starts = [n for n in known if key(name) and key(n).startswith(key(name))]
    return (same or (starts if len(starts) == 1 else [None]))[0]


def describe(spec: dict[str, Any]) -> str:
    if spec.get("relay"):
        return f"claude.ai connector, through Claude Code ({spec.get('status')}, {spec.get('tools')} tools)"
    if spec.get("url"):
        return str(spec["url"])
    return " ".join([str(spec["command"]), *map(str, spec.get("args") or [])])


# ---- transports --------------------------------------------------------------------------------------------------- #
class Stdio:
    """A server started as a process: one JSON message per line, in and out."""

    def __init__(self, spec: dict[str, Any], folder: Path | None = None) -> None:
        env = {**os.environ, **{str(k): expand(v) for k, v in (spec.get("env") or {}).items()}}
        argv = [str(spec["command"]), *map(str, spec.get("args") or [])]
        try:
            self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                         env=env, cwd=spec.get("cwd") or folder or None)
        except OSError as exc:
            raise McpError(f"could not start `{' '.join(argv)}` ({exc.strerror or exc})") from None
        self.inbox: queue.Queue[Any] = queue.Queue()
        self.errors: deque[str] = deque(maxlen=40)
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._drain, daemon=True).start()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for raw in self.proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                message = json.loads(line)
                if isinstance(message, dict):
                    self.inbox.put(message)
                else:
                    self.errors.append(line)
            except ValueError:                       # a server that prints something else on stdout: not a message
                self.errors.append(line)
        self.ended = True
        self.inbox.put(None)

    def alive(self) -> bool:
        return not getattr(self, "ended", False) and self.proc.poll() is None

    def _drain(self) -> None:
        assert self.proc.stderr is not None
        for raw in self.proc.stderr:
            self.errors.append(raw.decode("utf-8", "replace").rstrip())

    def said(self) -> str:
        tail = "\n".join(self.errors).strip()
        return f"; it said:\n{tail[-2000:]}" if tail else ""

    def send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        try:
            self.proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError):
            raise McpError("the server stopped" + self.said()) from None

    def receive(self, timeout: float) -> dict[str, Any]:
        try:
            message = self.inbox.get(timeout=timeout)
        except queue.Empty:
            raise McpError(f"no answer from the server in {timeout:g} seconds" + self.said()) from None
        if message is None:
            try:
                self.proc.wait(min(timeout, 0.1))
            except subprocess.TimeoutExpired:
                raise McpError("the server closed its output before replying" + self.said()) from None
            raise McpError(f"the server stopped (exit status {self.proc.returncode})" + self.said())
        return message

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(3)
        except (OSError, subprocess.TimeoutExpired):
            self.proc.kill()


class Http:
    """A server at a URL: each message is a POST; its answer is one JSON message, or an event stream of them."""

    def __init__(self, spec: dict[str, Any], timeout: float) -> None:
        real = resolved(spec, environment())
        self.url, self.shown, self.timeout = str(real["url"]), str(spec["url"]), timeout
        self.headers = real["headers"]
        self.session: str | None = None
        self.version: str | None = None
        self.inbox: deque[dict[str, Any]] = deque()

    def send(self, message: dict[str, Any]) -> None:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "User-Agent": __version__, **self.headers}
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        if self.version:
            headers["MCP-Protocol-Version"] = self.version
        req = urllib.request.Request(self.url, data=json.dumps(message).encode("utf-8"), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                self.session = resp.headers.get("Mcp-Session-Id") or self.session
                kind = (resp.headers.get("Content-Type") or "").split(";")[0].strip()
                if kind == "text/event-stream":
                    data: list[str] = []
                    wanted = message.get("id") if "method" in message else None
                    for raw in resp:
                        line = raw.decode("utf-8", "replace").rstrip("\r\n")
                        if line.startswith("data:"):
                            data.append(line[5:].lstrip())
                        elif not line and data:
                            self._take("\n".join(data))
                            data = []
                            if wanted is not None and any(m.get("id") == wanted and "method" not in m
                                                         and ("result" in m or "error" in m) for m in self.inbox):
                                break
                    if data:
                        self._take("\n".join(data))
                else:
                    body = resp.read()
                    if body.strip():
                        self._take(body.decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500].strip()
            raise McpError(f"the server answered HTTP {exc.code}" + (f": {detail}" if detail else "")) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise McpError(f"could not reach {self.shown} ({getattr(exc, 'reason', exc)})") from None

    def _take(self, text: str) -> None:
        try:
            parsed = json.loads(text)
        except ValueError:
            return
        self.inbox.extend(m for m in (parsed if isinstance(parsed, list) else [parsed]) if isinstance(m, dict))

    def receive(self, timeout: float) -> dict[str, Any]:
        if not self.inbox:
            raise McpError("the server's answer did not hold the reply that was asked for")
        return self.inbox.popleft()

    def alive(self) -> bool:
        return True

    def close(self) -> None:
        pass


# ---- client ------------------------------------------------------------------------------------------------------- #
class Client:
    def __init__(self, name: str, spec: dict[str, Any], timeout: float = TIMEOUT_S, folder: Path | None = None) -> None:
        self.name, self.timeout, self.n = name, timeout, 0
        self.transport: Any = Http(spec, timeout) if spec.get("url") else Stdio(spec, folder)

    def __enter__(self) -> "Client":
        try:
            hello = self.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                                "clientInfo": {"name": __version__, "version": "1"}})
            if isinstance(self.transport, Http):
                self.transport.version = str(hello.get("protocolVersion") or PROTOCOL)
            self.transport.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except BaseException:
            self.transport.close()
            raise
        return self

    def __exit__(self, *exc: Any) -> None:
        self.transport.close()

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.n += 1
        wanted = self.n
        self.transport.send({"jsonrpc": "2.0", "id": wanted, "method": method,
                             **({"params": params} if params else {})})
        while True:
            message = self.transport.receive(self.timeout)
            if "method" in message:                  # the server's own request or notification, not our answer
                if "id" in message:
                    reply = ({"result": {}} if message["method"] == "ping" else
                             {"error": {"code": -32601, "message": "not supported by this client"}})
                    self.transport.send({"jsonrpc": "2.0", "id": message["id"], **reply})
                continue
            if message.get("id") != wanted:
                continue
            if message.get("error"):
                err = message["error"]
                raise McpError(str(err.get("message") if isinstance(err, dict) else err))
            result = message.get("result")
            return result if isinstance(result, dict) else {}

    def tools(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        cursor = None
        cursors: set[str] = set()
        for _ in range(50):                          # pages; no real server has this many
            page = self.request("tools/list", {"cursor": cursor} if cursor else None)
            found += [t for t in page.get("tools") or [] if isinstance(t, dict) and t.get("name")]
            cursor = page.get("nextCursor")
            if not cursor:
                break
            if not isinstance(cursor, str) or cursor in cursors:
                raise McpError("the server returned an invalid or repeated tools/list cursor")
            cursors.add(cursor)
        else:
            raise McpError("the server's tool list exceeded 50 pages; the list is incomplete")
        return found

    def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return self.request("tools/call", {"name": tool, "arguments": arguments})


# ---- claude.ai connectors ---------------------------------------------------------------------------------------- #
CONNECTOR = "claude.ai "
RELAY_NAME = "claude.ai connectors"
RELAY_SPEC: dict[str, Any] = {"relay": "claude"}


def cache_dir() -> Path:
    root = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "claude-freehand"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root


def connectors_file() -> Path:
    """The connectors Claude Code had at the relay's last start: names, status and tool names (no secrets)."""
    return cache_dir() / "connectors.json"


def qualified(server: str, tool: str) -> str:
    """Claude Code's name for a server's tool: mcp__claude_ai_Gmail__search_threads."""
    return f"mcp__{re.sub(r'[^A-Za-z0-9_-]', '_', server)}__{tool}"


class Relay:
    """Claude Code, started once with nothing but the claude.ai connectors (no plugins' servers, none of the person's
    own, which this client reaches itself; no hooks, no tools, no saved session) and spoken to with control requests.
    """

    def __init__(self, timeout: float = TIMEOUT_S) -> None:
        own = list((_json(claude_json()).get("mcpServers") or {}))
        settings = {"disableAllHooks": True, "deniedMcpServers": [{"serverName": n} for n in own]}
        self.spec = {"command": os.environ.get("CLAUDE_FREEHAND_CLAUDE") or "claude", "cwd": str(cache_dir()),
                     "args": ["-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                              "--tools", "", "--setting-sources", "user", "--settings", json.dumps(settings),
                              "--no-session-persistence"],
                     "env": {"CLAUDE_CODE_SKIP_PLUGIN_MCP_SERVERS": "1"}}
        self.timeout, self.n = timeout, 0
        self.status: list[dict[str, Any]] = []

    def __enter__(self) -> "Relay":
        self.transport = Stdio(self.spec)
        timeout, self.timeout = self.timeout, min(self.timeout, 20.0)    # a claude that does not answer: say so soon
        try:
            self.request({"subtype": "initialize"})
            self.timeout = timeout
            self.refresh()
        except BaseException:
            self.transport.close()
            raise
        return self

    def __exit__(self, *exc: Any) -> None:
        self.transport.close()

    def request(self, request: dict[str, Any]) -> dict[str, Any]:
        self.n += 1
        wanted = f"r{self.n}"
        self.transport.send({"type": "control_request", "request_id": wanted, "request": request})
        while True:
            message = self.transport.receive(self.timeout)
            if message.get("type") == "control_request":     # Claude Code asking this client something: refused
                self.transport.send({"type": "control_response", "response": {
                    "subtype": "error", "request_id": message.get("request_id"), "error": "not supported"}})
                continue
            answer = message.get("response") if message.get("type") == "control_response" else None
            if not isinstance(answer, dict) or answer.get("request_id") != wanted:
                continue                                       # Claude Code's own events
            if answer.get("subtype") == "error":
                raise McpError(str(answer.get("error")))
            return answer.get("response") or {}

    def refresh(self) -> list[dict[str, Any]]:
        """Wait until no connector is still connecting (connectors appear a moment after the start), keep the list."""
        start = time.time()
        while True:
            every = self.request({"subtype": "mcp_status"}).get("mcpServers") or []
            settled = all(s.get("status") != "pending" for s in every)
            waited = time.time() - start
            if (settled and (every or waited > 8)) or waited > min(self.timeout, 30):
                break
            time.sleep(0.25)
        self.status = [{"name": s["name"], "status": s.get("status"), "tools": s.get("tools") or []}
                       for s in every if str(s.get("name", "")).startswith(CONNECTOR)]
        brief = [{"name": s["name"], "status": s["status"], "tools": [t.get("name") for t in s["tools"]]}
                 for s in self.status]
        tmp = cache_dir() / f".connectors-{os.getpid()}.json"
        tmp.write_text(json.dumps({"servers": brief}, indent=1))
        os.replace(tmp, connectors_file())
        return self.status

    def view(self, server: str) -> "RelayView":
        return RelayView(self, server)


class RelayView:
    """One connector of a Relay, with a Client's tools() and call()."""

    def __init__(self, relay: Relay, server: str) -> None:
        self.relay, self.server = relay, server

    def tools(self) -> list[dict[str, Any]]:
        entry = next((s for s in self.relay.status if s["name"] == self.server), None)
        if entry is None:
            entry = next((s for s in self.relay.refresh() if s["name"] == self.server), None)
        if entry is None:
            raise McpError(f"Claude Code has no connector {self.server!r}")
        if entry["status"] != "connected":
            raise McpError(f"the connector is {entry['status']}; sign in to it in Claude Code (/mcp)")
        return [{"name": t["name"], "annotations": t.get("annotations") or {}} for t in entry["tools"]]

    def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return self.relay.request({"subtype": "mcp_call", "tool": qualified(self.server, tool),
                                   "arguments": arguments})


def _socket_path(name: str, spec: dict[str, Any], folder: Path | None = None) -> Path:
    """Stable Unix socket path for a persistent stdio server in *folder* (changes when the folder or the server's
    command, args or env change). Every connector shares the one relay."""
    if spec.get("relay"):
        name, spec, where = "connectors", RELAY_SPEC, None
    else:
        where = str((folder or project_folder()).resolve())
    sig = hashlib.sha256(json.dumps({
        "command": spec.get("command"), "args": spec.get("args") or [], "folder": where,
        "cwd": spec.get("cwd"), "relay": spec.get("relay"),
        "env": {str(k): expand(v) for k, v in sorted((spec.get("env") or {}).items())},
    }, sort_keys=True).encode("utf-8")).hexdigest()[:12]
    root = cache_dir() / "mcp"
    root.mkdir(exist_ok=True, mode=0o700)
    # Unix socket paths are limited (~104 bytes on macOS), so keep the basename short.
    short = re.sub(r"[^A-Za-z0-9_.-]", "_", name)[:20]
    path = root / f"{short}-{sig}.sock"
    if len(os.fsencode(path)) > 96:
        mine = Path(tempfile.gettempdir()) / f"fh-mcp-{os.getuid()}"
        mine.mkdir(mode=0o700, exist_ok=True)
        st = mine.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise McpError(f"{mine} is not a private folder of yours")
        path = mine / f"{sig}.sock"
    return path


def _sock_call(sock_path: Path, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(str(sock_path))
        s.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        s.shutdown(socket.SHUT_WR)
        chunks: list[bytes] = []
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
    raw = b"".join(chunks).decode("utf-8", "replace").strip()
    if not raw:
        raise McpError("the persistent MCP proxy closed without answering")
    data = json.loads(raw)
    if data.get("error"):
        raise McpError(str(data["error"]))
    return data


def _beside(sock_path: Path, suffix: str) -> Path:
    """The daemon's lock (held while it lives) and start error, next to its socket."""
    return sock_path.with_name(sock_path.stem + suffix)


def _held(lock_path: Path) -> bool:
    """Whether a daemon holds *lock_path*: alive, busy or still starting."""
    try:
        with open(lock_path, "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return False
    return False


def _private_write(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


def serve_daemon(name: str, spec: dict[str, Any], idle_s: float = DAEMON_IDLE_S, folder: Path | None = None) -> int:
    """Keep one stdio MCP server alive behind a 0600 Unix domain socket until idle for *idle_s* seconds, or until the
    server stops. Exits at once when another daemon serves the same socket; a server that cannot start leaves its
    error in the .err file beside the socket, and the exit status is 1."""
    folder = (folder or project_folder()).resolve()
    sock_path = _socket_path(name, spec, folder)
    lock_file = open(_beside(sock_path, ".lock"), "a")
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return 0
    error = _beside(sock_path, ".err")
    error.unlink(missing_ok=True)
    try:
        client: Any = Relay() if spec.get("relay") else Client(name, spec, folder=folder)
        client.__enter__()
    except Exception as exc:  # noqa: BLE001
        _private_write(error, str(exc) or exc.__class__.__name__)
        return 1
    sock_path.unlink(missing_ok=True)                    # a dead daemon's: the lock says none is alive
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old_umask = os.umask(0o177)
    try:
        srv.bind(str(sock_path))
        os.chmod(sock_path, 0o600)
        mine = os.stat(sock_path).st_ino
    finally:
        os.umask(old_umask)
    srv.listen(16)
    srv.settimeout(0.5)
    lock, guard, stop = threading.Lock(), threading.Lock(), threading.Event()
    state = {"active": 0, "last": time.time()}

    def retire() -> None:
        """No new call reaches this daemon: the next one starts another."""
        with guard:
            stop.set()
            try:
                if os.stat(sock_path).st_ino == mine:
                    sock_path.unlink()
            except OSError:
                pass

    def handle(conn: socket.socket) -> None:
        with conn:
            conn.settimeout(TIMEOUT_S)
            reply: dict[str, Any]
            try:
                buf = b""
                while not buf.endswith(b"\n"):
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
                req = json.loads(buf.decode("utf-8", "replace") or "{}")
                op = req.get("op")
                if op == "ping":
                    reply = {"ok": True}
                elif op == "stop":
                    retire()
                    reply = {"ok": True}
                else:
                    target = client.view(str(req.get("server"))) if isinstance(client, Relay) else client
                    with lock:
                        if op == "status" and isinstance(client, Relay):
                            reply = {"servers": client.refresh()}
                        elif op == "tools":
                            reply = {"tools": target.tools()}
                        elif op == "call":
                            reply = {"result": target.call(str(req.get("tool") or ""),
                                                           dict(req.get("arguments") or {}))}
                        else:
                            reply = {"error": f"unknown op {op!r}"}
            except Exception as exc:  # noqa: BLE001
                reply = {"error": str(exc) or exc.__class__.__name__}
            finally:
                if not client.transport.alive():     # the server stopped: the next call starts a fresh one
                    retire()
            try:
                conn.sendall((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
            except OSError:
                pass
            finally:
                with guard:
                    state["active"] -= 1
                    state["last"] = time.time()

    try:
        while not stop.is_set():
            with guard:
                if not state["active"] and time.time() - state["last"] >= idle_s:
                    break
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            with guard:
                state["active"] += 1
                state["last"] = time.time()
            threading.Thread(target=handle, args=(conn,), daemon=True).start()
    finally:
        srv.close()
        try:
            if os.stat(sock_path).st_ino == mine:
                sock_path.unlink()
        except OSError:
            pass
        client.__exit__(None, None, None)
        lock_file.close()
    return 0


class PersistentClient:
    """Talks to a persistent stdio MCP daemon (starting it on demand); same interface as Client."""

    def __init__(self, name: str, spec: dict[str, Any], timeout: float = TIMEOUT_S,
                 folder: Path | None = None) -> None:
        self.name, self.spec, self.timeout = name, spec, timeout
        self.folder = (folder or project_folder()).resolve()
        self.sock = _socket_path(name, spec, self.folder)

    def _ping(self) -> bool:
        try:
            _sock_call(self.sock, {"op": "ping"}, timeout=2.0)
            return True
        except (OSError, McpError, ValueError):
            return False

    def _ensure(self) -> None:
        """Reach the daemon, starting one only when none holds the lock: a busy or starting one is waited for."""
        lock, error = _beside(self.sock, ".lock"), _beside(self.sock, ".err")
        name = RELAY_NAME if self.spec.get("relay") else self.name
        deadline = time.time() + min(45.0 if self.spec.get("relay") else 15.0, self.timeout)
        started = None
        while True:
            if self._ping():
                return
            if started is not None and started.poll() is not None:
                if started.returncode:
                    try:
                        said = error.read_text(encoding="utf-8").strip()
                    except OSError:
                        said = ""
                    raise McpError(said or f"the persistent server stopped (exit status {started.returncode})")
                started = None                                    # another daemon had the lock: wait for it
            if started is None and not _held(lock):
                started = subprocess.Popen(
                    [sys.executable, os.path.abspath(__file__), "_daemon", name, "--folder", str(self.folder)],
                    cwd=self.folder, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    start_new_session=True)
            if time.time() > deadline:
                raise McpError("the persistent server did not start in time")
            time.sleep(0.05)

    def __enter__(self) -> "PersistentClient":
        self._ensure()
        return self

    def __exit__(self, *exc: Any) -> None:
        pass

    def tools(self) -> list[dict[str, Any]]:
        return list(_sock_call(self.sock, {"op": "tools", "server": self.name}, self.timeout).get("tools") or [])

    def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return dict(_sock_call(self.sock, {"op": "call", "server": self.name, "tool": tool, "arguments": arguments},
                               self.timeout).get("result") or {})

    def status(self) -> list[dict[str, Any]]:
        return list(_sock_call(self.sock, {"op": "status"}, self.timeout).get("servers") or [])


def open_client(name: str, spec: dict[str, Any], timeout: float = TIMEOUT_S, folder: Path | None = None) -> Any:
    """A server started by a command (and the relay) keeps running between calls; one at a URL is called afresh."""
    if not spec.get("url"):
        return PersistentClient(name, spec, timeout=timeout, folder=folder)
    return Client(name, spec, timeout=timeout, folder=folder)


def result_text(result: dict[str, Any]) -> str:
    """A tool's result as text: its text parts, and for anything else (an image, a resource) where it was saved or
    what it is."""
    import base64
    out: list[str] = []
    for part in result.get("content") or []:
        if not isinstance(part, dict):
            continue
        kind = part.get("type")
        if kind == "text":
            out.append(str(part.get("text", "")))
        elif kind in ("image", "audio") and part.get("data"):
            mime = str(part.get("mimeType") or "application/octet-stream")
            subtype = mime.split("/", 1)[1] if "/" in mime else mime
            raw_ext = subtype.split("+", 1)[0].split(";", 1)[0].strip().lower()
            ext = raw_ext if _SAFE_EXT.fullmatch(raw_ext) else "bin"
            folder = Path(tempfile.mkdtemp(prefix="claude-freehand-mcp-"))
            path = folder / f"{kind}-{len(out) + 1}.{ext}"
            try:
                path.write_bytes(base64.b64decode(part["data"]))
                out.append(f"[{kind} ({mime}) saved to {path}]")
            except (OSError, ValueError) as exc:
                out.append(f"[{kind} ({mime}) could not be saved: {exc}]")
        elif kind == "resource" and isinstance(part.get("resource"), dict):
            res = part["resource"]
            out.append(str(res.get("text")) if res.get("text") is not None else f"[resource {res.get('uri')}]")
        elif kind == "resource_link":
            out.append(f"[resource {part.get('uri')}]")
        else:
            out.append(json.dumps(part, ensure_ascii=False))
    if not out and result.get("structuredContent") is not None:
        out.append(json.dumps(result["structuredContent"], ensure_ascii=False, indent=1))
    return "\n".join(out)


def main(argv: list[str]) -> int:
    """list, tools, call: what the model runs from bash. Servers are added with `claude mcp add`."""
    import argparse
    ap = argparse.ArgumentParser(prog="claude-freehand mcp", description="Claude Code's MCP servers, from the shell.")
    sub = ap.add_subparsers(dest="action")
    ls = sub.add_parser("list", help="the servers")
    ls.add_argument("--refresh", action="store_true", help="ask Claude Code again for its claude.ai connectors")
    t = sub.add_parser("tools", help="a server's tools; with a tool's name, its description and input schema")
    t.add_argument("server")
    t.add_argument("tool", nargs="?")
    t.add_argument("--json", action="store_true")
    c = sub.add_parser("call", help="call a tool with JSON arguments ('-' reads them from standard input)")
    c.add_argument("server")
    c.add_argument("tool")
    c.add_argument("arguments", nargs="?", default="{}")
    for p in (t, c):
        p.add_argument("--timeout", type=float, default=TIMEOUT_S)
    d = sub.add_parser("_daemon", help=argparse.SUPPRESS)
    d.add_argument("server")
    d.add_argument("--folder")
    args = ap.parse_args(argv)
    folder = Path(getattr(args, "folder", None) or project_folder()).resolve()
    known = servers(folder)
    action = args.action or "list"
    if action == "_daemon" and args.server == RELAY_NAME:
        return serve_daemon(RELAY_NAME, RELAY_SPEC)
    asked = getattr(args, "server", None)
    if (action == "list" and (getattr(args, "refresh", False) or not connectors_file().exists())) or (
            asked and find(known, asked) is None and not connectors_file().exists()):
        try:
            with PersistentClient(RELAY_NAME, RELAY_SPEC) as relay:     # what Claude Code has, kept for next time
                relay.status()
        except (McpError, OSError, ValueError) as exc:
            print(f"(the claude.ai connectors could not be listed: {exc})", file=sys.stderr)
        known = servers(folder)
    if action == "list":
        for name, spec in known.items():
            print(f"{name}  {describe(spec)}")
        if not known:
            print("No MCP servers. Add one to Claude Code with `claude mcp add NAME -- COMMAND [ARGS...]`.")
        return 0
    args.server = find(known, args.server) or args.server
    spec = known.get(args.server)
    if spec is None:
        print(f"No MCP server is called {args.server!r}" + (f"; there are: {', '.join(known)}." if known else
              "; none is set up (`claude mcp add`)."), file=sys.stderr)
        return 2
    if action == "_daemon":
        return serve_daemon(args.server, spec, folder=folder)
    if spec.get("url") and str(spec.get("type", "")).lower() == "sse":
        print(f"{args.server} uses the SSE transport, which this client does not speak.", file=sys.stderr)
        return 1
    try:
        if action == "call":
            text = sys.stdin.read() if args.arguments == "-" else args.arguments
            try:
                arguments = json.loads(text or "{}")
            except ValueError as exc:
                print(f"The arguments are not valid JSON ({exc}).", file=sys.stderr)
                return 2
            if not isinstance(arguments, dict):
                print("The arguments must be a JSON object, e.g. '{\"path\": \"README.md\"}'.", file=sys.stderr)
                return 2
        with open_client(args.server, spec, timeout=args.timeout, folder=folder) as client:
            if action == "call":
                result = client.call(args.tool, arguments)
                print(result_text(result))
                return 1 if result.get("isError") else 0
            tools = client.tools()
            if args.json:
                print(json.dumps(tools, ensure_ascii=False, indent=1))
            elif args.tool:
                tool = next((x for x in tools if x["name"] == args.tool), None)
                if tool is None:
                    print(f"{args.server} has no tool {args.tool!r}; it has: {', '.join(x['name'] for x in tools)}.",
                          file=sys.stderr)
                    return 1
                if spec.get("relay"):                  # Claude Code gives a connector's tool names, not schemas
                    print(f"{tool['name']}  {json.dumps(tool.get('annotations') or {})}\nClaude Code does not pass "
                          "on a connector's descriptions or input schemas. Call it with the arguments you expect: a "
                          "wrong or missing one comes back as the server's validation error, which names the fields.")
                else:
                    print(f"{tool['name']}\n{str(tool.get('description') or '').strip()}\n\nInput schema:\n"
                          + json.dumps(tool.get("inputSchema") or {}, ensure_ascii=False, indent=1))
            else:
                for x in tools:
                    first = (str(x.get("description") or "").strip().splitlines() or [""])[0]
                    if spec.get("relay"):
                        first = "read-only" if (x.get("annotations") or {}).get("readOnly") else ""
                    print(f"{x['name']}  {first[:160]}".rstrip())
                if not tools:
                    print(f"{args.server} offers no tools.")
    except McpError as exc:
        print(f"{args.server}: {exc}", file=sys.stderr)
        return 1
    return 0


def note(known: dict[str, dict[str, Any]], command: str) -> str:
    """What the prompt says about the servers: their names, and how bash reaches them."""
    up = {n: spec for n, spec in known.items() if spec.get("status") in (None, "connected")}
    rows = [f"- {n}" for n, spec in up.items() if not spec.get("relay")]
    relayed = [n for n, spec in up.items() if spec.get("relay")]
    if relayed:                                # one note for them all: their tools are named, without schemas
        rows.append("- claude.ai connectors, whose tools are listed by name only (a wrong argument comes back as the "
                    "server's validation error): " + "; ".join(relayed))
    return ("<mcp_servers>\nMCP servers the person has set up, reached from bash: "
            f"`{command} tools '<server>'` lists a server's tools, `{command} tools '<server>' <tool>` shows one with "
            f"its input schema, and `{command} call '<server>' <tool> '<JSON arguments>'` calls it.\n"
            + "\n".join(rows) + "\n</mcp_servers>")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
