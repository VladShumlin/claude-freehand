#!/usr/bin/env python3
"""A run's totals, written to summary.json in its log when the launcher ends, and printed.

  summary.py <run log> [<exit status> | signal]
  summary.py spent <session id>...     the dollars those sessions cost at API prices

Per session (the first and one per handoff): turns, input tokens with the cached share, output tokens, the context at
the end, the cost at API prices (meter.py's), minutes; read from Claude Code's transcripts. From commands.log: how
many commands, the minutes in them, how many failed or were stopped at their time limit.
"""
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from meter import cost  # noqa: E402


def lines(path: Path) -> list:
    try:
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    except (OSError, ValueError):
        return []


def stamp(text: str) -> float:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def session(sid: str) -> dict:
    found = sorted((Path.home() / ".claude" / "projects").glob(f"*/{sid}.jsonl"))
    out = {"id": sid, "transcript": str(found[0]) if found else None}
    if not found:
        return out
    usage, models, times = {}, {}, []
    for rec in lines(found[0]):
        if rec.get("timestamp"):
            times.append(stamp(rec["timestamp"]))
        msg = rec.get("message") if rec.get("type") == "assistant" else None
        if isinstance(msg, dict) and msg.get("usage") and msg.get("id"):
            usage[msg["id"]] = msg["usage"]
            models[msg["id"]] = msg.get("model")
    every = list(usage.values())
    costs = [cost(models[m], u) for m, u in usage.items()]
    size = [sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
            for u in every]
    cached = sum(int(u.get("cache_read_input_tokens") or 0) for u in every)
    out.update(turns=len(every), input_tokens=sum(size), cached_share=round(cached / sum(size), 3) if sum(size) else 0,
               output_tokens=sum(int(u.get("output_tokens") or 0) for u in every),
               context_end=size[-1] if size else 0,
               cost_usd=None if None in costs else round(sum(costs), 2),
               minutes=round((max(times) - min(times)) / 60, 1) if times else 0)
    return out


def summary(log: Path, ended: str) -> dict:
    launch = {}
    try:
        launch = json.loads((log / "launch.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    ids = [launch.get("session_id") or log.name] + [h.get("to") for h in lines(log / "handoffs.log") if h.get("to")]
    commands = lines(log / "commands.log")
    return {"run": log.name, "cwd": launch.get("cwd"), "started": launch.get("time"),
            "ended": datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z"),
            "exit": "stopped by a signal" if ended == "signal" else int(ended) if ended.isdigit() else ended,
            "sessions": [session(s) for s in ids],
            "commands": {"count": len(commands),
                         "minutes": round(sum(float(c.get("seconds") or 0) for c in commands) / 60, 1),
                         "failed": sum(1 for c in commands if c.get("exit") not in (0, None)),
                         "stopped_at_limit": sum(1 for c in commands if c.get("exit") is None)}}


def main() -> None:
    if sys.argv[1:2] == ["spent"]:
        print(round(sum(session(s).get("cost_usd") or 0 for s in sys.argv[2:]), 4))
        return
    log = Path(sys.argv[1])
    data = summary(log, sys.argv[2] if len(sys.argv) > 2 else "")
    (log / "summary.json").write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(data, indent=1))


if __name__ == "__main__":
    main()
