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

# A fake agent: one assistant message per line of usage, then (unless told to stall) a result.
FAKE = r'''#!/usr/bin/env python3
import json, os, sys, time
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
