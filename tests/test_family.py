"""A run's time and the work it started: the deadline, the workers (runs started from its commands), the jobs its
commands left running, and stopping all of it with the run."""
import hashlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
import unittest.mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

from support import ROOT, Sandbox

sys.path.insert(0, str(ROOT / "share"))
import family  # noqa: E402
import shell  # noqa: E402

METER = ROOT / "share" / "meter.py"

# A claude that, given the task "parent", starts a worker the way a command of the run would (a claude-freehand -p in
# a session of its own), then works on; the worker's claude, given "worker", works on too.
FAMILY = r'''#!/usr/bin/env python3
import json, os, subprocess, sys, time
argv = sys.argv[1:]
task = argv[argv.index("-p") + 1] if "-p" in argv else ""
if task == "parent":
    with open(os.environ["STUB_LOG"], "w") as f:
        json.dump({"argv": argv, "env": {}}, f)
    subprocess.Popen([os.environ["STUB_LAUNCHER"], "-p", "worker"], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(30)
'''


def runs(home):
    return home / ".local" / "state" / "claude-freehand" / "runs"


class Deadline(Sandbox):
    def launch(self, *args, env=None, ok=True):
        self.link("claude-freehand")
        proc = subprocess.run([str(self.bin / "claude-freehand"), *args], env={**self.env, **(env or {})},
                              cwd=self.tmp, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if ok:
            self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc

    def test_forms(self):
        now = datetime(2026, 12, 8, 10, 0).timestamp()
        self.assertEqual(family.parse_deadline("+30", now), now + 1800)
        self.assertEqual(family.parse_deadline("11:15", now), now + 4500)
        self.assertEqual(family.parse_deadline("2026-12-08T10:30", now), now + 1800)
        self.assertEqual(family.parse_deadline("2026-12-08T08:30:00Z", now),
                         datetime(2026, 12, 8, 8, 30, tzinfo=timezone.utc).timestamp())
        for gone in ("09:59", "2000-01-01T00:00", "+0"):
            with self.assertRaises(ValueError):
                family.parse_deadline(gone, now)
        self.assertEqual(family.time_left(now + 725, now), "12m left")
        self.assertEqual(family.time_left(now + 45, now), "45s left")
        self.assertEqual(family.time_left(now + 3900, now), "1h 5m left")
        self.assertEqual(family.time_left(now - 130, now), "2m 10s past the deadline")
        self.assertEqual(family.time_left(now + 110, now), "1m 50s left")                # not "1m": half of it
        self.assertEqual(family.time_left(now + 120, now), "2m left")
        self.assertEqual(family.local(now + 1800, now), datetime.fromtimestamp(now + 1800).astimezone().strftime(
            "10:30 (UTC%z)"))
        self.assertEqual(family.local(now + 110, now)[:8], "10:01:50")

    def test_flags_become_the_runs_deadline_and_the_prompt_says_it_last(self):
        before = time.time()
        self.launch("--max-minutes", "30", "-p", "task")
        call = self.call()
        argv, env = call["argv"], call["env"]
        self.assertNotIn("--max-minutes", argv)
        self.assertNotIn("30", argv)
        self.assertAlmostEqual(float(env["CLAUDE_FREEHAND_DEADLINE"]), before + 1800, delta=5)
        prompt = argv[argv.index("--system-prompt") + 1]
        self.assertRegex(prompt, r"This run has a deadline: \d\d:\d\d(:\d\d)? \(UTC[+-]\d{4}\)\. The meter shows "
                                 r"the time left\. Nothing stops the run when it passes\. When a headless run")
        self.launch("--deadline=" + (datetime.now() + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"), "-p", "task")
        self.assertAlmostEqual(float(self.call()["env"]["CLAUDE_FREEHAND_DEADLINE"]), before + 7200, delta=70)

    def test_the_summary_says_how_much_of_it_was_left_at_the_end(self):
        self.launch("--max-minutes", "30", "-p", "task")
        (log,) = runs(self.home).iterdir()
        left = json.loads((log / "summary.json").read_text())["deadline_left_min"]
        self.assertAlmostEqual(left, 30, delta=0.5)

    def test_none_unless_given(self):
        self.launch("-p", "task")
        argv = self.call()["argv"]
        self.assertNotIn("CLAUDE_FREEHAND_DEADLINE", self.call()["env"])
        self.assertNotIn("deadline: ", argv[argv.index("--system-prompt") + 1])

    def test_a_time_that_has_passed_is_refused(self):
        proc = self.launch("--deadline", "2000-01-01T00:00", "-p", "task", ok=False)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("has passed", proc.stderr)
        self.assertFalse(self.log.exists(), "claude must not start")

    def test_a_worker_keeps_the_earlier_deadline(self):
        soon = str(int(time.time()) + 600)
        self.launch("--max-minutes", "60", "-p", "task", env={"CLAUDE_FREEHAND_DEADLINE": soon})
        self.assertEqual(self.call()["env"]["CLAUDE_FREEHAND_DEADLINE"], soon)
        self.launch("--max-minutes", "5", "-p", "task", env={"CLAUDE_FREEHAND_DEADLINE": soon})
        self.assertLess(float(self.call()["env"]["CLAUDE_FREEHAND_DEADLINE"]), float(soon))

    def test_a_worker_may_run_a_weaker_model_never_a_stronger_one(self):
        parent = self.tmp / "parent-run"
        parent.mkdir()
        opus = {"CLAUDE_FREEHAND_RUN_DIR": str(parent), "CLAUDE_FREEHAND_MODEL": "opus"}
        refused = self.launch("--resume", "s1", "--fork-session", "--model", "fable", "-p", "task", env=opus, ok=False)
        self.assertEqual(refused.returncode, 2)
        self.assertIn("this run's model is opus; a run started from its commands runs that model or a weaker one, "
                      "not fable", refused.stderr)
        self.assertEqual(self.launch("--model=claude-mythos-5-2", "-p", "t", env=opus, ok=False).returncode, 2)
        self.launch("--model", "claude-opus-5-5", "-p", "task", env=opus)                 # the same, by its id
        fable = {**opus, "CLAUDE_FREEHAND_MODEL": "fable[1m]"}
        self.launch("--resume", "s1", "--fork-session", "--model", "opus", "-p", "task", env=fable)   # down
        argv = self.call()["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], "opus")
        self.launch("--model", "fable", "-p", "task")                     # not a worker: any model Opus or stronger
        self.assertEqual(self.launch("--model", "next-model", "-p", "t", env=opus, ok=False).returncode, 2)  # unknown
        self.launch("--model", "next-model", "-p", "t", env={**opus, "CLAUDE_FREEHAND_MODEL": "next-model"})  # its own

    def test_a_worker_runs_its_runs_model_unless_given_one(self):
        self.user_settings({"model": "fable[1m]"})
        parent = self.tmp / "parent-run"
        parent.mkdir()
        inside = {"CLAUDE_FREEHAND_RUN_DIR": str(parent), "CLAUDE_FREEHAND_MODEL": "opus"}
        self.launch("-p", "task", env=inside)
        argv = self.call()["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], "opus")             # not the settings' model
        self.launch("--model", "opus", "-p", "task", env={**inside, "CLAUDE_FREEHAND_MODEL": "fable"})
        self.assertEqual(self.call()["env"]["CLAUDE_FREEHAND_MODEL"], "opus")
        self.launch("-p", "task")                                            # not a worker: the settings' model
        argv = self.call()["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], "fable[1m]")
        self.assertEqual(self.call()["env"]["CLAUDE_FREEHAND_MODEL"], "fable[1m]")


class Prompt(Sandbox):
    def test_runtime_first_with_the_cores(self):
        skill = self.tmp / ".claude" / "skills" / "release"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: release\ndescription: Cut a release.\n---\n")
        self.link("claude-freehand")
        subprocess.run([str(self.bin / "claude-freehand"), "-p", "task"], env=self.env, cwd=self.tmp, check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)
        argv = self.call()["argv"]
        prompt = argv[argv.index("--system-prompt") + 1]
        cores = subprocess.run(["getconf", "_NPROCESSORS_ONLN"], capture_output=True, text=True).stdout.strip()
        self.assertIn(f", {cores} cores.", prompt)
        nested = prompt.index('-p "<brief>"` starts a session like this one')
        self.assertLess(nested, prompt.index("<skills>"))
        self.assertLess(prompt.index("write the message you want to start from"), prompt.index("<skills>"))
        self.assertIn("the meter counts it as a worker, with what it costs; and it is stopped when this run is "
                      "stopped.", prompt)

    def test_the_log_of_the_run_that_started_it_is_not_its_own(self):
        self.link("claude-freehand")
        env = {**self.env, "CLAUDE_FREEHAND_LOG": "0", "CLAUDE_FREEHAND_LOG_DIR": str(self.tmp / "parents-log")}
        subprocess.run([str(self.bin / "claude-freehand"), "-p", "task"], env=env, cwd=self.tmp, check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)
        self.assertNotIn("CLAUDE_FREEHAND_LOG_DIR", self.call()["env"])


class Workers(Sandbox):
    def wait_for(self, check, seconds=15):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            found = check()
            if found:
                return found
            time.sleep(0.2)
        self.fail("timed out")

    def test_a_worker_registers_and_stops_with_the_run(self):
        self.write_exe("claude", FAMILY)
        self.link("claude-freehand")
        env = {**self.env, "STUB_LAUNCHER": str(self.bin / "claude-freehand")}
        parent = subprocess.Popen([str(self.bin / "claude-freehand"), "-p", "parent"], env=env, cwd=self.tmp,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            registry = self.wait_for(lambda: next(self.tmp.glob("claude-freehand.*/children.jsonl"), None))
            [worker] = family.jsonl(registry)
            self.wait_for(lambda: family.workers(str(registry.parent))[0]["running"])
            mine = json.loads((Path(worker["log"]) / "launch.json").read_text())
            self.assertEqual(mine["parent"]["run_dir"], str(registry.parent))
            self.assertTrue(mine["parent"]["session"])
            started = time.monotonic()
            parent.send_signal(signal.SIGTERM)
            parent.wait(timeout=15)
            self.assertLess(time.monotonic() - started, 8)              # at once, not when claude ends
            self.wait_for(lambda: (Path(worker["run_dir"]) / "ended").exists())
            self.assertFalse(family.workers(str(registry.parent))[0]["running"])
            own = json.loads(next(p for p in runs(self.home).glob("*/summary.json")
                                  if p.parent.name != Path(worker["log"]).name).read_text())
            self.assertEqual(own["exit"], "stopped by a signal")
            self.assertEqual([w["session"] for w in own["workers"]], [worker["session"]])
            theirs = json.loads((Path(worker["log"]) / "summary.json").read_text())
            self.assertEqual(theirs["exit"], "stopped by a signal")
            self.assertEqual(theirs["parent"]["run_dir"], str(registry.parent))
        finally:
            parent.kill()
            subprocess.run(["pkill", "-f", f"{self.bin}/claude"], capture_output=True)

    def test_a_run_that_ends_by_itself_leaves_its_workers(self):
        stub = (f'#!/bin/sh\ncase "$*" in *" task"*) {self.bin}/claude-freehand -p sub < /dev/null > /dev/null 2>&1 &\n'
                'sleep 1 ;; *) sleep 4 ;; esac\n')
        self.write_exe("claude", stub)
        self.link("claude-freehand")
        proc = subprocess.run([str(self.bin / "claude-freehand"), "-p", "task"], env=self.env, cwd=self.tmp,
                              capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        registry = next(self.tmp.glob("claude-freehand.*/children.jsonl"))
        self.assertEqual([w["running"] for w in family.workers(str(registry.parent))], [True])
        self.wait_for(lambda: not family.workers(str(registry.parent))[0]["running"])


class Meter(Sandbox):
    def transcript(self, cost_out=50000):
        start = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
        t = self.tmp / "sess-1.jsonl"
        t.write_text("\n".join([
            json.dumps({"type": "user", "timestamp": start, "message": {"content": "task"}}),
            json.dumps({"type": "assistant", "timestamp": start, "message": {
                "id": "m1", "model": "claude-opus-5-5", "content": [{"type": "tool_use", "id": "c1"}],
                "usage": {"input_tokens": 0, "output_tokens": cost_out}}})]) + "\n")       # $1 of output
        return t

    def line(self, run_dir, **env):
        event = json.dumps({"transcript_path": str(self.transcript()), "tool_use_id": "c1"})
        for marker in Path(run_dir).glob(".turn-*"):
            marker.unlink()
        out = subprocess.run(["python3", str(METER)], input=event, capture_output=True, text=True, cwd=self.tmp,
                             env={**self.env, "CLAUDE_FREEHAND_RUN_DIR": str(run_dir), **env})
        return json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"]

    def test_time_left(self):
        run = self.tmp / "run"
        run.mkdir()
        self.assertTrue(self.line(run, CLAUDE_FREEHAND_DEADLINE=str(time.time() + 725)).endswith(" · 12m left"))
        self.assertIn(" · 2m 10s past the deadline", self.line(run, CLAUDE_FREEHAND_DEADLINE=str(time.time() - 130.5)))
        self.assertNotIn("left", self.line(run))

    def test_records_what_the_session_cost(self):
        run = self.tmp / "run"
        run.mkdir()
        self.line(run)
        self.assertEqual(json.loads((run / "spent" / "sess-1.json").read_text()), {"usd": 1.0})

    def test_workers_running_and_ended_with_their_cost(self):
        run, theirs, log = self.tmp / "run", self.tmp / "worker-run", self.tmp / "worker-log"
        for d in (run, theirs / "spent", log):
            d.mkdir(parents=True)
        (theirs / "spent" / "a.json").write_text(json.dumps({"usd": 0.5}))
        busy = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            pgid, start = self.wait_seen(busy.pid)
            family.append(run / "children.jsonl", {"run_dir": str(theirs), "session": "w1", "log": str(log),
                                                   "pid": busy.pid, "pgid": pgid, "start": start})
            self.assertIn(" · workers 1 running, $0.50", self.line(run))
            (log / "summary.json").write_text(json.dumps({"cost_usd": 0.75}))
            (theirs / "ended").touch()
            self.assertIn(" · workers 0 running, 1 ended, $0.75", self.line(run))
        finally:
            busy.kill()
            busy.wait()

    def wait_seen(self, pid):
        for _ in range(50):
            seen = family.processes().get(pid)
            if seen:
                return seen
            time.sleep(0.1)
        self.fail("process not listed")

    def test_jobs_running_and_named_once_when_they_end(self):
        run = self.tmp / "run"
        run.mkdir()
        job = subprocess.Popen(["bash", "-c", "sleep 2 & wait"], start_new_session=True)
        pgid, start = self.wait_seen(job.pid)
        family.append(run / "jobs.jsonl", {"pgid": pgid, "command": "bash   fulltest.sh > full.log",
                                           "members": [[job.pid, start]]})
        self.assertIn(" · 1 job running", self.line(run))
        job.wait()
        line = self.line(run)
        self.assertIn(" · job ended: `bash fulltest.sh > full.log`", line)
        self.assertNotIn("job running", line)
        self.assertNotIn("job ended", self.line(run))                  # said once

    def test_a_reused_process_id_is_not_a_job(self):
        run = self.tmp / "run"
        run.mkdir()
        busy = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            pgid, _ = self.wait_seen(busy.pid)
            family.append(run / "jobs.jsonl", {"pgid": pgid, "command": "old",
                                               "members": [[busy.pid, "Mon Jan  1 00:00:00 2001"]]})
            self.assertNotIn("job running", self.line(run))
            self.assertEqual(family.stop(str(run)), [])                  # and never stopped
            self.assertIsNone(busy.poll())
        finally:
            busy.kill()
            busy.wait()

    # A worker or job ending is named once, with the worker's brief, by the meter or by --wait, whichever is first.
    def worker(self, run, brief, pid, pgid, start):
        key = hashlib.sha1(brief.encode()).hexdigest()[:8]               # briefs may start alike
        theirs, log = self.tmp / f"run-{key}", self.tmp / f"log-{key}"
        for d in (theirs, log):
            d.mkdir(parents=True, exist_ok=True)
        (log / "launch.json").write_text(json.dumps({"args": ["--resume", "s", "--fork-session", "-p", brief]}))
        family.append(run / "children.jsonl", {"run_dir": str(theirs), "session": key, "log": str(log),
                                               "pid": pid, "pgid": pgid, "start": start})
        return theirs, log

    def test_the_meter_names_a_worker_once_when_it_ends(self):
        run = self.tmp / "run"
        run.mkdir()
        busy = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            pgid, start = self.wait_seen(busy.pid)
            theirs, log = self.worker(run, "Convert every reader of placed_at in shop/ to the new form", busy.pid,
                                      pgid, start)
            self.assertNotIn("worker ended", self.line(run))
            (log / "summary.json").write_text(json.dumps({"cost_usd": 0.75}))
            (theirs / "ended").touch()
            self.assertIn(" · worker ended: “Convert every reader of placed_at in shop/ to the new form”, $0.75",
                          self.line(run))
            self.assertNotIn("worker ended", self.line(run))
        finally:
            busy.kill()
            busy.wait()

    def test_workers_briefed_from_one_template_are_named_by_what_sets_them_apart(self):
        run = self.tmp / "run"
        run.mkdir()
        busy = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            pgid, start = self.wait_seen(busy.pid)
            common = "You are a forked worker of the lead session; make your worktree with git worktree add "
            theirs, log = self.worker(run, common + "wt-billing and fix the billing rounding", busy.pid, pgid, start)
            self.worker(run, common + "wt-notify and fix the notice retries", busy.pid, pgid, start)
            (theirs / "ended").touch()
            self.assertIn(" · worker ended: “…wt-billing and fix the billing rounding”, $0.00", self.line(run))
        finally:
            busy.kill()
            busy.wait()

    def test_a_short_shared_start_is_kept(self):
        a, b = self.tmp / "a", self.tmp / "b"
        for d, text in ((a, "Fix the ledger rounding"), (b, "Fix the notice retries")):
            d.mkdir()
            (d / "launch.json").write_text(json.dumps({"args": ["-p", text]}))
        named = family.named({"log": str(a)}, ["Fix the ledger rounding", "Fix the notice retries"])
        self.assertEqual(named, "“Fix the ledger rounding”")

    def test_wait_returns_when_a_worker_ends_and_names_it(self):
        run = self.tmp / "run"
        run.mkdir()
        busy = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            pgid, start = self.wait_seen(busy.pid)
            theirs, _ = self.worker(run, "a brief", busy.pid, pgid, start)
            threading.Timer(1.0, lambda: (theirs / "ended").touch()).start()
            began = time.monotonic()
            said = family.wait(str(run), 20, step=0.2)
            self.assertLess(time.monotonic() - began, 10)
            self.assertEqual(said[0], "worker ended: “a brief”, $0.00")
            self.assertEqual(said[1], "nothing of this run's is running now")
            self.assertNotIn("worker ended", self.line(run))         # the meter does not say it again
        finally:
            busy.kill()
            busy.wait()

    def test_wait_returns_when_a_job_ends(self):
        run = self.tmp / "run"
        run.mkdir()
        job = subprocess.Popen(["bash", "-c", "sleep 1.5 & wait"], start_new_session=True)
        pgid, start = self.wait_seen(job.pid)
        family.append(run / "jobs.jsonl", {"pgid": pgid, "command": "make all", "members": [[job.pid, start]]})
        threading.Thread(target=job.wait).start()                     # reaped, as init reaps a real job
        self.assertEqual(family.wait(str(run), 20, step=0.2),
                         ["job ended: `make all`", "nothing of this run's is running now"])

    def test_wait_says_when_nothing_ended_in_time(self):
        run = self.tmp / "run"
        run.mkdir()
        busy = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            pgid, start = self.wait_seen(busy.pid)
            self.worker(run, "a brief", busy.pid, pgid, start)
            self.assertEqual(family.wait(str(run), 0.5, step=0.2),
                             ["nothing ended in 0.5 s; still running: 1 worker"])
        finally:
            busy.kill()
            busy.wait()

    def test_wait_returns_when_the_deadline_passes(self):
        run = self.tmp / "run"
        run.mkdir()
        busy = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            pgid, start = self.wait_seen(busy.pid)
            self.worker(run, "a brief", busy.pid, pgid, start)
            os.environ["CLAUDE_FREEHAND_DEADLINE"] = str(time.time() + 1.0)
            began = time.monotonic()
            self.assertEqual(family.wait(str(run), 20, step=0.2), ["the deadline passed; still running: 1 worker"])
            self.assertLess(time.monotonic() - began, 5)
            os.environ["CLAUDE_FREEHAND_DEADLINE"] = str(time.time() - 60)     # already past: the seconds count
            self.assertEqual(family.wait(str(run), 0.5, step=0.2),
                             ["nothing ended in 0.5 s; still running: 1 worker"])
        finally:
            os.environ.pop("CLAUDE_FREEHAND_DEADLINE", None)
            busy.kill()
            busy.wait()

    def test_wait_with_nothing_running_returns_at_once(self):
        run = self.tmp / "run"
        run.mkdir()
        began = time.monotonic()
        self.assertEqual(family.wait(str(run), 30), ["nothing of this run's is running now"])
        self.assertLess(time.monotonic() - began, 5)

    def test_the_launcher_waits_from_a_runs_commands(self):
        self.link("claude-freehand")
        run = self.tmp / "run"
        run.mkdir()
        out = subprocess.run([str(self.bin / "claude-freehand"), "--wait", "5"], capture_output=True, text=True,
                             env={**self.env, "CLAUDE_FREEHAND_RUN_DIR": str(run)})
        self.assertEqual((out.returncode, out.stdout), (0, "nothing of this run's is running now\n"))
        out = subprocess.run([str(self.bin / "claude-freehand"), "--wait"], capture_output=True, text=True,
                             env=self.env)
        self.assertEqual(out.returncode, 2)
        self.assertIn("runs from that run's commands", out.stderr)
        self.assertFalse(self.log.exists())                           # claude never started


class Shell(Sandbox):
    def test_the_default_limit_is_named_when_it_stopped_a_command(self):
        env = {**os.environ, "CLAUDE_CODE_SHELL": "bash"}
        text, code, _ = shell.run(str(self.tmp), "sleep 3", 1, env, given=False)
        self.assertIsNone(code)
        self.assertTrue(text.endswith("[stopped after 1 s, the limit when timeout_s is left out; it can be up to "
                                      "86400]"), text)
        text, _, _ = shell.run(str(self.tmp), "sleep 3", 1, env, given=True)
        self.assertTrue(text.endswith("[stopped after 1 s]"), text)

    def test_a_job_left_running_is_recorded(self):
        run, log = self.tmp / "run", self.tmp / "log"
        run.mkdir()
        log.mkdir()
        env = {**os.environ, "CLAUDE_CODE_SHELL": "bash", "CLAUDE_FREEHAND_RUN_DIR": str(run)}
        _, _, job = shell.run(str(self.tmp), "(sleep 2 > /dev/null 2>&1 &)", 10, env)
        self.assertTrue(job)
        _, _, job = shell.run(str(self.tmp), "echo hi", 10, env)
        self.assertFalse(job)
        [entry] = family.jsonl(run / "jobs.jsonl")
        self.assertEqual(entry["command"], "(sleep 2 > /dev/null 2>&1 &)")
        self.assertTrue(entry["members"])
        self.assertEqual([j["running"] for j in family.jobs(str(run))], [True])
        self.assertEqual(family.stop(str(run)), [f"job {entry['pgid']}"])
        time.sleep(0.5)
        self.assertEqual([j["running"] for j in family.jobs(str(run))], [False])

    def test_stopping_the_shell_stops_the_commands_still_running(self):
        marker = self.tmp / "survived"
        proc = subprocess.Popen([sys.executable, str(ROOT / "share" / "shell.py"), str(self.tmp)],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "bash", "arguments": {"command": f"sleep 3; touch {marker}"}}}
        proc.stdin.write(json.dumps(call) + "\n")
        proc.stdin.flush()
        time.sleep(1)
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=10)
        proc.stdin.close()
        proc.stdout.close()
        time.sleep(3)
        self.assertFalse(marker.exists())


class Summary(Sandbox):
    def test_workers_and_the_whole_runs_cost(self):
        log, run, wlog, wrun = (self.tmp / n for n in ("log", "run", "wlog", "wrun"))
        for d in (log, run, wlog, wrun):
            d.mkdir()
        project = self.home / ".claude" / "projects" / "-w"
        project.mkdir(parents=True)
        (project / "s1.jsonl").write_text(json.dumps({"type": "assistant", "timestamp": "2026-12-05T10:00:00Z",
                                                      "message": {"id": "m", "model": "claude-opus-5-5", "usage": {
                                                          "output_tokens": 50000}, "content": []}}) + "\n")  # $1
        deadline = datetime(2026, 12, 8, 11, 0).timestamp()
        (log / "launch.json").write_text(json.dumps({"session_id": "s1", "run_dir": str(run), "env": {
            "CLAUDE_FREEHAND_DEADLINE": str(int(deadline))}}))
        (log / "commands.log").write_text(json.dumps({"seconds": 1, "exit": 0, "left_running": True}) + "\n")
        family.append(run / "children.jsonl", {"run_dir": str(wrun), "session": "w1", "log": str(wlog), "cwd": "/w2",
                                               "pid": 1, "pgid": 1, "start": "never"})
        (wlog / "summary.json").write_text(json.dumps({"cost_usd": 1.5}))
        (wrun / "ended").touch()
        subprocess.run([sys.executable, str(ROOT / "share" / "summary.py"), str(log), "0"], env=self.env,
                       capture_output=True, check=True)
        data = json.loads((log / "summary.json").read_text())
        self.assertEqual(data["workers"], [{"session": "w1", "cwd": "/w2", "log": str(wlog), "run_dir": str(wrun),
                                            "running": False, "cost_usd": 1.5}])
        self.assertEqual(data["cost_usd"], 2.5)
        self.assertEqual(data["cost_usd_workers"], 1.5)                   # a part of cost_usd, not added to it
        self.assertEqual(data["commands"]["left_running"], 1)
        self.assertTrue(data["deadline"].startswith("2026-12-08T11:00:00"))


class Fork(Sandbox):
    """A run started with --resume <session> --fork-session: a new session holding a copy of that conversation."""

    def launch(self, *args):
        self.link("claude-freehand")
        subprocess.run([str(self.bin / "claude-freehand"), *args], env=self.env, cwd=self.tmp, check=True,
                       capture_output=True, stdin=subprocess.DEVNULL)
        return self.call()

    def test_a_fork_is_the_runs_own_session(self):
        call = self.launch("--resume", "parent-1", "--fork-session", "-p", "task")
        argv, env = call["argv"], call["env"]
        own = argv[argv.index("--session-id") + 1]
        self.assertEqual(env["CLAUDE_FREEHAND_SESSION"], own)
        self.assertNotEqual(own, "parent-1")
        self.assertEqual(argv[argv.index("--resume") + 1], "parent-1")
        launch = json.loads((runs(self.home) / own / "launch.json").read_text())
        self.assertEqual(launch["session_id"], own)
        self.assertLessEqual(abs(float(env["CLAUDE_FREEHAND_FORKED_AT"]) - time.time()), 30)

    def test_a_fork_named_by_session_id_keeps_that_name(self):
        call = self.launch("--resume", "parent-1", "--fork-session", "--session-id", "named-2", "-p", "task")
        self.assertEqual(call["argv"].count("--session-id"), 1)
        self.assertEqual(call["env"]["CLAUDE_FREEHAND_SESSION"], "named-2")

    def test_a_resume_is_still_the_session_it_names(self):
        call = self.launch("--resume", "parent-1", "-p", "task")
        self.assertNotIn("--session-id", call["argv"])
        self.assertEqual(call["env"]["CLAUDE_FREEHAND_SESSION"], "parent-1")
        self.assertNotIn("CLAUDE_FREEHAND_FORKED_AT", call["env"])

    def test_the_prompt_describes_it(self):
        argv = self.launch("-p", "task")["argv"]
        prompt = argv[argv.index("--system-prompt") + 1]
        self.assertIn("Given `--resume $CLAUDE_FREEHAND_SESSION --fork-session` before -p, it starts from a copy of "
                      "this conversation as it stands", prompt)
        self.assertIn("--wait [seconds]` returns as soon as one of this run's workers or jobs ends, saying which",
                      prompt)
        self.assertIn("Such a run has this run's model, or with --model a weaker one, never a stronger;", prompt)

    def copied(self, at):
        """A fork's transcript: one turn copied from the conversation it was forked from (an hour old), one its own."""
        old = (datetime.fromtimestamp(at, timezone.utc) - timedelta(hours=1)).isoformat()
        new = datetime.fromtimestamp(at + 5, timezone.utc).isoformat()
        project = self.home / ".claude" / "projects" / "-w"
        project.mkdir(parents=True, exist_ok=True)
        t = project / "fork-1.jsonl"
        t.write_text("\n".join(json.dumps({"type": "assistant", "timestamp": ts, "message": {
            "id": mid, "model": "claude-opus-5-5", "content": [{"type": "tool_use", "id": mid}],
            "usage": {"input_tokens": 0, "output_tokens": 50000}}}) for mid, ts in (("m-old", old), ("m-new", new))))
        return t

    def test_the_meter_counts_only_the_forks_own_turns(self):
        at = time.time() - 60
        event = json.dumps({"transcript_path": str(self.copied(at)), "tool_use_id": "m-new"})
        out = subprocess.run(["python3", str(METER)], input=event, capture_output=True, text=True,
                             env={**self.env, "CLAUDE_FREEHAND_FORKED_AT": str(at)})
        line = json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("[meter] turn 1 ·", line)
        self.assertIn("$1.00", line)

    def test_the_summary_counts_only_the_forks_own_turns_and_names_each_workers_brief(self):
        at = time.time() - 60
        self.copied(at)
        log, run, wlog = self.tmp / "log", self.tmp / "run", self.tmp / "wlog"
        for d in (log, run, wlog):
            d.mkdir()
        (log / "launch.json").write_text(json.dumps({"session_id": "fork-1", "run_dir": str(run), "env": {
            "CLAUDE_FREEHAND_FORKED_AT": str(at)}}))
        (wlog / "launch.json").write_text(json.dumps({"args": ["--resume", "fork-1", "--fork-session", "-p", "do x"]}))
        family.append(run / "children.jsonl", {"run_dir": str(self.tmp / "wrun"), "session": "w1", "log": str(wlog),
                                               "cwd": "/w", "pid": 1, "pgid": 1, "start": "never"})
        subprocess.run([sys.executable, str(ROOT / "share" / "summary.py"), str(log), "0"], env=self.env,
                       capture_output=True, check=True)
        data = json.loads((log / "summary.json").read_text())
        self.assertEqual((data["sessions"][0]["turns"], data["sessions"][0]["cost_usd"]), (1, 1.0))
        self.assertEqual((data["workers"][0]["brief"], data["workers"][0]["forked"]), ("do x", True))


class Shared(Sandbox):
    """What another run in the same repository, or a commit on another branch, changes that meets what this run
    changed: a file both changed, or one a changed file of this run names. Nothing else, and each thing once."""

    def git(self, *args, at=None):
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
        if at is not None:
            env["GIT_COMMITTER_DATE"] = env["GIT_AUTHOR_DATE"] = f"@{int(at)} +0000"
        subprocess.run(["git", *args], env=env, check=True, capture_output=True)

    def write(self, folder, name, text):
        (folder / name).write_text(text)

    def setUp(self):
        super().setUp()
        self.repo, self.other = self.tmp / "repo", self.tmp / "elsewhere"
        for r in (self.repo, self.other):
            r.mkdir()
            self.git("-C", str(r), "init", "-q", "-b", "main")
            self.write(r, "store.py", "def record(): pass\n")
            self.write(r, "report.py", "import store\n")
            self.write(r, "invoice.py", "x = 1\n")
            self.git("-C", str(r), "add", "-A")
            self.git("-C", str(r), "commit", "-q", "-m", "start", at=time.time() - 3600)
        self.wt = self.tmp / "wt"
        self.git("-C", str(self.repo), "worktree", "add", "-q", "-b", "side", str(self.wt))
        self.runs = self.tmp / "state" / "claude-freehand" / "runs"
        self.mine = self.fake("mine", self.repo, "my task")
        (self.mine / "started").write_text(f"{int(time.time()) - 600}\n")
        head = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True, text=True)
        (self.mine / "start-head").write_text(head.stdout)
        self.env_patch = unittest.mock.patch.dict(os.environ, {"CLAUDE_FREEHAND_LOG_DIR": str(self.runs / "mine")})
        self.env_patch.start()
        os.environ.pop("CLAUDE_FREEHAND_PARENT_RUN_DIR", None)
        os.environ.pop("CLAUDE_FREEHAND_DROP", None)

    def tearDown(self):
        self.env_patch.stop()
        super().tearDown()

    def fake(self, name, cwd, task, pid=None):
        log, run_dir = self.runs / name, self.tmp / f"run-{name}"
        log.mkdir(parents=True)
        run_dir.mkdir()
        (log / "launch.json").write_text(json.dumps({
            "time": "2026-12-08T22:34:00+0200", "cwd": str(cwd), "run_dir": str(run_dir),
            "args": ["-p", task] if task else [],
            "env": {"CLAUDE_FREEHAND_LAUNCHER_PID": str(pid or os.getpid())}}))
        return run_dir

    def parts(self, later=0):
        return family.shared(str(self.mine), str(self.repo), now=time.time() + later)

    def test_nothing_before_this_run_changes_a_file(self):
        self.fake("peer", self.wt, "usage charges")
        self.write(self.wt, "store.py", "def record(): return 'kept as sent'\n")
        self.assertEqual(self.parts(), [])

    def test_a_file_both_change_and_a_file_one_of_mine_names(self):
        self.fake("peer", self.wt, "usage charges")
        self.write(self.wt, "store.py", "def record(): return 'kept as sent'\n")
        self.write(self.wt, "invoice.py", "x = 2\n")
        self.write(self.repo, "report.py", "import store\nstore.record()\n")
        (line,) = self.parts()
        self.assertRegex(line, r"^another run \(“usage charges”, in .*wt\) changes store\.py, named in report\.py, "
                               r"changed here$")
        self.assertEqual(self.parts(later=30), [])
        self.write(self.wt, "report.py", "import store\n# theirs\n")
        (line,) = self.parts(later=60)
        self.assertTrue(line.endswith("changes report.py, changed here too"), line)

    def test_at_most_every_twenty_seconds(self):
        self.fake("peer", self.wt, "usage charges")
        self.write(self.repo, "report.py", "import store\nstore.record()\n")
        self.assertEqual(self.parts(), [])
        self.write(self.wt, "store.py", "def record(): return 1\n")
        self.assertEqual(self.parts(later=5), [])
        self.assertEqual(len(self.parts(later=25)), 1)

    def test_a_run_in_this_same_folder_is_said_once(self):
        self.fake("near", self.repo, "")
        self.assertEqual(self.parts(), ["another run works in this folder: an interactive session"])
        self.assertEqual(self.parts(later=30), [])

    def test_not_its_workers_its_parent_ended_dead_or_other_repositories(self):
        self.write(self.repo, "report.py", "import store\nstore.record()\n")
        for name, cwd in (("worker", self.wt), ("parent", self.wt), ("away", self.other), ("done", self.wt),
                          ("dead", self.wt), ("summed", self.wt)):
            rd = self.fake(name, cwd, name, pid=2 ** 22 + 7 if name == "dead" else None)
            if name == "worker":
                family.append(self.mine / "children.jsonl", {"run_dir": str(rd)})
            if name == "parent":
                os.environ["CLAUDE_FREEHAND_PARENT_RUN_DIR"] = str(rd)
            if name == "done":
                (rd / "ended").touch()
            if name == "summed":
                (self.runs / name / "summary.json").write_text("{}")
        self.write(self.wt, "store.py", "def record(): return 1\n")
        self.write(self.other, "store.py", "def record(): return 1\n")
        self.assertEqual(self.parts(), [])

    def test_a_commit_on_another_branch_that_meets_a_change_here(self):
        self.write(self.repo, "report.py", "import store\nstore.record()\n")
        self.write(self.wt, "invoice.py", "x = 3\n")
        self.git("-C", str(self.wt), "commit", "-qam", "invoices")
        self.assertEqual(self.parts(), [])
        self.write(self.wt, "store.py", "def record(): return 'sent'\n")
        self.git("-C", str(self.wt), "commit", "-qam", "Store charges as sent")
        (line,) = self.parts(later=30)
        self.assertRegex(line, r"^commit [0-9a-f]{7,} in side \(“Store charges as sent”\) changes store\.py, named "
                               r"in report\.py, changed here$")
        self.assertEqual(self.parts(later=60), [])

    def test_a_name_is_met_as_a_whole_word_with_or_without_a_dot(self):
        for name, text in (("report.py", "import ledger_store\nfrom store_v2 import x\n"),
                           ("notes.md", "see rates.v2 and rates-table, not myrates.v2x\n")):
            self.write(self.repo, name, text)
        theirs = {"src/ledger_store.py", "src/store.py", "data/rates.v2.json", "data/rates-table.csv", "ui/x.ts"}
        texts = {}
        pairs = family.meets({"report.py", "notes.md"}, theirs, str(self.repo), texts)
        self.assertEqual(sorted(pairs), [("data/rates-table.csv", "notes.md"), ("data/rates.v2.json", "notes.md"),
                                         ("src/ledger_store.py", "report.py")])
        self.assertEqual(set(texts), {"report.py", "notes.md"})          # each file read once, kept for the next
        self.write(self.repo, "report.py", "changed after it was read\n")
        self.assertIn(("src/ledger_store.py", "report.py"), family.meets({"report.py"}, theirs, str(self.repo), texts))

    def test_dropped_for_measuring(self):
        self.fake("near", self.repo, "")
        with unittest.mock.patch.dict(os.environ, {"CLAUDE_FREEHAND_DROP": "commits"}):
            parts = family.meter_parts(str(self.mine), time.time(), str(self.repo))
        self.assertFalse(any("another run" in p for p in parts))

    def test_the_launcher_records_the_start_and_the_prompt_says_it(self):
        self.link("claude-freehand")
        subprocess.run([str(self.bin / "claude-freehand"), "-p", "hi"], env={**self.env, "HOME": str(self.home)},
                       cwd=self.repo, capture_output=True, check=True, stdin=subprocess.DEVNULL)
        (log,) = [d for d in (self.home / ".local" / "state" / "claude-freehand" / "runs").iterdir()]
        launch = json.loads((log / "launch.json").read_text())
        self.assertTrue((Path(launch["run_dir"]) / "started").read_text().strip().isdigit())
        self.assertRegex((Path(launch["run_dir"]) / "start-head").read_text().strip(), r"^[0-9a-f]{40}$")
        self.assertIn("The meter names each change since this run started, by another claude-freehand run in this "
                      "repository or in a commit on another branch, to a file this run has changed or to one that a "
                      "file it changed names; and another run working in this same folder.",
                      (log / "prompt.txt").read_text().replace("\n", " "))
