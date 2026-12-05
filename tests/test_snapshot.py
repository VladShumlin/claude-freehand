"""Undo: what a turn changed comes back, nothing else is touched, and the project's repository is never written."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from support import ROOT

SNAPSHOT = ROOT / "share" / "snapshot.py"


class Undo(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.p = self.tmp / "p"
        self.p.mkdir()
        self.env = {**os.environ, "XDG_STATE_HOME": str(self.tmp / "state")}
        self.git("init", "-q")
        self.write("a.txt", "one")
        self.write("b.txt", "keep")
        self.write("sub/c.txt", "x")
        self.write(".gitignore", "ignored\n")
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "start")
        self.write("untracked.txt", "was here")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.p, capture_output=True, text=True, check=True).stdout

    def write(self, path, text):
        (self.p / path).parent.mkdir(parents=True, exist_ok=True)
        (self.p / path).write_text(text)

    def hook(self, what, prompt=""):
        event = {"cwd": str(self.p), "session_id": "s1", "prompt": prompt}
        out = subprocess.run([sys.executable, str(SNAPSHOT), what], input=json.dumps(event), env=self.env,
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)

    def undo(self, *args):
        return subprocess.run([sys.executable, str(SNAPSHOT), "undo", *args], cwd=self.p, env=self.env,
                              capture_output=True, text=True)

    def test_a_turn_is_put_back(self):
        self.hook("begin", "change things")
        self.write("a.txt", "two")
        (self.p / "b.txt").unlink()
        shutil.rmtree(self.p / "sub")
        self.write("deep/er/new.txt", "new")
        self.write("ignored", "made by a build")
        self.write("big.bin", "x" * (1024 * 1024 + 1))
        self.hook("end")
        out = self.undo()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertEqual((self.p / "a.txt").read_text(), "one")
        self.assertEqual((self.p / "b.txt").read_text(), "keep")
        self.assertEqual((self.p / "sub/c.txt").read_text(), "x")
        self.assertFalse((self.p / "deep").exists())
        self.assertTrue((self.p / "ignored").exists())                 # the project ignores it: not ours to touch
        self.assertEqual((self.p / "untracked.txt").read_text(), "was here")
        self.assertEqual(self.git("rev-list", "--count", "HEAD").strip(), "1")
        self.assertEqual(sorted(self.git("status", "--short").split()), ["??", "??", "big.bin", "untracked.txt"])
        self.assertIn("already undone", self.undo().stdout)

    def test_a_file_changed_after_the_turn_is_kept(self):
        self.hook("begin", "turn")
        self.write("a.txt", "turn's")
        self.hook("end")
        self.write("a.txt", "mine")
        out = self.undo()
        self.assertEqual(out.returncode, 1)
        self.assertIn("a.txt", out.stdout)
        self.assertEqual((self.p / "a.txt").read_text(), "mine")

    def test_a_turn_still_running_is_not_undone(self):
        self.hook("begin", "turn")
        self.write("a.txt", "half done")
        self.assertIn("has not ended", self.undo().stdout)
        self.assertIn("running", self.undo("--list").stdout)

    def test_the_home_folder_is_left_alone(self):
        env = {**self.env, "HOME": str(self.p)}
        event = {"cwd": str(self.p), "session_id": "s1", "prompt": "x"}
        subprocess.run([sys.executable, str(SNAPSHOT), "begin"], input=json.dumps(event), env=env, text=True,
                       check=True)
        self.assertFalse((self.tmp / "state").exists())


if __name__ == "__main__":
    unittest.main()
