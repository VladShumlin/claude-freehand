#!/usr/bin/env python3
"""A run's totals, written to summary.json in its log when the launcher ends, and printed.

  summary.py <run log> [<exit status> | signal]
  summary.py spent <session id>...     the dollars those sessions cost at API prices

Per session (the first and one per handoff): turns, input tokens with the cached share, output tokens, the context at
the end, the cost at API prices (meter.py's), minutes; read from Claude Code's transcripts. From commands.log: how
many commands, the minutes in them, how many failed or were stopped at their time limit, or left a job running. Per
worker (a claude-freehand run started from this one's commands, share/family.py): its folder, log and session, whether
it was still running, and its cost. cost_usd is the whole run's: its sessions' and its workers'.
"""
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import family  # noqa: E402
from meter import cost  # noqa: E402


def lines(path: Path) -> list:
    try:
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    except (OSError, ValueError):
        return []


def stamp(text: str) -> float:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def session(sid: str, since: float = 0.0) -> dict:
    """One session's totals; with since, only what it recorded from then on (a fork's copy of the conversation it was
    forked from is older, and is that conversation's)."""
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    found = sorted((config / "projects").glob(f"*/{sid}.jsonl"))
    out = {"id": sid, "transcript": str(found[0]) if found else None}
    if not found:
        return out
    usage, models, times, refused = {}, {}, [], []
    for rec in lines(found[0]):
        if since and rec.get("timestamp") and stamp(rec["timestamp"]) < since:
            continue
        if rec.get("timestamp"):
            times.append(stamp(rec["timestamp"]))
        refused += refusals(rec)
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
    if refused:
        out["refused"] = refused
    return out


DENIED = "Permission for this action was denied"


def refusals(rec: dict) -> list:
    """The reasons of the tool calls the permission check refused in one transcript record."""
    msg = rec.get("message") if rec.get("type") == "user" else None
    out = []
    for block in (msg.get("content") if isinstance(msg, dict) and isinstance(msg.get("content"), list) else []):
        if not isinstance(block, dict) or block.get("type") != "tool_result":
            continue
        parts = block.get("content")
        text = parts if isinstance(parts, str) else " ".join(
            b.get("text", "") for b in parts or [] if isinstance(b, dict))
        if text.startswith(DENIED):
            found = re.search(r"Reason: (.*?)(?:\.(?:\s|$)|\n|$)", text)
            out.append(found.group(1).strip() if found else "denied")
    return out


