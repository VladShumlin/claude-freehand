"""The meter on a large repository: many worktrees, many runs' logs; what it adds to each turn."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

from support import ROOT

sys.path.insert(0, str(ROOT / "share"))
import family  # noqa: E402

WORKTREES, ENDED, LIVE = 120, 300, 6


def run(*args, cwd):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


class Scale(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        repo = cls.repo = cls.tmp / "repo"
        repo.mkdir()
        run("git", "init", "-q", cwd=repo)
        run("git", "config", "user.email", "t@t", cwd=repo)
        run("git", "config", "user.name", "t", cwd=repo)
        (repo / "src").mkdir()
        for i in range(200):
            (repo / "src" / f"module{i}.py").write_text(f"import ledger\n\ndef f{i}():\n    return {i}\n")
        (repo / "src" / "ledger.py").write_text("def post():\n    pass\n")
        run("git", "add", "-A", cwd=repo)
        run("git", "commit", "-qm", "start", cwd=repo)
        for i in range(WORKTREES):
            run("git", "worktree", "add", "-q", "-b", f"wt{i}", str(cls.tmp / f"wt{i}"), cwd=repo)
        cls.runs = cls.tmp / "runs"
        for i in range(ENDED + LIVE):
            log = cls.runs / f"run{i}"
            log.mkdir(parents=True)
            rd = cls.tmp / f"rd{i}"
            rd.mkdir()
            where = cls.tmp / f"wt{i % WORKTREES}"
            (log / "launch.json").write_text(json.dumps({"run_dir": str(rd), "cwd": str(where), "args": ["-p", f"t{i}"],
                                                         "env": {"CLAUDE_FREEHAND_LAUNCHER_PID": str(os.getpid())}}))
            if i < ENDED:
                (log / "summary.json").write_text("{}")
            else:
                (where / "src" / "ledger.py").write_text("def post():\n    return 1\n")
        cls.me = cls.tmp / "me"
        cls.me.mkdir()
        (cls.me / "started").write_text(str(time.time() - 60))
        (cls.me / "start-head").write_text(subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, text=True,
                                                          capture_output=True).stdout)
        cls.env = unittest.mock.patch.dict(os.environ, {"CLAUDE_FREEHAND_LOG_DIR": str(cls.runs / "mine")})
        cls.env.start()

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()

    def test_a_turn_costs_little_time_and_few_words(self):
        (self.repo / "src" / "ledger.py").write_text("def post(refund, ledger, currency):\n    return refund\n")
        began = time.monotonic()
        parts = family.shared(str(self.me), str(self.repo), now=time.time())
        shared_s = time.monotonic() - began
        chars = sum(len(p) for p in parts)
        print(f"\n{WORKTREES} worktrees, {ENDED + LIVE} runs ({LIVE} live): shared "
              f"{shared_s:.2f}s; {chars} characters")
        self.assertTrue(any("another run" in p and "ledger.py, changed here too" in p for p in parts), parts)
        self.assertLess(shared_s, 1.5)
        self.assertLess(chars, 600)


if __name__ == "__main__":
    unittest.main()
