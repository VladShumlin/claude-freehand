#!/usr/bin/env python3
"""claude-freehand's meter: after each turn that runs a tool, one line the model sees (PostToolUse additionalContext)
with the turn, the context size and the window, the session's cost at API prices (its tokens, for a model without
prices), and the elapsed time with the part of it spent in commands (the rest is the model's turns), read from the transcript;
then, when they are there, the time left before the run's deadline, the workers (runs started from this one's commands)
with what they cost, and the jobs commands left running, each named once when it ends (share/family.py). It must never
break the loop, so any failure prints nothing; with the run log on, each line or failure also goes to meter.log. In an
interactive session (CLAUDE_FREEHAND_PROGRESS=1) the line also says when the person has heard nothing for 5 replies or
60 seconds, at most 3 times per message of theirs, as Freehand's progress reminders."""
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import family  # noqa: E402

# Every model the launcher runs (Opus or stronger) has a 1M-token window; nothing compacts the context before it.
WINDOW = int(os.environ.get("CLAUDE_FREEHAND_WINDOW") or 1_000_000)

# Dollars per million tokens: input, output, cache read. Cache writes are 1.25x input (5 minutes) or 2x (1 hour).
# The longest name found in the model's id wins (so Bedrock's and Vertex's ids match too); a model not listed gets no
# cost.
PRICES = {"claude-opus-5-5": (4, 20, 0.20), "claude-fable-5-2": (8, 40, 0.20), "claude-mythos-5-2": (8, 40, 0.20),
          "claude-fable-5-1": (10, 50, 0.25), "claude-mythos-5-1": (10, 50, 0.25), "claude-fable-5": (10, 50, 1),
          "claude-mythos-5": (10, 50, 1)}