def brief(log) -> dict:
    """What a worker was asked (its -p text) and whether it was forked from a conversation, from its launch.json."""
    try:
        args = json.loads((Path(log) / "launch.json").read_text(encoding="utf-8")).get("args") or []
    except (OSError, ValueError, TypeError):
        return {}
    task = next((args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-p", "--print")), None)
    return {"brief": task, "forked": "--fork-session" in args}


def concurrency(started: str | None, workers: list) -> dict:
    """How many workers ran at once, sampled each minute from the run's start to now: peak, mean, and the minutes with
    none running. From each worker's own summary (its start and end); a worker without one counts until now."""
    if not workers or not started:
        return {}
    try:
        begin = datetime.strptime(started, "%Y-%m-%dT%H:%M:%S%z").timestamp()
    except ValueError:
        return {}
    now, spans = time.time(), []
    for w in workers:
        try:
            own = json.loads((Path(w.get("log") or "") / "summary.json").read_text(encoding="utf-8"))
            a = datetime.strptime(own["started"], "%Y-%m-%dT%H:%M:%S%z").timestamp()
            z = datetime.strptime(own["ended"], "%Y-%m-%dT%H:%M:%S%z").timestamp()
        except (OSError, ValueError, KeyError, TypeError):
            continue
        spans.append((a, z))
    if not spans:
        return {}
    counts = [sum(1 for a, z in spans if a <= t < z) for t in range(int(begin), int(now), 60)] or [0]
    return {"workers_peak": max(counts), "workers_mean": round(sum(counts) / len(counts), 1),
            "minutes_without_workers": sum(1 for c in counts if c == 0)}


def vs_claude_code(cost, minutes, tokens) -> dict:
    """What Claude Code would likely have taken for this run, from share/baseline.json: the bench's ratios of Claude
    Code to claude-freehand on the same tasks, applied to this run's own numbers. An estimate: no model is asked."""
    try:
        base = json.loads((Path(__file__).resolve().parent / "baseline.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {"estimate": True, "bench_tasks": len(base.get("tasks") or [])}
    for name, value, digits in (("cost_usd", cost, 2), ("minutes", minutes, 2), ("input_tokens", tokens, 0)):
        r = base.get({"cost_usd": "cost", "minutes": "time"}.get(name, name)) or {}
        if value and r:
            out[name] = {k: round(value * r[k], digits) for k in ("median", "low", "high")}
    return out if len(out) > 2 else {}


def summary(log: Path, ended: str) -> dict:
    launch = {}
    try:
        launch = json.loads((log / "launch.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    ids = [launch.get("session_id") or log.name] + [h.get("to") for h in lines(log / "handoffs.log") if h.get("to")]
    commands = [c for c in lines(log / "commands.log") if not c.get("refused")]    # refused: never ran
    forked = float(launch.get("env", {}).get("CLAUDE_FREEHAND_FORKED_AT") or 0)
    sessions = [session(s, forked if i == 0 else 0.0) for i, s in enumerate(ids)]
    run_dir = launch.get("run_dir")
    keys = ("session", "cwd", "log", "run_dir", "running", "cost_usd")
    workers = [{**{k: w.get(k) for k in keys}, **brief(w.get("log"))}
               for w in (family.workers(run_dir) if run_dir else [])]
    own = [s.get("cost_usd") for s in sessions if s.get("transcript")]
    out = {"run": log.name, "cwd": launch.get("cwd"), "started": launch.get("time"),
            "ended": datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z"),
            "exit": "stopped by a signal" if ended == "signal" else int(ended) if ended.isdigit() else ended,
            "sessions": sessions,
            "commands": {"count": len(commands),
                         "minutes": round(sum(float(c.get("seconds") or 0) for c in commands) / 60, 1),
                         "failed": sum(1 for c in commands if c.get("exit") not in (0, None)),
                         "stopped_at_limit": sum(1 for c in commands if c.get("exit") is None),
                         "left_running": sum(1 for c in commands if c.get("left_running"))}}
    if launch.get("parent"):
        out["parent"] = launch["parent"]
    if (launch.get("env") or {}).get("CLAUDE_FREEHAND_DEADLINE"):
        end = float(launch["env"]["CLAUDE_FREEHAND_DEADLINE"])
        out["deadline"] = datetime.fromtimestamp(end).astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
        out["deadline_left_min"] = round((end - time.time()) / 60, 1)     # at the end; below 0 once it passed
    slept = family.asleep(launch.get("env") or {})
    if slept >= 60:
        out["asleep_min"] = round(slept / 60, 1)    # of the time from start to end, the computer was asleep this long
    together = concurrency(launch.get("time"), workers)
    if together:
        out["concurrency"] = together
    loads = [m["load"] for m in lines(log / "meter.log") if isinstance(m.get("load"), (int, float))]
    if loads:
        cores = next((m.get("cores") for m in lines(log / "meter.log") if m.get("cores")), None)
        out["load"] = {"mean": round(sum(loads) / len(loads), 1), "peak": round(max(loads), 1), "cores": cores}
    if workers:
        out["workers"] = workers
    refused = [r for s in sessions for r in s.pop("refused", [])]
    if refused:
        out["refused"] = refused
    problems = lines(log / "problems.jsonl")
    if problems:
        out["problems"] = problems
    resumed = lines(log / "time-left.jsonl")
    if resumed:
        out["resumed_with_time_left_min"] = round(resumed[0].get("left_s", 0) / 60, 1)
    checks = lines(log / "done.jsonl")
    if checks:
        out["done"] = {"command": checks[-1].get("command"), "passed": checks[-1].get("exit") == 0,
                       "exits": [c.get("exit") for c in checks],
                       "minutes": [round(c["seconds"] / 60, 1) for c in checks if isinstance(c.get("seconds"), int)]}
    if None not in own:
        out["cost_usd"] = round(sum(own) + sum(w.get("cost_usd") or 0 for w in workers), 2)
        if workers:                    # cost_usd already holds them: this says how much, so no one adds them twice
            out["cost_usd_workers"] = round(sum(w.get("cost_usd") or 0 for w in workers), 2)
    try:
        minutes = (datetime.strptime(out["ended"], "%Y-%m-%dT%H:%M:%S%z").timestamp()
                   - datetime.strptime(launch["time"], "%Y-%m-%dT%H:%M:%S%z").timestamp() - slept) / 60
    except (KeyError, TypeError, ValueError):
        minutes = None
    if minutes is not None:
        out["minutes"] = round(minutes, 2)
    if os.environ.get("CLAUDE_FREEHAND_ESTIMATE") != "0":
        tokens = sum(s.get("input_tokens") or 0 for s in sessions) or None
        estimate = vs_claude_code(out.get("cost_usd"), minutes, tokens)
        if estimate:
            out["vs_claude_code"] = estimate
    return out


def took(minutes: float) -> str:
    return f"{minutes * 60:.0f} s" if minutes < 1 else f"{minutes:.0f} min"


def estimate_line(data: dict) -> str:
    """One line for the person: this run's cost and time, and Claude Code's, estimated from the bench."""
    v = data.get("vs_claude_code") or {}
    cost, minutes = v.get("cost_usd"), v.get("minutes")
    if not cost or data.get("cost_usd") is None:
        return ""
    words = f"claude-freehand: this run ${data['cost_usd']:.2f}"
    if minutes and data.get("minutes") is not None:
        words += f", {took(data['minutes'])}"
    words += f". Claude Code, estimated from the bench's {v['bench_tasks']} tasks: about ${cost['median']:.2f}"
    words += f" (${cost['low']:.2f} to ${cost['high']:.2f})"
    if minutes:
        words += f", {took(minutes['median'])} ({took(minutes['low'])} to {took(minutes['high'])})"
    return words + ". --no-estimate turns this off."


def main() -> None:
    if sys.argv[1:2] == ["tell"]:                      # for the person, on stderr when the run ends
        try:
            data = json.loads((Path(sys.argv[2]) / "summary.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        words = []
        if data.get("refused"):
            words.append(f"{len(data['refused'])} command(s) refused by the permission check "
                         f"({', '.join(sorted(set(data['refused'])))})")
        if data.get("problems"):
            words.append(f"{len(data['problems'])} problem(s) reported")
        if data.get("done") and not data["done"]["passed"]:
            words.append(f"`{data['done']['command']}` still failed")
        if words:
            print(f"claude-freehand: {'; '.join(words)}; see {sys.argv[2]}/summary.json", file=sys.stderr)
        line = estimate_line(data)
        if line and not os.environ.get("CLAUDE_FREEHAND_PARENT_RUN_DIR"):     # a worker's would reach its parent's context
            print(line, file=sys.stderr)
        return
    if sys.argv[1:2] == ["spent"]:
        print(round(sum(session(s).get("cost_usd") or 0 for s in sys.argv[2:]), 4))
        return
    log = Path(sys.argv[1])
    data = summary(log, sys.argv[2] if len(sys.argv) > 2 else "")
    (log / "summary.json").write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(data, indent=1))


if __name__ == "__main__":
    main()
