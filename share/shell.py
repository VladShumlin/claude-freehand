#!/usr/bin/env python3
"""claude-freehand's one tool, `bash`, served to Claude Code over MCP (standard input and output) in place of its own
tools. The model gives a command and the seconds it may take (1 to 86400, 120 when left out); it runs with bash in the
folder the session started in, with empty standard input and without the variables CLAUDE_FREEHAND_HIDE_ENV names
(kept apart for `claude-freehand mcp`), and the result is its output with standard error, then its exit code. `view`
attaches image files to the result. With the run log on, each command also gets a line in commands.log: its seconds,
exit code and output size. A command that returns with something of its own still running (a job, ended with `&`) is
recorded in the run folder's jobs.jsonl, so the meter can say when it ends. Stopped itself, the shell stops the
commands still running.

  shell.py <folder>
"""
import atexit
import base64
import fnmatch
import json
import mimetypes
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import deny  # noqa: E402
import family  # noqa: E402

DEFAULT_S, MAX_S = 120, 86400
summary_denied = "Permission for this action was denied"     # share/summary.py's DENIED
IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024
TOOL = {
    "name": "bash",
    "description": "Run a command with bash and return its output (standard error included) and exit code.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "timeout_s": {"type": "integer", "minimum": 1, "maximum": MAX_S,
                          "description": f"Seconds before the command is stopped; {DEFAULT_S} when left out."},
            "view": {"type": "array", "items": {"type": "string"},
                     "description": "Image files (PNG, JPEG, GIF, WebP) to see with the result."},
        },
        "required": ["command"],
        "additionalProperties": False,
    },
}