def cost(model: str, u: dict):
    """A message's cost in dollars, or None when its model's prices are not known."""
    name = max((n for n in PRICES if n in (model or "")), key=len, default=None)
    if not name:
        return None if any(isinstance(v, int) and v for v in u.values()) else 0.0
    inp, out, read = PRICES[name]
    hour = int((u.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0)
    written = int(u.get("cache_creation_input_tokens") or 0)
    return (int(u.get("input_tokens") or 0) * inp + (written - hour) * 1.25 * inp + hour * 2 * inp
            + int(u.get("cache_read_input_tokens") or 0) * read + int(u.get("output_tokens") or 0) * out) / 1e6


def k(n: int) -> str:
    return f"{n / 1000:.1f}K" if n >= 1000 else str(n)


def elapsed(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}h {m}m" if h else (f"{m}m {s}s" if m else f"{s}s")


def read(path: str, call_id: str, wait_s: float = 2.0) -> list[str]:
    """The transcript, once it holds the message that made this tool call: Claude Code writes that message
    asynchronously, so a hook can run a few milliseconds before it is on disk."""
    deadline = time.monotonic() + wait_s
    while True:
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()
        if not call_id or any(call_id in ln and '"assistant"' in ln for ln in lines) or time.monotonic() > deadline:
            return lines
        time.sleep(0.05)


def machine_load() -> tuple | None:
    """The last minute's load average (processes running or waiting to run) and the cores; None where unknown."""
    try:
        return os.getloadavg()[0], os.cpu_count() or 0
    except (OSError, AttributeError):
        return None


def log(entry: dict) -> None:
    folder = os.environ.get("CLAUDE_FREEHAND_LOG_DIR")
    if folder:
        entry = {"time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), **entry}
        try:
            with open(os.path.join(folder, "meter.log"), "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            pass


def state_dir(transcript: str) -> str:
    """Where the meter keeps its per-turn markers: the run's folder, else a folder of its own per session."""
    folder = os.environ.get("CLAUDE_FREEHAND_RUN_DIR") or os.path.join(
        tempfile.gettempdir(), "claude-freehand-meter", os.path.splitext(os.path.basename(transcript))[0])
    os.makedirs(folder, exist_ok=True)
    return folder


def first_for_turn(transcript: str, turn: str) -> bool:
    """True for the first command of a turn to get here; the others of a parallel batch get False. A marker file
    created exclusively decides, since their hooks run at the same time."""
    try:
        os.close(os.open(os.path.join(state_dir(transcript), f".turn-{turn}"), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        return True
    except FileExistsError:
        return False


SILENT_REPLIES, SILENT_SECONDS, MAX_REMINDERS = 5, 60, 3


def stamp(rec: dict) -> float:
    try:
        return datetime.fromisoformat(rec["timestamp"].replace("Z", "+00:00")).timestamp()
    except (KeyError, ValueError, AttributeError):
        return time.time()


def silence(records: list, state_dir: str):
    """'heard nothing for …' when the person is owed an update, else None. Counted from their last message, the
    model's last words to them, or the last reminder, whichever is latest."""
    asked = None
    for i, rec in enumerate(records):
        content = (rec.get("message") or {}).get("content")
        if rec.get("type") == "user" and not rec.get("isMeta") and (isinstance(content, str) or any(
                isinstance(b, dict) and b.get("type") == "text" for b in content or [])):
            asked = i
    if asked is None:
        return None
    replies, order = {}, []                     # message id -> (said something, when); a message spans records
    for rec in records[asked + 1:]:
        msg = rec.get("message") if rec.get("type") == "assistant" else None
        if not isinstance(msg, dict) or not msg.get("id"):
            continue
        said = any(isinstance(b, dict) and b.get("type") == "text" and str(b.get("text", "")).strip()
                   for b in msg.get("content") or [])
        if msg["id"] not in replies:
            order.append(msg["id"])
            replies[msg["id"]] = (said, stamp(rec))
        elif said:
            replies[msg["id"]] = (True, stamp(rec))
    spoke = max([n + 1 for n, m in enumerate(order) if replies[m][0]], default=0)
    since = replies[order[spoke - 1]][1] if spoke else stamp(records[asked])
    path = os.path.join(state_dir, ".progress")
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    if state.get("asked") != records[asked].get("uuid") or spoke > state.get("at", 0):
        state = {"asked": records[asked].get("uuid"), "sent": 0, "at": 0, "time": 0}
    silent = len(order) - max(spoke, state["at"])
    seconds = time.time() - max(since, state["time"])
    if not silent or state["sent"] >= MAX_REMINDERS or (silent < SILENT_REPLIES and seconds < SILENT_SECONDS):
        return None
    with open(path, "w", encoding="utf-8") as f:
        json.dump({**state, "sent": state["sent"] + 1, "at": len(order), "time": time.time()}, f)
    return f"the person has heard nothing from you for {elapsed(seconds)} ({silent} replies)"


def in_commands(records: list) -> float:
    """Seconds during which at least one of the session's commands was running: from the message that called a tool
    to the record holding its result, with commands that ran at the same time counted once."""
    began, spans = {}, []
    for rec in records:
        for b in (rec.get("message") or {}).get("content") or []:
            if not isinstance(b, dict):
                continue
            if rec.get("type") == "assistant" and b.get("type") == "tool_use" and b.get("id"):
                began.setdefault(b["id"], stamp(rec))
            elif rec.get("type") == "user" and b.get("type") == "tool_result" and b.get("tool_use_id") in began:
                spans.append((began.pop(b["tool_use_id"]), stamp(rec)))
    total, reach = 0.0, None
    for start, end in sorted(spans):
        if reach is None or start > reach:
            total, reach = total + max(0.0, end - start), end
        elif end > reach:
            total, reach = total + end - reach, end
    return total


OUTPUT_SHOWN = 100_000      # characters of command output from which the meter says how much reached the context
BASH = "mcp__freehand__bash"


def output_produced(run_dir: str | None, session: str | None = None) -> int:
    """Characters of output the commands wrote, the session's (or the run's) from outputs/sizes.jsonl."""
    total = 0
    try:
        with open(os.path.join(run_dir or "", "outputs", "sizes.jsonl"), encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if session is None or rec.get("session") in (session, None):
                    total += int(rec.get("chars") or 0)
    except OSError:
        pass
    return total


def output_in_context(records: list) -> int:
    """Characters of command output that reached the context: the text of bash's results in the transcript."""
    calls, total = set(), 0
    for rec in records:
        for b in (rec.get("message") or {}).get("content") or []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use" and b.get("name") == BASH:
                calls.add(b.get("id"))
            elif b.get("type") == "tool_result" and b.get("tool_use_id") in calls:
                parts = b.get("content")
                total += len(parts) if isinstance(parts, str) else sum(
                    len(p.get("text") or "") for p in parts or [] if isinstance(p, dict))
    return total


def chars(n: int) -> str:
    return f"{n / 1e6:.1f}M" if n >= 1_000_000 else k(n)


def link(transcript: str) -> None:
    """transcript.jsonl in the run's log: the conversation as Claude Code writes it, the latest session's."""
    folder = os.environ.get("CLAUDE_FREEHAND_LOG_DIR")
    if not folder or not transcript:
        return
    path = os.path.join(folder, "transcript.jsonl")
    try:
        if os.readlink(path) == transcript:
            return
    except OSError:
        pass
    try:
        os.symlink(transcript, path + f".{os.getpid()}")
        os.replace(path + f".{os.getpid()}", path)
    except OSError:
        pass


def main(event: dict) -> None:
    started = time.monotonic()
    link(str(event.get("transcript_path") or ""))
    call_id = str(event.get("tool_use_id") or "")
    usages, models, first, turn = {}, {}, None, None  # a message is written once per content block: one usage per id
    records = []
    # A fork's transcript starts with a copy of the conversation it was forked from: that is the other's spending.
    forked = float(os.environ.get("CLAUDE_FREEHAND_FORKED_AT") or 0)
    for line in read(event["transcript_path"], call_id):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if forked and rec.get("timestamp") and stamp(rec) < forked:
            continue
        records.append(rec)
        if first is None and rec.get("timestamp"):
            first = rec["timestamp"]
        msg = rec.get("message") if rec.get("type") == "assistant" else None
        if isinstance(msg, dict) and msg.get("usage") and msg.get("id"):
            usages[msg["id"]] = msg["usage"]
            models[msg["id"]] = msg.get("model")
            if call_id and any(isinstance(b, dict) and b.get("id") == call_id for b in msg.get("content") or []):
                turn = msg["id"]
    if not usages:
        log({"tool_use_id": call_id, "error": "no assistant message with usage in the transcript"})
        return
    if turn and not first_for_turn(event["transcript_path"], turn):
        log({"tool_use_id": call_id, "ms": round(1000 * (time.monotonic() - started)),
             "skipped": "another command of the same turn showed the line"})
        return
    last = list(usages.values())[-1]
    fresh = sum(int(u.get("input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0)
                for u in usages.values())
    cached = sum(int(u.get("cache_read_input_tokens") or 0) for u in usages.values())
    out = sum(int(u.get("output_tokens") or 0) for u in usages.values())
    context = sum(int(last.get(f) or 0) for f in ("input_tokens", "cache_creation_input_tokens",
                                                  "cache_read_input_tokens", "output_tokens"))
    since = datetime.now(timezone.utc) - datetime.fromisoformat(first.replace("Z", "+00:00")) if first else None
    share = round(100 * cached / (fresh + cached)) if fresh + cached else 0
    window = f"{WINDOW / 1e6:g}M" if WINDOW >= 1_000_000 else k(WINDOW)
    costs = [cost(models[m], u) for m, u in usages.items()]
    spent = (f"session in {k(fresh + cached)} ({share}% cached) out {k(out)}" if None in costs   # no prices known
             else f"${sum(costs):.2f}")
    line = (f"[meter] turn {len(usages)} · context {k(context)} of {window} · {spent}"
            + (f" · {elapsed(since.total_seconds())}, {elapsed(in_commands(records))} in commands" if since else ""))
    slept = family.asleep()
    if since and slept >= 60:
        line += f", {elapsed(slept)} of it with the computer asleep"
    load = machine_load()
    if load:
        line += f" · load {load[0]:.1f} on {load[1]} cores"
    run_dir = os.environ.get("CLAUDE_FREEHAND_RUN_DIR")
    produced = output_produced(run_dir, os.path.splitext(os.path.basename(event["transcript_path"]))[0])
    if produced >= OUTPUT_SHOWN:
        line += (f" · command output {chars(produced)} characters, {chars(output_in_context(records))} of them in the"
                 " context")
    if run_dir and None not in costs and os.path.isdir(run_dir):         # for the run that started this one, if any
        family.record_spent(run_dir, os.path.splitext(os.path.basename(event["transcript_path"]))[0], sum(costs))
    parts = family.meter_parts(run_dir, time.time(), event.get("cwd"))
    for part in parts:
        line += f" · {part}"
    if os.environ.get("CLAUDE_FREEHAND_PROGRESS") == "1":
        quiet = silence(records, state_dir(event["transcript_path"]))
        if quiet:
            line += f" · {quiet}"
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": line}}))
    log({"tool_use_id": event.get("tool_use_id"), "ms": round(1000 * (time.monotonic() - started)), "line": line,
         **({"load": round(load[0], 2), "cores": load[1]} if load else {})})


if __name__ == "__main__":
    evt: dict = {}
    try:                                                   # a meter must never break the loop: errors go to the log
        evt = json.load(sys.stdin)
        main(evt)
    except Exception as exc:
        log({"tool_use_id": evt.get("tool_use_id") if isinstance(evt, dict) else None,
             "error": f"{type(exc).__name__}: {exc}"})
