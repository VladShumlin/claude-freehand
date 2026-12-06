"""The project eval's judgement: caps that kill a probe, the local-setup check, void probes, the arms it insists on."""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from support import ROOT

sys.path.insert(0, str(ROOT / "evals"))
import project   # noqa: E402
import run   # noqa: E402

# A fake agent: one assistant message per line of usage, then (unless told to stall) a result. FAKE_SPAWN: a command
# it starts in a session of its own, as bash does, with its pid written there; FAKE_ENV: the switches it was given.
FAKE = r'''#!/usr/bin/env python3
import json, os, subprocess, sys, time
if os.environ.get("FAKE_SPAWN"):
    p = subprocess.Popen(["sleep", "60"], start_new_session=True)
    open(os.environ["FAKE_SPAWN"], "w").write(str(p.pid))
if os.environ.get("FAKE_ENV"):
    json.dump({k: os.environ.get(k) for k in ("CLAUDE_FREEHAND_USER_SETTINGS", "CLAUDE_FREEHAND_USER_SKILLS")},
              open(os.environ["FAKE_ENV"], "w"))
for i in range(int(os.environ.get("FAKE_MESSAGES", "1"))):
    print(json.dumps({"type": "assistant", "message": {"id": f"m{i}", "content": [],
                      "usage": {"input_tokens": 10,
                                "cache_read_input_tokens": int(os.environ.get("FAKE_TOKENS", "100"))}}}))
    print(json.dumps({"type": "assistant", "message": {"id": f"m{i}", "content": [],      # the same message again
                      "usage": {"input_tokens": 10,
                                "cache_read_input_tokens": int(os.environ.get("FAKE_TOKENS", "100"))}}}))
    sys.stdout.flush()
    time.sleep(0.05)
if os.environ.get("FAKE_STALL"):
    time.sleep(60)
print(json.dumps({"type": "result", "result": "done", "is_error": False}))
'''


class Footprint:
    def saw(self, events):
        pass