write_lock = threading.Lock()
running: set = set()                  # the process groups of commands not yet returned, stopped with the shell
# A claude started from bash signs in with these, so they stay.
SIGN_IN = {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"}


def command_env() -> dict:
    """The environment commands run with: the variables whose names match CLAUDE_FREEHAND_HIDE_ENV (globs separated
    by ":", any case) left out, so a key does not end up in a command's output by accident. Not a security boundary:
    their values are in a private file named by CLAUDE_FREEHAND_HIDDEN, for `claude-freehand mcp` to start servers
    with, and files such as .env stay readable. CLAUDE_FREEHAND_PROGRESS is this session's: a claude-freehand started
    from a command sets its own."""
    patterns = [p.lower() for p in os.environ.get("CLAUDE_FREEHAND_HIDE_ENV", "").split(":") if p]
    hidden = {k: v for k, v in os.environ.items()
              if k not in SIGN_IN and any(fnmatch.fnmatchcase(k.lower(), p) for p in patterns)}
    env = {k: v for k, v in os.environ.items() if k not in hidden and k != "CLAUDE_FREEHAND_PROGRESS"}
    env["CLAUDE_CODE_SHELL"] = "bash"
    if hidden:
        folder = tempfile.mkdtemp(prefix="claude-freehand-hidden.")
        path = os.path.join(folder, "env.json")
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
            json.dump(hidden, f)
        atexit.register(lambda: (os.remove(path), os.rmdir(folder)))
        env["CLAUDE_FREEHAND_HIDDEN"] = path
    return env


def argv(command: str, env: dict) -> list:
    """bash -c command, or your CLAUDE_CODE_SHELL_PREFIX given the command."""
    prefix = env.get("CLAUDE_CODE_SHELL_PREFIX")
    return [prefix, command] if prefix else [env["CLAUDE_CODE_SHELL"], "-c", command]


def send(message: dict) -> None:
    with write_lock:
        sys.stdout.write(json.dumps(message) + "\n")
        sys.stdout.flush()


# An output this long gets a line naming the file that keeps it whole; a shorter one looks as it always did.
LONG_LINES, LONG_CHARS = 100, 8000
counter = iter(range(1, 1 << 62))


def kept_file(env: dict):
    """The file a command's output goes to: in the run folder's outputs/, kept as long as the run folder, so an output
    can be read again without running its command again; a temporary file without a run folder."""
    run_dir = env.get("CLAUDE_FREEHAND_RUN_DIR")
    if run_dir and os.path.isdir(run_dir):
        try:
            folder = os.path.join(run_dir, "outputs")
            os.makedirs(folder, exist_ok=True)
            with write_lock:
                n = next(counter)
            return open(os.path.join(folder, f"{os.getpid()}-{n:04d}.txt"), "w+b")
        except OSError:
            pass
    return tempfile.TemporaryFile()


def record_size(env: dict, chars: int) -> None:
    """outputs/sizes.jsonl in the run folder: each output's size and session, for the meter and the run's summary."""
    run_dir = env.get("CLAUDE_FREEHAND_RUN_DIR")
    if not run_dir or not os.path.isdir(os.path.join(run_dir, "outputs")):
        return
    line = json.dumps({"session": env.get("CLAUDE_FREEHAND_SESSION"), "chars": chars}) + "\n"
    try:
        with write_lock, open(os.path.join(run_dir, "outputs", "sizes.jsonl"), "a", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass


def run(folder: str, command: str, timeout_s: int, env: dict, given: bool = True) -> tuple:
    """Output, then the exit code, or None when the command was stopped at its time limit; and whether something it
    started goes on after it returned (a job). A long output ends with a line naming the file that keeps it whole."""
    with kept_file(env) as out:
        proc = subprocess.Popen(argv(command, env), cwd=folder, env=env, stdin=subprocess.DEVNULL,
                                stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        running.add(proc.pid)
        job = False
        try:
            code = str(proc.wait(timeout=timeout_s))
            run_dir = env.get("CLAUDE_FREEHAND_RUN_DIR")
            job = bool(run_dir) and os.path.isdir(run_dir) and family.left_running(run_dir, proc.pid, command)
        except subprocess.TimeoutExpired:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(proc.pid, sig)
                    proc.wait(timeout=2)
                    break
                except (ProcessLookupError, subprocess.TimeoutExpired):
                    continue
            code = None
        finally:
            running.discard(proc.pid)
        out.seek(0)
        text = out.read().decode("utf-8", errors="replace")
        path = out.name if isinstance(out.name, str) else None
    record_size(env, len(text))
    if path and not text:
        os.remove(path)
    if code is not None:
        end = f"[exit {code}]"
    elif given:
        end = f"[stopped after {timeout_s} s]"
    else:   # the model may not know the limit was one it could have set
        end = f"[stopped after {timeout_s} s, the limit when timeout_s is left out; it can be up to {MAX_S}]"
    if path and (text.count("\n") > LONG_LINES or len(text) > LONG_CHARS):
        end += f" [output kept whole in {path}: {text.count(chr(10)) + (not text.endswith(chr(10)))} lines]"
    return text + ("" if not text or text.endswith("\n") else "\n") + end, code, job


def log(entry: dict) -> None:
    folder = os.environ.get("CLAUDE_FREEHAND_LOG_DIR")
    if not folder:
        return
    line = json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **entry}, ensure_ascii=False) + "\n"
    try:
        with write_lock, open(os.path.join(folder, "commands.log"), "a", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass


def images(folder: str, paths: list) -> tuple:
    blocks, notes = [], []
    for p in paths:
        path = Path(folder, str(p))
        kind = mimetypes.guess_type(path.name)[0]
        try:
            size = path.stat().st_size
        except OSError as exc:
            notes.append(f"[view {p}: {exc.strerror or exc}]")
            continue
        if kind not in IMAGE_TYPES:
            notes.append(f"[view {p}: not a PNG, JPEG, GIF or WebP file]")
        elif size > MAX_IMAGE_BYTES:
            notes.append(f"[view {p}: {size / 1048576:.1f} MB, over the 5 MB an image may have]")
        else:
            blocks.append({"type": "image", "mimeType": kind,
                           "data": base64.b64encode(path.read_bytes()).decode("ascii")})
    return blocks, notes


def call(folder: str, request: dict, env: dict) -> None:
    args = (request.get("params") or {}).get("arguments") or {}
    given = bool(args.get("timeout_s"))
    try:
        timeout_s = min(max(int(args.get("timeout_s") or DEFAULT_S), 1), MAX_S)
    except (TypeError, ValueError):
        timeout_s, given = DEFAULT_S, False
    command, started = str(args.get("command") or ""), time.monotonic()
    try:
        why = deny.refused(folder, command)
    except Exception:                                      # a rule that cannot be read refuses nothing
        why = None
    if why:     # worded as Claude Code words a refusal, so the run's summary counts it with the others
        log({"refused": why, "command": command[:500]})
        send({"jsonrpc": "2.0", "id": request["id"], "result": {"isError": True, "content": [
            {"type": "text", "text": f"{summary_denied}. Reason: {why}. The command did not run."}]}})
        return
    try:
        text, code, job = run(folder, command, timeout_s, env, given)
        log({"seconds": round(time.monotonic() - started, 1), "exit": None if code is None else int(code),
             "out_chars": len(text), "timeout_s": timeout_s, **({"left_running": True} if job else {}),
             "command": command[:500]})
        blocks, notes = images(folder, args.get("view") or [])
        content, failed = [{"type": "text", "text": "\n".join([text, *notes])}, *blocks], False
    except Exception as exc:                               # an answer for every call, or the session waits on it
        content, failed = [{"type": "text", "text": f"claude-freehand: {type(exc).__name__}: {exc}"}], True
    send({"jsonrpc": "2.0", "id": request["id"], "result": {"content": content, "isError": failed}})


def stopped(*_) -> None:
    """Claude Code stops the shell when its session ends or is stopped: the commands still running go with it, and
    the file of hidden values too (atexit)."""
    for pgid in list(running):
        try:
            os.killpg(pgid, signal.SIGTERM)
        except OSError:
            pass
    sys.exit(0)


def main() -> None:
    folder = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()
    signal.signal(signal.SIGTERM, stopped)
    env = command_env()
    for line in sys.stdin:
        try:
            request = json.loads(line)
        except ValueError:
            continue
        method, rid = request.get("method"), request.get("id")
        if rid is None:                                    # a notification
            continue
        if method == "initialize":
            version = (request.get("params") or {}).get("protocolVersion") or "2025-06-18"
            send({"jsonrpc": "2.0", "id": rid, "result": {
                "protocolVersion": version, "capabilities": {"tools": {}},
                "serverInfo": {"name": "claude-freehand", "version": "1"}}})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": rid, "result": {"tools": [TOOL]}})
        elif method == "tools/call" and (request.get("params") or {}).get("name") == TOOL["name"]:
            threading.Thread(target=call, args=(folder, request, env)).start()   # finished before exit
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": rid, "result": {}})
        else:
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"no method {method}"}})


if __name__ == "__main__":
    main()
