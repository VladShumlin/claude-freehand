"""What a run tells the person: the check run on finished work (--done), the problems a run reports (--report), the
commands the permission check refused; and the effort a worker inherits, and the eval switch that leaves out parts of
the prompt."""
import json
import subprocess
import sys

from support import ROOT, Sandbox

# A claude that records each call; given --resume, it writes the file the check looks for when STUB_FIX says so.
RECORDING = r'''#!/usr/bin/env python3
import json, os, sys
with open(os.environ["STUB_LOG"] + "l", "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
if "--resume" in sys.argv and os.environ.get("STUB_FIX"):
    n = sum(1 for a in open(os.environ["STUB_LOG"] + "l") if "--resume" in json.loads(a))
    if n >= int(os.environ["STUB_FIX"]):
        open("ok.txt", "w").write("ok")
'''


def runs(home):
    return home / ".local" / "state" / "claude-freehand" / "runs"


class Done(Sandbox):
    def launch(self, *args, env=None):
        self.write_exe("claude", RECORDING)
        self.link("claude-freehand")
        (self.tmp / "claude-call.jsonl").unlink(missing_ok=True)
        proc = subprocess.run([str(self.bin / "claude-freehand"), *args], env={**self.env, **(env or {})},
                              cwd=self.tmp, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        calls = [json.loads(x) for x in (self.tmp / "claude-call.jsonl").read_text().splitlines()] \
            if (self.tmp / "claude-call.jsonl").exists() else []
        return proc, calls

    def summary(self):
        (log,) = runs(self.home).iterdir()
        return json.loads((log / "summary.json").read_text())

    def test_the_task_says_what_runs_when_it_ends(self):
        _, calls = self.launch("-p", "make ok.txt", "--done", "test -f ok.txt", env={"STUB_FIX": "1"})
        task = calls[0][calls[0].index("-p") + 1]
        self.assertTrue(task.startswith("make ok.txt\n\nWhen this task ends, the framework runs `test -f ok.txt` in "))
        self.assertIn("at most 3 times", task)
        self.assertIn("this session is paused, and the workers and jobs it left go on", task)
        self.assertIn("you can also run it yourself, at any time", task)
        self.assertNotIn("test -f ok.txt", calls[0][calls[0].index("--system-prompt") + 1])   # forks keep the cache

    def test_a_failed_check_goes_back_to_the_same_session_until_it_passes(self):
        proc, calls = self.launch("-p", "make ok.txt", "--done", "test -f ok.txt && echo fine || "
                                  "{ echo 'ok.txt is missing'; exit 4; }", env={"STUB_FIX": "2"})
        self.assertEqual((proc.returncode, len(calls)), (0, 3), proc.stderr)
        session = calls[0][calls[0].index("--session-id") + 1]
        for n, call in enumerate(calls[1:], start=1):
            self.assertEqual(call[call.index("--resume") + 1], session)
            self.assertEqual(call[-2], "--")
            self.assertIn(f"exited 4 after 0m 0s (time {n} of 3 it comes back)", call[-1])
            self.assertIn("ok.txt is missing", call[-1])
            self.assertIn("-p", call)
        self.assertEqual(self.summary()["done"]["exits"], [4, 4, 0])
        self.assertEqual(self.summary()["done"]["minutes"], [0.0, 0.0, 0.0])
        self.assertTrue(self.summary()["done"]["passed"])

    def test_at_most_the_tries_given(self):
        proc, calls = self.launch("-p", "x", "--done", "false", "--done-tries", "1")
        self.assertEqual(len(calls), 2)
        self.assertIn("`false` still exits 1 after 1 times back", proc.stderr)
        self.assertEqual(self.summary()["done"], {"command": "false", "passed": False, "exits": [1, 1],
                                                  "minutes": [0.0, 0.0]})
        self.assertIn("`false` still failed", proc.stderr)

    def test_only_with_a_task_given_with_p(self):
        self.link("claude-freehand")
        proc = subprocess.run([str(self.bin / "claude-freehand"), "--done", "true"], env=self.env, cwd=self.tmp,
                              capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("give the task with -p", proc.stderr)

    def test_no_check_without_done(self):
        _, calls = self.launch("-p", "x")
        self.assertEqual(len(calls), 1)
        self.assertNotIn("done", self.summary())


class Report(Sandbox):
    def test_a_problem_reaches_the_summary_and_the_person(self):
        self.link("claude-freehand")
        stub = RECORDING + r'''
import subprocess
subprocess.run([os.environ["CLAUDE_FREEHAND_BIN"], "--report", "the", "fixtures", "are", "missing"], check=True)
'''
        self.write_exe("claude", stub)
        proc = subprocess.run([str(self.bin / "claude-freehand"), "-p", "x"], env=self.env, cwd=self.tmp,
                              capture_output=True, text=True, stdin=subprocess.DEVNULL)
        (log,) = runs(self.home).iterdir()
        data = json.loads((log / "summary.json").read_text())
        self.assertEqual([p["problem"] for p in data["problems"]], ["the fixtures are missing"])
        self.assertIn("1 problem(s) reported", proc.stderr)

    def test_the_prompt_says_how_in_headless_runs(self):
        self.link("claude-freehand")
        subprocess.run([str(self.bin / "claude-freehand"), "-p", "x"], env=self.env, cwd=self.tmp,
                       capture_output=True, stdin=subprocess.DEVNULL)
        prompt = self.call()["argv"][self.call()["argv"].index("--system-prompt") + 1]
        self.assertIn('claude-freehand --report "<text>"` records a problem for the person', prompt)

    def test_only_from_a_runs_commands(self):
        self.link("claude-freehand")
        proc = subprocess.run([str(self.bin / "claude-freehand"), "--report", "x"], env=self.env,
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)


class Refused(Sandbox):
    def test_the_summary_counts_what_the_permission_check_refused(self):
        sys.path.insert(0, str(ROOT / "share"))
        import summary
        rec = {"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "content": [{"type": "text", "text": "Permission for this action was denied. "
                                                 "Reason: [PII Data Handling] reading another run. Ask."}]},
            {"type": "tool_result", "content": "fine"}]}}
        self.assertEqual(summary.refusals(rec), ["[PII Data Handling] reading another run"])
        self.assertEqual(summary.refusals({"type": "assistant", "message": {}}), [])