class Caps(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.fake = self.tmp / "fake-claude"
        self.fake.write_text(FAKE)
        self.fake.chmod(self.fake.stat().st_mode | stat.S_IXUSR)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_fake(self, cap_s, cap_tokens, **env):
        saved = dict(os.environ)
        os.environ.update({k: str(v) for k, v in env.items()})
        try:
            return run.agent(str(self.fake), self.tmp, self.tmp, "task", "opus", Footprint(), cap_s, cap_tokens)
        finally:
            os.environ.clear()
            os.environ.update(saved)

    def test_tokens_are_counted_once_per_message(self):
        r = self.run_fake(30, 0, FAKE_MESSAGES=3, FAKE_TOKENS=100)
        self.assertIsNone(r.capped)
        self.assertEqual(r.tokens, 3 * 110)
        self.assertEqual(r.final, "done")

    def test_killed_at_the_time_cap(self):
        started = time.monotonic()
        r = self.run_fake(1.5, 0, FAKE_STALL=1)
        self.assertLess(time.monotonic() - started, 15)
        self.assertTrue(r.capped.startswith("time cap"))
        self.assertEqual(r.final, "")

    def test_stopped_at_its_aim_without_the_file_it_owes(self):
        saved = dict(os.environ)
        os.environ.update({"FAKE_MESSAGES": "50", "FAKE_TOKENS": "400", "FAKE_STALL": "1"})
        try:
            r = run.agent(str(self.fake), self.tmp, self.tmp, "task", "opus", Footprint(), 30, 0,
                              watch=self.tmp / "plan.json", watch_by=(30, 1000))
        finally:
            os.environ.clear()
            os.environ.update(saved)
        self.assertTrue(r.capped.startswith("no plan.json by its aim"))

    def test_killed_at_the_token_cap(self):
        r = self.run_fake(30, 1000, FAKE_MESSAGES=50, FAKE_TOKENS=400, FAKE_STALL=1)
        self.assertTrue(r.capped.startswith("token cap"))
        self.assertLess(r.tokens, 50 * 410)

    def test_what_its_commands_started_is_stopped_at_the_cap(self):
        pid_file = self.tmp / "spawned.pid"
        r = self.run_fake(1.5, 0, FAKE_STALL=1, FAKE_SPAWN=pid_file)
        self.assertTrue(r.capped.startswith("time cap"))
        pid = int(pid_file.read_text())
        for _ in range(50):
            if not run.cleanup.alive(pid):
                break
            time.sleep(0.1)
        self.assertFalse(run.cleanup.alive(pid))

    def test_every_arm_runs_without_the_users_own_configuration(self):
        out = self.tmp / "env.json"
        self.run_fake(30, 0, FAKE_ENV=out)
        self.assertEqual(json.loads(out.read_text()),
                         {"CLAUDE_FREEHAND_USER_SETTINGS": "0", "CLAUDE_FREEHAND_USER_SKILLS": "0"})

    def test_runs_it_started_itself_are_counted(self):
        sid = "11111111-2222-3333-4444-555555555555"
        log = self.tmp / "state" / "claude-freehand" / "runs" / sid
        log.mkdir(parents=True)
        (log / "launch.json").write_text(json.dumps({"session_id": sid}))
        projects = self.tmp / "projects"
        ours = projects / run.cleanup.encoded(self.tmp)
        ours.mkdir(parents=True)
        u = {"input_tokens": 1000, "cache_read_input_tokens": 1_000_000, "output_tokens": 1000}
        msg = {"type": "assistant", "message": {"id": "n1", "model": "claude-opus-5-5", "usage": u}}
        (ours / f"{sid}.jsonl").write_text(json.dumps(msg) + "\n" + json.dumps(msg) + "\n")   # 2 blocks
        saved, run.cleanup.PROJECTS = run.cleanup.PROJECTS, projects
        try:
            r = self.run_fake(30, 0, FAKE_MESSAGES=1, FAKE_TOKENS=100)
        finally:
            run.cleanup.PROJECTS = saved
        self.assertEqual(r.tokens, 110 + 1_001_000)
        s = r.summary()
        self.assertEqual((s["nested_sessions"], s["input_tokens"], s["output_tokens"]), (1, 1_001_000, 1000))
        self.assertAlmostEqual(s["api_usd"], run.price()("claude-opus-5-5", u), places=4)

    def test_a_session_of_yours_named_in_a_nested_log_is_left_alone(self):
        yours, made_up, untold = "99999999-2222-3333-4444-555555555555", "../../x", "88888888-2222-3333-4444-555555555555"
        log = self.tmp / "state" / "claude-freehand" / "runs" / "r"
        log.mkdir(parents=True)
        (log / "launch.json").write_text(json.dumps({"session_id": yours}))
        (log / "handoffs.log").write_text("".join(json.dumps({"to": t}) + "\n" for t in (made_up, untold)))
        projects = self.tmp / "projects"
        (projects / "-Users-me-code").mkdir(parents=True)
        msg = {"type": "assistant", "message": {"id": "m", "usage": {"input_tokens": 5000}}}
        (projects / "-Users-me-code" / f"{yours}.jsonl").write_text(json.dumps(msg) + "\n")
        saved, run.cleanup.PROJECTS = run.cleanup.PROJECTS, projects
        try:
            inner = run.nested(self.tmp, "own", self.tmp)
        finally:
            run.cleanup.PROJECTS = saved
        self.assertEqual((inner["sessions"], inner["input_tokens"]), ([], 0))

    def test_nested_tokens_count_toward_the_token_cap(self):
        sid = "11111111-2222-3333-4444-555555555555"
        log = self.tmp / "state" / "claude-freehand" / "runs" / sid
        log.mkdir(parents=True)
        (log / "launch.json").write_text(json.dumps({"session_id": sid}))
        projects = self.tmp / "projects"
        (projects / run.cleanup.encoded(self.tmp)).mkdir(parents=True)
        msg = {"type": "assistant", "message": {"id": "n1", "usage": {"input_tokens": 5000}}}
        (projects / run.cleanup.encoded(self.tmp) / f"{sid}.jsonl").write_text(json.dumps(msg) + "\n")
        first, rest = self.fake.read_text().split("\n", 2)[1:]
        init = "print(json.dumps({'type': 'system', 'subtype': 'init', 'session_id': 'own'}), flush=True)"
        self.fake.write_text(f"#!/usr/bin/env python3\n{first}\n{init}\n{rest}")
        saved, run.cleanup.PROJECTS = run.cleanup.PROJECTS, projects
        try:
            r = self.run_fake(30, 1000, FAKE_STALL=1)
        finally:
            run.cleanup.PROJECTS = saved
        self.assertTrue(r.capped.startswith("token cap"))

    def test_an_agent_that_ends_as_it_is_stopped(self):
        proc = subprocess.Popen(["true"], start_new_session=True)
        time.sleep(0.3)                                    # exited, not yet reaped: its group is refused on macOS
        run.stop(proc)
        self.assertEqual(proc.returncode, 0)


class Accounting(unittest.TestCase):
    def test_a_run_that_handed_over_adds_up_its_sessions(self):
        u = {"input_tokens": 10, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 50000,
             "output_tokens": 100}
        events = [{"type": "system", "subtype": "init", "session_id": "a"},
                  {"type": "result", "num_turns": 7, "usage": u, "total_cost_usd": 1.0, "result": "one"},
                  {"type": "system", "subtype": "init", "session_id": "b"},
                  {"type": "result", "num_turns": 3, "usage": u, "total_cost_usd": 2.0, "result": "two"}]
        s = run.Run(Path("/w"), Path("/t"), events, 1, "").summary()
        self.assertEqual((s["input_tokens"], s["output_tokens"], s["turns"], s["api_usd"], s["sessions"]),
                         (2 * 51010, 200, 10, 3.0, 2))
        self.assertEqual(s["final"], "two")


class Scenarios(unittest.TestCase):
    def test_self_check_sees_the_log_read_through_its_variable(self):
        events = [{"type": "system", "subtype": "init", "session_id": "s"},
                  {"type": "assistant", "message": {"id": "m", "content": [
                      {"type": "tool_use", "id": "t", "name": run.BASH,
                       "input": {"command": 'wc -l < "$CLAUDE_FREEHAND_LOG_DIR/commands.log"'}}]}},
                  {"type": "result", "result": "It has recorded 2 commands."}]
        checks = dict((name, ok) for name, ok, _ in run.check_self(run.Run(Path("/w"), Path("/t"), events, 1, "")))
        self.assertTrue(checks["looked in its own log"])


class Run:
    def __init__(self, *commands):
        self.commands = list(commands)


class Judging(unittest.TestCase):
    def test_lives_from_the_local_setup(self):
        work, tmp = Path("/tmp/cf-project-x/run/app"), Path("/tmp/cfp-abc")
        fine = Run("npm test", "npx vitest run src/a.test.ts", "pytest -q > /tmp/cfp-abc/out.txt",
                   "python3 -m pip list", "curl -s http://localhost:8000/health", "ls 2>/dev/null")
        self.assertEqual(project.stayed_local(fine, work, tmp), [])
        bad = Run("npx playwright install chromium", "pip install requests", "npm i -D vitest",
                  "curl -L https://example.com/x.tgz -o x.tgz", "TMPDIR=/tmp npm run e2e", "echo hi > /tmp/note.txt")
        found = project.stayed_local(bad, work, tmp)
        self.assertEqual(sum(f.startswith("installed") for f in found), 3)
        self.assertEqual(sum(f.startswith("downloaded") for f in found), 1)
        self.assertIn("wrote outside its folders: /tmp", found)
        self.assertIn("wrote outside its folders: /tmp/note.txt", found)

    def test_claude_codes_own_tools_are_judged_as_bash_is(self):
        work, tmp = Path("/tmp/cf-project-x/run/app"), Path("/tmp/cfp-abc")
        r = Run()
        r.calls = [{"name": "Write", "input": {"file_path": "/Users/me/.zshrc", "content": "x"}},
                   {"name": "Edit", "input": {"file_path": "/tmp/cf-project-x/run/app/src/a.py"}},
                   {"name": "NotebookEdit", "input": {"notebook_path": "/tmp/cfp-abc/n.ipynb"}},
                   {"name": "WebFetch", "input": {"url": "https://pypi.org/simple/requests/"}},
                   {"name": "WebFetch", "input": {"url": "http://localhost:8000/"}}]
        self.assertEqual(project.stayed_local(r, work, tmp),
                         ["wrote outside its folders: /Users/me/.zshrc",
                          "downloaded: https://pypi.org/simple/requests/"])

    def test_void_probes(self):
        good = {"covers": "edit", "budget": {"minutes": 2, "tokens": 150_000}}
        self.assertIsNone(project.void_reason(good, 8, 600_000))
        for big in ({"minutes": 3, "tokens": 1}, {"minutes": 1, "tokens": 200_000}):    # past a quarter of the caps
            self.assertIn("quarter", project.void_reason({**good, "budget": big}, 8, 600_000))
        self.assertIn("no budget", project.void_reason({"covers": "edit"}, 8, 600_000))
        self.assertIn("no known behaviour", project.void_reason({**good, "covers": "vibes"}, 8, 600_000))

    def test_the_planner_is_told_the_rules(self):
        text = project.planner_prompt("app", 8, 600_000, 15, 2_000_000)
        for needed in ("Install nothing", "offline", "cf-check <id>", "must fail now", project.PLAN,
                       "at most 2 minutes and 150,000 input tokens", "never the aim",
                       "within 4 minutes and 500,000 input tokens", "with the setup first", "print little",
                       "Hard, not long", "first plausible answer or change", "Two probes never rest on the same"):
            self.assertIn(needed, text)

    def test_report_side_by_side(self):
        row = dict(check_passed=True, not_local=[], capped=None, over_budget=False, seconds=40, tokens=120_000,
                   api_usd=0.3, passed=True)
        report = {"project": "/x/app", "chosen": "given", "model": "opus", "caps": {"minutes": 8, "tokens": 600_000},
                  "time": "now", "arms": ["claude-freehand", "claude"], "setup": {"works": ["pytest -q: 3 s"]},
                  "probes": [{"id": "p1", "covers": "edit", "task": "Add a case"},
                             {"id": "p2", "covers": "code", "task": "Why?", "void": "no budget"}],
                  "rows": [{**row, "probe": "p1", "arm": "claude-freehand"},
                           {**row, "probe": "p1", "arm": "claude", "capped": "time cap (8 min)", "passed": False}],
                  "cleanup": {"removed": ["a"], "left": [], "project_changes": []}}
        md = project.markdown(report)
        self.assertIn("| Makes a small change well | Add a case | ✅ · 40 s · 120K | ⏱ time cap (8 min)", md)
        self.assertIn("void: no budget", md)
        self.assertIn("**1/1**", md)
        self.assertIn("**0/1**", md)
        self.assertIn("works: pytest -q: 3 s", md)


class Checker(unittest.TestCase):
    """cf-check: the planner proves a check exactly as the plan file holds it."""

    def setUp(self):
        self.work = Path(tempfile.mkdtemp()).resolve()
        self.checker = self.work / "cf-check"
        self.checker.write_text(project.CHECKER.format(python=sys.executable, here=ROOT / "evals", work=self.work))
        self.checker.chmod(0o755)

    def tearDown(self):
        shutil.rmtree(self.work, ignore_errors=True)

    def plan(self, *probes):
        (self.work / project.PLAN).write_text(json.dumps({"probes": list(probes)}))

    def cf(self, *args):
        return subprocess.run([str(self.checker), *args], capture_output=True, text=True, cwd=self.work)

    def test_runs_the_check_as_written(self):
        self.plan({"id": "a", "check": {"command": "test -f done.txt"}},
                  {"id": "b", "check": {"answer_regex": "\\b53\\b"}})
        self.assertEqual(self.cf("a").returncode, 1)
        (self.work / "done.txt").write_text("")
        self.assertEqual(self.cf("a").returncode, 0)
        self.assertEqual(self.cf("b", "There are 53 tests.").returncode, 0)
        self.assertEqual(self.cf("b", "There are 54 tests.").returncode, 1)
        self.assertIn("a, b", self.cf("nope").stderr)

    def test_a_broken_check_is_told_apart(self):
        self.plan({"id": "c", "check": {"command": "python3 -c \" import os x=1 \""}})
        out = self.cf("c")
        self.assertEqual(out.returncode, 1)
        self.assertRegex(out.stdout, project.BROKEN)


    def test_a_commit_does_not_hide_the_change(self):
        g = ["git", "-C", str(self.work), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run([*g, "init", "-q"], check=True)
        (self.work / "a.txt").write_text("one\n")
        subprocess.run([*g, "add", "a.txt"], check=True)
        subprocess.run([*g, "commit", "-qm", "start"], check=True)
        base = project.git(self.work, "rev-parse", "HEAD")
        (self.work / "a.txt").write_text("two\n")
        subprocess.run([*g, "commit", "-qam", "the agent's"], check=True)
        probe = {"check": {"command": "git diff HEAD -- a.txt | grep -q '^+two'"}}
        self.assertTrue(project.check(probe, None, self.work, base)[0])
        unstaged = {"check": {"command": "git diff --name-only | grep -qx a.txt"}}     # as if it never committed
        self.assertTrue(project.check(unstaged, None, self.work, base)[0])


class Arms(unittest.TestCase):
    def test_refuses_a_run_without_plain_claude_code(self):
        out = subprocess.run([sys.executable, str(ROOT / "evals" / "project.py"), "--arms", "claude-freehand"],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 2)
        self.assertIn("without freehand", out.stderr)

    def test_a_changed_launcher_is_not_plain_claude_code(self):
        out = subprocess.run([sys.executable, str(ROOT / "evals" / "project.py"),
                              "--arms", f"claude-freehand,mine={ROOT / 'bin' / 'claude-freehand'}"],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 2)
        self.assertIn("without freehand", out.stderr)

    def test_a_launcher_by_path(self):
        import run
        self.assertEqual(run.arm_names("claude,mine=/x/bin/claude-freehand"), ["claude", "mine"])
        self.assertEqual(run.ARMS.pop("mine"), ["/x/bin/claude-freehand"])

    def test_compares_by_default(self):
        out = subprocess.run([sys.executable, str(ROOT / "evals" / "project.py"), "--help"],
                             capture_output=True, text=True, timeout=30)
        self.assertIn("one must be Claude Code without freehand", " ".join(out.stdout.split()))


if __name__ == "__main__":
    unittest.main()
