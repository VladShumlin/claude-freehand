#!/usr/bin/env python3
"""claude-freehand's meter: after each turn that runs a tool, one line the model sees (PostToolUse additionalContext)
with the turn, the context size and the window, the session's tokens with their cached share, their cost at API prices,
and the elapsed time, read from the transcript. It must never break the loop, so any failure prints nothing; with the
run log on, each line or failure also goes to meter.log. In an interactive session (CLAUDE_FREEHAND_PROGRESS=1) the
line also says when the person has heard nothing for 5 replies or 60 seconds, at most 3 times per message of theirs, as
Freehand's progress reminders."""
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone

# Every model the launcher runs (Opus or stronger) has a 1M-token window; nothing compacts the context before it.
WINDOW = int(os.environ.get("CLAUDE_FREEHAND_WINDOW") or 1_000_000)

# Dollars per million tokens: input, output, cache read. Cache writes are 1.25x input (5 minutes) or 2x (1 hour).
# The longest name that starts the model's id wins; a model not listed gets no cost.
PRICES = {"claude-opus-5-5": (4, 20, 0.20), "claude-fable-5-2": (8, 40, 0.20), "claude-mythos-5-2": (8, 40, 0.20),
          "claude-fable-5-1": (10, 50, 0.25), "claude-mythos-5-1": (10, 50, 0.25), "claude-fable-5": (10, 50, 1),
          "claude-mythos-5": (10, 50, 1)}


def cost(model: str, u: dict):
    """A message's cost in dollars, or None when its model's prices are not known."""
    name = max((n for n in PRICES if (model or "").startswith(n)), key=len, default=None)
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


def main(event: dict) -> None:
    started = time.monotonic()
    call_id = str(event.get("tool_use_id") or "")
    usages, models, first, turn = {}, {}, None, None  # a message is written once per content block: one usage per id
    records = []
    for line in read(event["transcript_path"], call_id):
        try:
            rec = json.loads(line)
        except ValueError:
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
    line = (f"[meter] turn {len(usages)} · context {k(context)} of {window} · "
            f"session in {k(fresh + cached)} ({share}% cached) out {k(out)}"
            + ("" if None in costs else f" · ${sum(costs):.2f}")
            + (f" · {elapsed(since.total_seconds())}" if since else ""))
    if os.environ.get("CLAUDE_FREEHAND_PROGRESS") == "1":
        quiet = silence(records, state_dir(event["transcript_path"]))
        if quiet:
            line += f" · {quiet}"
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": line}}))
    log({"tool_use_id": event.get("tool_use_id"), "ms": round(1000 * (time.monotonic() - started)), "line": line})


if __name__ == "__main__":
    evt: dict = {}
    try:                                                   # a meter must never break the loop: errors go to the log
        evt = json.load(sys.stdin)
        main(evt)
    except Exception as exc:
        log({"tool_use_id": evt.get("tool_use_id") if isinstance(evt, dict) else None,
             "error": f"{type(exc).__name__}: {exc}"})
