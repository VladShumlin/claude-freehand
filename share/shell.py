#!/usr/bin/env python3
"""claude-freehand's one tool, `bash`, served to Claude Code over MCP (standard input and output) in place of its own
tools. The model gives a command and the seconds it may take (1 to 86400, 120 when left out); it runs with bash in the
folder the session started in, through share/hide-env, with empty standard input, and the result is its output with
standard error, then its exit code. `view` attaches image files to the result. With the run log on, each command
also gets a line in commands.log: its seconds, exit code and output size.

  shell.py <folder>
"""
import base64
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

HERE = Path(__file__).resolve().parent
DEFAULT_S, MAX_S = 120, 86400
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


def send(message: dict) -> None:
    with write_lock:
        sys.stdout.write(json.dumps(message) + "\n")
        sys.stdout.flush()


def run(folder: str, command: str, timeout_s: int) -> tuple:
    # CLAUDE_FREEHAND_PROGRESS is this session's: a claude-freehand started from a command sets its own
    env = {**{k: v for k, v in os.environ.items() if k != "CLAUDE_FREEHAND_PROGRESS"}, "CLAUDE_CODE_SHELL": "bash"}
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen([str(HERE / "hide-env"), command], cwd=folder, env=env, stdin=subprocess.DEVNULL,
                                stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            code = str(proc.wait(timeout=timeout_s))
        except subprocess.TimeoutExpired:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(proc.pid, sig)
                    proc.wait(timeout=2)
                    break
                except (ProcessLookupError, subprocess.TimeoutExpired):
                    continue
            code = None
        out.seek(0)
        text = out.read().decode("utf-8", errors="replace")
    end = f"[exit {code}]" if code is not None else f"[stopped after {timeout_s} s]"
    return text + ("" if not text or text.endswith("\n") else "\n") + end, code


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


def call(folder: str, request: dict) -> None:
    args = (request.get("params") or {}).get("arguments") or {}
    try:
        timeout_s = min(max(int(args.get("timeout_s") or DEFAULT_S), 1), MAX_S)
    except (TypeError, ValueError):
        timeout_s = DEFAULT_S
    command, started = str(args.get("command") or ""), time.monotonic()
    try:
        text, code = run(folder, command, timeout_s)
        log({"seconds": round(time.monotonic() - started, 1), "exit": None if code is None else int(code),
             "out_chars": len(text), "timeout_s": timeout_s, "command": command[:500]})
        blocks, notes = images(folder, args.get("view") or [])
        content, failed = [{"type": "text", "text": "\n".join([text, *notes])}, *blocks], False
    except Exception as exc:                               # an answer for every call, or the session waits on it
        content, failed = [{"type": "text", "text": f"claude-freehand: {type(exc).__name__}: {exc}"}], True
    send({"jsonrpc": "2.0", "id": request["id"], "result": {"content": content, "isError": failed}})


def main() -> None:
    folder = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()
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
            threading.Thread(target=call, args=(folder, request)).start()   # finished before exit
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": rid, "result": {}})
        else:
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"no method {method}"}})


if __name__ == "__main__":
    main()
