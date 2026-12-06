"""Undo: what a turn changed comes back, nothing else is touched, and the project's repository is never written."""
import hashlib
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

    def hook(self, what, prompt="", cwd=None):
        event = {"cwd": str(cwd or self.p), "session_id": "s1", "prompt": prompt}
        out = subprocess.run([sys.executable, str(SNAPSHOT), what], input=json.dumps(event), env=self.env,
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)

    def undo(self, *args, cwd=None):
        return subprocess.run([sys.executable, str(SNAPSHOT), "undo", *args], cwd=cwd or self.p, env=self.env,
                              capture_output=True, text=True)

    def store(self, folder=None):
        folder = str(folder or self.p)
        name = f"{Path(folder).name}-{hashlib.sha256(folder.encode()).hexdigest()[:16]}"
        return self.tmp / "state" / "claude-freehand" / "snapshots" / name

    def store_git(self, *args):
        return subprocess.run(["git", f"--git-dir={self.store() / 'git'}", f"--work-tree={self.p}", *args], cwd=self.p,
                              capture_output=True, text=True, check=True).stdout

    def turn(self, change, prompt="turn"):
        self.hook("begin", prompt)
        change()
        self.hook("end")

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
        self.assertFalse((self.p / "big.bin").exists())
        self.assertEqual(sorted(self.git("status", "--short").split()), ["??", "untracked.txt"])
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

    def test_a_path_is_never_a_pattern(self):
        self.write(":memory:", "db")
        self.write("*.txt", "star")
        self.turn(lambda: [self.write(":memory:", "changed"), self.write("*.txt", "changed"), self.write("n.txt", "")])
        self.write("untracked.txt", "mine since")             # matches "*.txt" as a pattern, but the turn left it
        out = self.undo()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertEqual((self.p / ":memory:").read_text(), "db")
        self.assertEqual((self.p / "*.txt").read_text(), "star")
        self.assertFalse((self.p / "n.txt").exists())
        self.assertEqual((self.p / "untracked.txt").read_text(), "mine since")

    def test_when_git_cannot_restore_nothing_is_touched(self):
        self.turn(lambda: [self.write("a.txt", "two"), self.write("new.txt", "new")])
        blob = self.store_git("rev-parse", "HEAD~1:a.txt").strip()
        (self.store() / "git" / "objects" / blob[:2] / blob[2:]).unlink()
        out = self.undo()
        self.assertEqual(out.returncode, 1)
        self.assertEqual((self.p / "a.txt").read_text(), "two")
        self.assertEqual((self.p / "new.txt").read_text(), "new")
        self.assertNotIn("undone", self.undo("--list").stdout)

    def test_the_store_keeps_its_own_objects(self):
        self.write("staged.txt", "staged")
        self.git("add", "staged.txt")
        self.turn(lambda: self.write("staged.txt", "turn's"))
        self.git("reset", "-q")
        self.git("prune", "--expire=now")
        self.assertEqual(self.undo().returncode, 0)
        self.assertEqual((self.p / "staged.txt").read_text(), "staged")
        self.assertFalse((self.store() / "git" / "objects" / "info" / "alternates").exists())

    def borrowing_store(self):
        self.write("staged.txt", "staged")
        self.git("add", "staged.txt")
        objects = (self.p / ".git" / "objects").resolve()
        self.store().mkdir(parents=True)
        self.store_git("init", "-q")
        (self.store() / "git" / "objects" / "info" / "alternates").write_text(f"{objects}\n")
        self.store_git("add", "-A")
        self.store_git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "before")
        start = self.store_git("rev-parse", "HEAD").strip()
        (self.store() / "turns.json").write_text(json.dumps([{"session": "s1", "prompt": "old", "time": 1,
                                                                "start": start}]))

    def test_a_store_whose_borrowed_objects_are_gone_starts_again(self):
        self.borrowing_store()
        self.git("reset", "-q")
        self.git("prune", "--expire=now")
        self.turn(lambda: self.write("a.txt", "two"))
        self.assertNotIn("old", self.undo("--list").stdout)
        self.assertEqual(self.undo().returncode, 0)
        self.assertEqual((self.p / "a.txt").read_text(), "one")
        self.assertEqual((self.p / "staged.txt").read_text(), "staged")

    def test_a_store_that_borrows_objects_copies_them_in(self):
        self.borrowing_store()
        self.write("staged.txt", "turn's")
        self.hook("end")
        self.assertFalse((self.store() / "git" / "objects" / "info" / "alternates").exists())
        self.git("reset", "-q")
        self.git("prune", "--expire=now")
        out = self.undo()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertEqual((self.p / "staged.txt").read_text(), "staged")

    def test_an_interrupted_turn_ends_where_the_next_begins(self):
        self.hook("begin", "first")
        self.write("a.txt", "first")                          # Esc: no Stop hook
        self.turn(lambda: self.write("b.txt", "second"), "second")
        self.assertNotIn("running", self.undo("--list").stdout)
        self.assertEqual(self.undo().returncode, 0)
        self.assertEqual((self.p / "b.txt").read_text(), "keep")
        self.assertEqual((self.p / "a.txt").read_text(), "first")
        out = self.undo()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertEqual((self.p / "a.txt").read_text(), "one")

    def test_a_stale_lock_file_is_cleared(self):
        self.turn(lambda: None)
        (self.store() / "git" / "index.lock").write_text("")
        self.turn(lambda: self.write("a.txt", "two"))
        self.assertEqual(self.undo().returncode, 0)
        self.assertEqual((self.p / "a.txt").read_text(), "one")

    def test_a_session_in_a_subfolder_keeps_the_repository_s_ignores(self):
        self.write(".gitignore", "ignored\ndist/\n")
        self.write("sub/dist/old.js", "built before")
        (self.p / ".git" / "info" / "exclude").write_text("local.tmp\n")
        sub = self.p / "sub"
        self.hook("begin", "build", cwd=sub)
        self.write("sub/c.txt", "y")
        self.write("sub/dist/old.js", "built again")
        self.write("sub/dist/new.js", "built")
        self.write("sub/local.tmp", "scratch")
        self.hook("end", cwd=sub)
        out = self.undo(cwd=sub)
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertEqual((sub / "c.txt").read_text(), "x")
        self.assertEqual((sub / "dist/old.js").read_text(), "built again")
        self.assertTrue((sub / "dist/new.js").exists())
        self.assertTrue((sub / "local.tmp").exists())
        self.assertNotIn("dist", out.stdout)

    def test_only_folders_the_turn_made_are_removed(self):
        (self.p / "empty").mkdir()
        (self.p / "e1/e2").mkdir(parents=True)
        self.turn(lambda: [self.write("empty/new.txt", ""), self.write("e1/e2/new.txt", ""),
                           self.write("sub/new/x.txt", ""), self.write("made/deep/y.txt", "")])
        self.assertEqual(self.undo().returncode, 0)
        self.assertTrue((self.p / "empty").is_dir())
        self.assertTrue((self.p / "e1/e2").is_dir())
        self.assertFalse((self.p / "sub/new").exists())
        self.assertFalse((self.p / "made").exists())
        self.assertEqual(sorted(os.listdir(self.p / "sub")), ["c.txt"])

    def test_large_files_are_recorded(self):
        self.write("data.bin", "x" * 3_000_000)
        self.git("add", "data.bin")
        self.turn(lambda: [self.write("data.bin", "y" * 4_000_000), self.write("big.bin", "z" * 2_000_000)])
        self.assertEqual(self.undo().returncode, 0)
        self.assertEqual((self.p / "data.bin").read_text(), "x" * 3_000_000)
        self.assertFalse((self.p / "big.bin").exists())


if __name__ == "__main__":
    unittest.main()
