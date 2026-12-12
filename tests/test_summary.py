"""A run's totals: per session from Claude Code's transcripts, the commands from commands.log, and how it ended."""
import json
import subprocess
import sys
import time

from support import ROOT, Sandbox


def turn(mid, context, out, when, model=None):
    return json.dumps({"type": "assistant", "timestamp": when, "message": {"id": mid, "model": model, "usage": {
        "input_tokens": 10, "cache_creation_input_tokens": 0, "cache_read_input_tokens": context - 10,
        "output_tokens": out}, "content": []}})


class Summary(Sandbox):
    def test_sessions_commands_and_exit(self):
        log = self.tmp / "log"
        log.mkdir()
        (log / "launch.json").write_text(json.dumps({"session_id": "s1", "cwd": "/w", "time": "t"}))
        (log / "handoffs.log").write_text(json.dumps({"from": "s1", "to": "s2", "message": "go on"}) + "\n")
        (log / "commands.log").write_text("\n".join(json.dumps(c) for c in (
            {"seconds": 60, "exit": 0}, {"seconds": 30, "exit": 2}, {"seconds": 30, "exit": None})) + "\n")
        project = self.home / ".claude" / "projects" / "-w"
        project.mkdir(parents=True)
        (project / "s1.jsonl").write_text("\n".join([turn("a", 1000, 5, "2026-12-05T10:00:00Z"),
                                                     turn("a", 1000, 5, "2026-12-05T10:00:01Z"),
                                                     turn("b", 3000, 7, "2026-12-05T10:06:00Z")]) + "\n")
        out = subprocess.run([sys.executable, str(ROOT / "share" / "summary.py"), str(log), "143"], env=self.env,
                             capture_output=True, text=True, check=True)
        data = json.loads((log / "summary.json").read_text())
        self.assertEqual(json.loads(out.stdout), data)
        first, second = data["sessions"]
        self.assertEqual((first["id"], first["turns"], first["input_tokens"], first["output_tokens"]),
                         ("s1", 2, 4000, 12))
        self.assertEqual((first["context_end"], first["minutes"], first["cached_share"]), (3000, 6.0, 0.995))
        self.assertEqual((second["id"], second["transcript"]), ("s2", None))
        self.assertEqual(data["commands"], {"count": 3, "minutes": 2.0, "failed": 1, "stopped_at_limit": 1,
                                            "left_running": 0})
        self.assertEqual(data["exit"], 143)
        self.assertIsNone(first["cost_usd"])                              # no model, no price

    def test_the_time_the_computer_slept(self):
        log = self.tmp / "log"
        log.mkdir()
        base = time.time() - time.clock_gettime(getattr(time, "CLOCK_UPTIME_RAW", time.CLOCK_MONOTONIC))
        for name, env in (("awake", {"CLAUDE_FREEHAND_AWAKE_BASE": str(base)}),
                          ("slept", {"CLAUDE_FREEHAND_AWAKE_BASE": str(base - 2 * 3600)}),   # 2 h asleep since start
                          ("old", {})):                                                     # a run before the base
            (log / "launch.json").write_text(json.dumps({"session_id": "s1", "cwd": "/w", "time": "t", "env": env}))
            subprocess.run([sys.executable, str(ROOT / "share" / "summary.py"), str(log), "0"], env=self.env,
                           capture_output=True, text=True, check=True)
            data = json.loads((log / "summary.json").read_text())
            if name == "slept":
                self.assertAlmostEqual(data["asleep_min"], 120.0, delta=0.2)
            else:
                self.assertNotIn("asleep_min", data, name)

    def test_how_many_workers_ran_at_once_and_the_load(self):
        log = self.tmp / "log"
        log.mkdir()
        fmt = "%Y-%m-%dT%H:%M:%S%z"
        now = time.time()
        at = lambda minutes_ago: time.strftime(fmt, time.localtime(now - 60 * minutes_ago))
        children = []
        for name, (a, z) in {"w1": (10, 6), "w2": (8, 4)}.items():      # minutes ago: 10 to 6, and 8 to 4
            wlog = self.tmp / name
            wlog.mkdir()
            (wlog / "summary.json").write_text(json.dumps({"started": at(a), "ended": at(z)}))
            wrun = self.tmp / f"{name}-run"
            wrun.mkdir()
            (wrun / "ended").write_text("")
            children.append({"session": name, "log": str(wlog), "run_dir": str(wrun)})
        run = self.tmp / "run"
        run.mkdir()
        (run / "children.jsonl").write_text("".join(json.dumps(c) + "\n" for c in children))
        (log / "launch.json").write_text(json.dumps({"session_id": "s1", "cwd": "/w", "time": at(12),
                                                     "run_dir": str(run)}))
        (log / "meter.log").write_text("".join(json.dumps(m) + "\n" for m in (
            {"line": "x", "load": 2.0, "cores": 10}, {"line": "y", "load": 6.0, "cores": 10}, {"error": "z"})))
        subprocess.run([sys.executable, str(ROOT / "share" / "summary.py"), str(log), "0"], env=self.env,
                       capture_output=True, text=True, check=True)
        data = json.loads((log / "summary.json").read_text())
        self.assertEqual(data["concurrency"]["workers_peak"], 2)
        # the first 2 and the last 4 of 12, and one more when the summary starts a second past the 12th minute
        self.assertIn(data["concurrency"]["minutes_without_workers"], (6, 7))
        self.assertAlmostEqual(data["concurrency"]["workers_mean"], 0.7, delta=0.1)  # 8 worker-minutes in 12
        self.assertEqual(data["load"], {"mean": 4.0, "peak": 6.0, "cores": 10})

    def test_the_estimate_scales_this_runs_numbers_by_the_bench(self):
        sys.path.insert(0, str(ROOT / "share"))
        import summary
        base = json.loads((ROOT / "share" / "baseline.json").read_text())
        v = summary.vs_claude_code(1.0, 10.0, 1000)
        self.assertEqual(v["cost_usd"]["median"], round(base["cost"]["median"], 2))
        self.assertEqual(v["minutes"]["low"], round(10 * base["time"]["low"], 1))
        self.assertEqual(v["bench_tasks"], len(base["tasks"]))
        self.assertEqual(summary.vs_claude_code(None, None, None), {})
        line = summary.estimate_line({"cost_usd": 1.0, "minutes": 10.0, "vs_claude_code": v})
        cheaper = round(100 * (1 - 1 / base["cost"]["median"]))
        self.assertTrue(line.startswith(f"claude-freehand: $1.00, 10 min; ~{cheaper}% cheaper"), line)
        self.assertNotIn("--no-estimate", line)
        log = self.tmp / "log"
        log.mkdir()
        (log / "summary.json").write_text(json.dumps({"cost_usd": 1.0, "minutes": 10.0, "vs_claude_code": v}))
        tell = [sys.executable, str(ROOT / "share" / "summary.py"), "tell", str(log)]
        said = subprocess.run(tell, env=self.env, capture_output=True, text=True).stderr
        self.assertIn("than Claude Code (est.)", said)
        worker = subprocess.run(tell, env={**self.env, "CLAUDE_FREEHAND_PARENT_RUN_DIR": str(self.tmp)},
                                capture_output=True, text=True).stderr
        self.assertEqual(worker, "")                   # a worker's stderr would reach its parent's context

    def test_cost_and_spent(self):
        project = self.home / ".claude" / "projects" / "-w"
        project.mkdir(parents=True)
        for sid, out in (("s1", 50000), ("s2", 100000)):                   # $1 and $2 of output at $20 per million
            (project / f"{sid}.jsonl").write_text(turn("m", 10, out, "2026-12-05T10:00:00Z", "claude-opus-5-5") + "\n")
        log = self.tmp / "log"
        log.mkdir()
        (log / "launch.json").write_text(json.dumps({"session_id": "s1"}))
        summary = ROOT / "share" / "summary.py"
        subprocess.run([sys.executable, str(summary), str(log)], env=self.env, capture_output=True, check=True)
        self.assertEqual(json.loads((log / "summary.json").read_text())["sessions"][0]["cost_usd"], 1.0)
        out = subprocess.run([sys.executable, str(summary), "spent", "s1", "s2", "gone"], env=self.env,
                             capture_output=True, text=True, check=True)
        self.assertEqual(float(out.stdout), 3.0)
