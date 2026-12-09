"""claude-freehand --history: the messages of earlier sessions in this repository, in any worktree of it, that hold
all the words, newest first, each with its file and line."""
import json
import os
import re
import subprocess

from support import ROOT, Sandbox

HISTORY = ROOT / "share" / "history.py"


def record(kind, content, at, cwd):
    return {"type": kind, "timestamp": at, "cwd": str(cwd), "message": {"role": kind, "content": content}}


class History(Sandbox):
    def git(self, *args):
        env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
        subprocess.run(["git", *args], env=env, check=True, capture_output=True)

    def setUp(self):
        super().setUp()
        self.repo, self.other = self.tmp / "repo", self.tmp / "repo-other"
        for r in (self.repo, self.other):
            r.mkdir()
            self.git("-C", str(r), "init", "-q", "-b", "main")
            self.git("-C", str(r), "commit", "-q", "--allow-empty", "-m", "start")
        self.wt = self.repo / ".claude" / "worktrees" / "a"
        self.git("-C", str(self.repo), "worktree", "add", "-q", "-b", "a", str(self.wt))
        self.projects = self.home / ".claude" / "projects"
        self.runs = self.home / ".local" / "state" / "claude-freehand" / "runs"
        self.env["XDG_STATE_HOME"] = str(self.home / ".local" / "state")

    def transcript(self, folder, name, records):
        d = self.projects / re.sub(r"[^A-Za-z0-9]", "-", str(folder))
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{name}.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in records))
        return path

    def search(self, *words, cwd=None, session=""):
        env = {**self.env, "CLAUDE_FREEHAND_SESSION": session}
        return subprocess.run(["python3", str(HISTORY), str(cwd or self.repo), *words], env=env, capture_output=True,
                              text=True, check=True).stdout

    def test_every_worktree_newest_first_with_file_and_line_and_not_another_repository(self):
        old = self.transcript(self.repo, "s1", [
            record("user", "Find how the provider writes amounts.", "2026-12-01T10:00:00Z", self.repo),
            record("assistant", [{"type": "text", "text": "The provider writes amounts in hundredths, KWD in "
                                                          "thousandths."}], "2026-12-01T10:01:00Z", self.repo)])
        self.transcript(self.wt, "s2", [
            record("assistant", [{"type": "tool_use", "id": "t", "name": "bash",
                                  "input": {"command": "grep -n THOUSANDTHS billing.py  # KWD amounts"}}],
                   "2026-12-02T10:00:00Z", self.wt),
            record("user", [{"type": "tool_result", "tool_use_id": "t",
                             "content": [{"type": "text", "text": "12: KWD = 'thousandths'"}]}],
                   "2026-12-02T10:00:01Z", self.wt)])
        self.transcript(self.other, "s3", [
            record("assistant", "KWD in thousandths here too", "2026-12-03T10:00:00Z", self.other)])
        out = self.search("kwd", "THOUSANDTHS")
        self.assertIn("3 message(s) of the 2 earlier session(s) in the repository of", out)
        whos = re.findall(r"· (\w+) · (\S+):(\d+)", out)
        self.assertEqual([w for w, _, _ in whos], ["output", "command", "assistant"])
        self.assertEqual(whos[2][1:], (str(old.resolve()), "2"))
        self.assertNotIn("here too", out)

    def test_a_gone_worktrees_run_log_counts_and_the_current_session_does_not(self):
        gone = self.repo / ".claude" / "worktrees" / "gone"
        t = self.tmp / "elsewhere" / "run1.jsonl"
        t.parent.mkdir()
        t.write_text(json.dumps(record("assistant", "the stored starts_at never decides", "2026-12-04T09:00:00Z",
                                       gone)) + "\n")
        log = self.runs / "run1"
        log.mkdir(parents=True)
        (log / "launch.json").write_text(json.dumps({"cwd": str(gone)}))
        (log / "transcript.jsonl").symlink_to(t)
        self.transcript(self.repo, "now", [record("user", "starts_at decides", "2026-12-05T09:00:00Z", self.repo)])
        out = self.search("starts_at", "decides", session="now")
        self.assertIn("1 message(s) of the 1 earlier session(s)", out)
        self.assertIn("the stored starts_at never decides", out)

    def test_a_fork_repeats_its_parents_messages_once(self):
        rec = record("assistant", "the merge joined both readings", "2026-12-04T09:00:00Z", self.repo)
        self.transcript(self.repo, "parent", [rec])
        self.transcript(self.repo, "fork", [rec])
        self.assertIn("1 message(s)", self.search("merge", "readings"))

    def test_nothing_found_says_so_and_more_than_twenty_are_counted(self):
        self.assertIn("no message of the 0 earlier session(s)", self.search("anything"))
        self.transcript(self.repo, "many", [record("assistant", f"note {i} on rounding", f"2026-12-04T09:{i:02d}:00Z",
                                                   self.repo) for i in range(25)])
        out = self.search("rounding")
        self.assertIn("25 message(s)", out)
        self.assertIn("5 more; more words narrow it.", out)
        self.assertIn("note 24 on rounding", out.split("\n\n")[1])

    def test_the_launcher_runs_it_and_the_prompt_says_it(self):
        self.link("claude-freehand")
        self.transcript(self.repo, "s1", [record("user", "a word to find", "2026-12-01T10:00:00Z", self.repo)])
        out = subprocess.run([str(self.bin / "claude-freehand"), "--history", "word", "find"], env=self.env,
                             cwd=self.repo, capture_output=True, text=True, check=True).stdout
        self.assertIn("1 message(s)", out)
        subprocess.run([str(self.bin / "claude-freehand"), "-p", "hi"], env=self.env, cwd=self.repo,
                       capture_output=True, check=True, stdin=subprocess.DEVNULL)
        (log,) = [d for d in self.runs.iterdir() if (d / "prompt.txt").exists()]
        self.assertIn("--history <words>` prints, newest first, the messages of the earlier sessions in this "
                      "repository and its worktrees that hold all the words, each with its file and line.",
                      (log / "prompt.txt").read_text().replace("\n", " "))