class Effort(Sandbox):
    def launch(self, *args, env=None):
        self.link("claude-freehand")
        proc = subprocess.run([str(self.bin / "claude-freehand"), *args], env={**self.env, **(env or {})},
                              cwd=self.tmp, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        call = self.call()
        return call["argv"], call["env"]

    def test_a_worker_runs_its_runs_effort_unless_given_one(self):
        parent = self.tmp / "parent-run"
        parent.mkdir()
        argv, env = self.launch("-p", "x", "--effort", "max")
        self.assertEqual((argv[argv.index("--effort") + 1], env["CLAUDE_FREEHAND_EFFORT"]), ("max", "max"))
        worker = {"CLAUDE_FREEHAND_RUN_DIR": str(parent), "CLAUDE_FREEHAND_EFFORT": "max"}
        argv, _ = self.launch("-p", "w", env=worker)
        self.assertEqual(argv[argv.index("--effort") + 1], "max")
        argv, _ = self.launch("-p", "w", "--effort=low", env=worker)
        self.assertEqual((argv[argv.index("--effort=low")], argv.count("--effort")), ("--effort=low", 0))

    def test_high_for_a_run_of_its_own(self):
        argv, env = self.launch("-p", "x", env={"CLAUDE_FREEHAND_EFFORT": "max"})
        self.assertEqual((argv[argv.index("--effort") + 1], env["CLAUDE_FREEHAND_EFFORT"]), ("high", "high"))


class Drop(Sandbox):
    def prompt(self, drop=None, ok=True):
        self.link("claude-freehand")
        env = {**self.env, **({"CLAUDE_FREEHAND_DROP": drop} if drop else {})}
        proc = subprocess.run([str(self.bin / "claude-freehand"), "-p", "x", "--max-minutes", "30"], env=env,
                              cwd=self.tmp, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if not ok:
            return proc
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv = self.call()["argv"]
        return argv[argv.index("--system-prompt") + 1]

    def test_leaves_out_the_parts_named_and_nothing_else(self):
        whole = self.prompt()
        lean = self.prompt("best-effort,commits,wait,report,handoff")
        self.assertIn("giving it your best effort", whole)
        for gone in ("giving it your best effort", "meter names each change since this run started", "--wait [seconds]",
                     "--report", "Your conversation is recorded in"):
            self.assertIn(gone, whole)
            self.assertNotIn(gone, lean)
        self.assertIn("as efficiently and accurately as possible.", lean)
        self.assertIn("This run has a deadline:", lean)
        self.assertIn("it is stopped when this run is stopped. Given `--resume", lean)

    def test_every_part_is_found_in_the_prompt(self):
        sys.path.insert(0, str(ROOT / "share"))
        import drop
        whole = self.prompt()
        for name in [*drop.PARAGRAPHS, *drop.PHRASES]:
            if name in ("progress", "interactive"):
                continue                       # interactive runs only
            self.assertNotEqual(drop.drop(whole, [name]), whole, name)

    def test_an_unknown_part_stops_the_launcher(self):
        proc = self.prompt("no-such-part", ok=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("no part named no-such-part", proc.stderr)


class TimeLeft(Done):
    """A headless run of its own that ends a session with more than two minutes and a tenth of its time left is
    resumed once with the time left; a worker is not, nor a run without a deadline, nor one near its end."""

    def test_resumed_once_with_the_time_left(self):
        proc, calls = self.launch("-p", "x", "--max-minutes", "30")
        self.assertEqual(len(calls), 2, proc.stderr)
        last = calls[1]
        self.assertEqual(last[last.index("--resume") + 1], calls[0][calls[0].index("--session-id") + 1])
        self.assertRegex(last[-1], r"^This session ended at \d\d:\d\d, (29|30) min before the run's deadline "
                                   r"\(.*\)\. The next reply without a tool call ends the run\.$")
        self.assertAlmostEqual(self.summary()["resumed_with_time_left_min"], 30, delta=1)
        prompt = calls[0][calls[0].index("--system-prompt") + 1]
        self.assertIn("When a headless run that no other run started ends a session with more than two minutes and a "
                      "tenth of its time left, the framework resumes that session once", prompt)

    def test_after_the_check_passes_and_the_check_runs_again_after(self):
        proc, calls = self.launch("-p", "x", "--max-minutes", "30", "--done", "true")
        self.assertEqual(len(calls), 2, proc.stderr)
        self.assertEqual(self.summary()["done"]["exits"], [0, 0])

    def test_not_without_a_deadline_near_it_or_in_a_worker_or_dropped(self):
        self.assertEqual(len(self.launch("-p", "x")[1]), 1)
        self.assertEqual(len(self.launch("-p", "x", "--max-minutes", "2")[1]), 1)
        self.assertEqual(len(self.launch("-p", "x", "--max-minutes", "30",
                                         env={"CLAUDE_FREEHAND_RUN_DIR": str(self.tmp)})[1]), 1)
        _, calls = self.launch("-p", "x", "--max-minutes", "30", env={"CLAUDE_FREEHAND_DROP": "time-left"})
        self.assertEqual(len(calls), 1)
        self.assertNotIn("resumes that session once", calls[0][calls[0].index("--system-prompt") + 1])
