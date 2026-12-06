"""The evals' footprint: what they remove, what they leave alone, and how a project's worktrees are made and
compared."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from support import ROOT

sys.path.insert(0, str(ROOT / "evals"))
import cleanup   # noqa: E402
import project   # noqa: E402

SID = "11111111-2222-3333-4444-555555555555"
OTHER = "99999999-8888-7777-6666-555555555555"


class Footprint(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.saved = cleanup.CLAUDE, cleanup.PROJECTS, cleanup.REGISTRY, cleanup.SCRATCH, cleanup.SNAPSHOTS
        cleanup.SNAPSHOTS = self.tmp / "snapshots"
        cleanup.CLAUDE = self.tmp / "claude"
        cleanup.PROJECTS = cleanup.CLAUDE / "projects"
        cleanup.REGISTRY = self.tmp / "registry"
        cleanup.SCRATCH = self.tmp / "scratch"
        for d in (cleanup.PROJECTS, cleanup.CLAUDE / "session-env", cleanup.SCRATCH):
            d.mkdir(parents=True)

    def tearDown(self):
        cleanup.CLAUDE, cleanup.PROJECTS, cleanup.REGISTRY, cleanup.SCRATCH, cleanup.SNAPSHOTS = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_undo_stores_of_its_folders_go(self):
        root = self.tmp / "cf-eval-y"
        (root / "work").mkdir(parents=True)
        for name, folder in (("mine", root / "work"), ("theirs", self.tmp / "project")):
            (cleanup.SNAPSHOTS / name).mkdir(parents=True)
            (cleanup.SNAPSHOTS / name / "folder").write_text(f"{folder}\n")
        run = cleanup.Run(root).register()
        run.discard()
        self.assertEqual(sorted(p.name for p in cleanup.SNAPSHOTS.iterdir()), ["theirs"])

    def test_a_server_left_running_in_its_folder_is_stopped(self):
        root, other = self.tmp / "cf-eval-z", self.tmp / "elsewhere"
        for d in (root / "work", other):
            d.mkdir(parents=True)
        left = subprocess.Popen(["sleep", "60"], cwd=root / "work", start_new_session=True)
        kept = subprocess.Popen(["sleep", "60"], cwd=other, start_new_session=True)
        try:
            cleanup.Run(root).register().discard()
            self.assertIsNotNone(left.wait(timeout=5))
            self.assertIsNone(kept.poll())
        finally:
            for p in (left, kept):
                p.kill()
                p.wait()

    def test_removes_its_own_and_nothing_else(self):
        root = self.tmp / "cf-eval-x"
        (root / "work").mkdir(parents=True)
        mine = cleanup.PROJECTS / cleanup.encoded(root / "work")
        theirs = cleanup.PROJECTS / "-Users-someone-project"
        for d in (mine, theirs, cleanup.CLAUDE / "session-env" / SID, cleanup.CLAUDE / "session-env" / OTHER,
                  cleanup.SCRATCH / cleanup.encoded(root / "work")):
            d.mkdir(parents=True)
        (mine / f"{SID}.jsonl").write_text("{}")
        (theirs / f"{OTHER}.jsonl").write_text("{}")
        (cleanup.SCRATCH / f"cache-break-state-{SID}.json").write_text("{}")
        run = cleanup.Run(root).register()
        run.saw([{"type": "system", "subtype": "init", "session_id": SID}, {"session_id": "not-a-session"}])
        self.assertEqual(len(run.discard()), 5)
        self.assertFalse(root.exists() or mine.exists() or (cleanup.CLAUDE / "session-env" / SID).exists())
        self.assertTrue(theirs.exists() and (cleanup.CLAUDE / "session-env" / OTHER).exists())
        self.assertEqual(list(cleanup.REGISTRY.glob("*")), [])           # the registration goes too

    def test_a_killed_run_is_swept(self):
        root = self.tmp / "cf-project-y"
        root.mkdir()
        cleanup.Run(root).register()
        entry = next(cleanup.REGISTRY.glob("*.json"))
        entry.write_text(entry.read_text().replace(f'"pid": {os.getpid()}', '"pid": 999999'))   # a process gone
        self.assertIn(root, cleanup.sweep(really=False))
        self.assertTrue(root.exists())                                    # a dry run removes nothing
        cleanup.sweep(really=True)
        self.assertFalse(root.exists())

    def test_short_temp_folders_go_with_the_run(self):
        run = cleanup.Run(self.tmp / "cf-project-w").register()
        short = run.folder("cfp-test-")
        self.assertLess(len(str(short)), 30)                              # room for a tool's Unix socket
        (short / "tsx.pipe").write_text("")
        entry = next(cleanup.REGISTRY.glob("*.json"))
        entry.write_text(entry.read_text().replace(f'"pid": {os.getpid()}', '"pid": 999999'))
        self.assertIn(short, cleanup.sweep(really=False))                 # a killed run's short folder is found
        run.discard()
        self.assertFalse(short.exists())

    def test_a_running_eval_is_not_swept(self):
        root = self.tmp / "cf-project-z"
        root.mkdir()
        cleanup.Run(root).register()
        self.assertNotIn(root, cleanup.sweep(really=False))

    def test_the_transcripts_of_a_running_eval_are_not_swept(self):
        live = Path(tempfile.mkdtemp(prefix="cf-bench-live-"))
        try:
            cleanup.Run(live).register()                                   # this process: running
            mine = cleanup.PROJECTS / cleanup.encoded(live / "work")
            gone = cleanup.PROJECTS / cleanup.encoded(Path(tempfile.gettempdir()) / "cf-bench-gone-x" / "work")
            for d in (mine, gone):
                d.mkdir()
                (d / f"{SID}.jsonl").write_text("{}")
            found = cleanup.sweep(really=False)
            self.assertIn(gone, found)
            self.assertNotIn(mine, found)
        finally:
            shutil.rmtree(live, ignore_errors=True)

    def test_the_launchers_read_only_folder_goes(self):
        root = self.tmp / "cf-bench-r"
        share = root / "tmp" / "claude-freehand-share.abc123"
        (share / "sub").mkdir(parents=True)
        (share / "sub" / "shell.py").write_text("x")
        (root / "tmp" / "claude-freehand.def456").mkdir()
        subprocess.run(["chmod", "-R", "a-w", str(share)], check=True)
        cleanup.Run(root).register().discard()
        self.assertFalse(root.exists())


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


class Worktrees(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.saved = cleanup.REGISTRY
        cleanup.REGISTRY = self.tmp / "registry"
        self.repo = self.tmp / "app"
        (self.repo / "src").mkdir(parents=True)
        (self.repo / "src" / "main.py").write_text("print(1)\n")
        (self.repo / ".gitignore").write_text("deps/\n")
        (self.repo / "deps").mkdir()
        (self.repo / "deps" / "lib.py").write_text("x = 1\n")
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude" / "settings.json").write_text('{"worktree": {"symlinkDirectories": ["deps"]}}')
        git(self.tmp, "init", "-q", str(self.repo))
        git(self.repo, "add", ".")
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "first")
        (self.repo / "src" / "main.py").write_text("print('not committed')\n")
        self.run_ = cleanup.Run(self.tmp / "cf-project-app").register()

    def tearDown(self):
        cleanup.REGISTRY = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make(self, name="w"):
        w = self.run_.worktree(self.repo, self.run_.root / name / "app")
        project.link_declared(self.repo, w)
        return w

    def test_at_head_with_what_the_project_shares(self):
        w = self.make()
        self.assertEqual((w / "src" / "main.py").read_text(), "print(1)\n")    # the commit, not the working copy
        self.assertTrue((w / "deps").is_symlink())
        self.assertEqual(project.shared_with(w, self.repo), {"deps"})

    def test_removed_with_the_run_and_what_it_links_to_is_kept(self):
        w = self.make()
        self.run_.discard()
        self.assertFalse(w.exists())
        self.assertEqual(cleanup.listed(self.repo), {self.repo})               # git forgot it too
        self.assertEqual((self.repo / "deps" / "lib.py").read_text(), "x = 1\n")

    def test_a_branch_the_agent_made_goes_and_one_it_found_stays(self):
        git(self.repo, "branch", "theirs")
        w = self.make()
        git(w, "checkout", "-q", "-b", "agent-branch")                            # lands in the shared .git
        other = self.make("v")
        git(other, "checkout", "-q", "theirs")
        self.run_.discard()
        left = cleanup.branches(self.repo)
        self.assertIn("theirs", left)
        self.assertNotIn("agent-branch", left)

    def test_a_killed_run_is_swept(self):
        w = self.make()
        entry = next(cleanup.REGISTRY.glob("*.json"))
        entry.write_text(entry.read_text().replace(f'"pid": {os.getpid()}', '"pid": 999999'))
        self.assertIn(w, cleanup.sweep(really=False))
        cleanup.sweep(really=True)
        self.assertEqual(cleanup.listed(self.repo), {self.repo})

    def test_any_change_to_the_project_is_found(self):
        before = project.snapshot(self.repo, set())
        w = self.make()
        (self.repo / "deps" / "cache.bin").write_text("a tool's cache")       # in a shared folder: not counted
        self.assertEqual(project.differences(before, project.snapshot(self.repo, set()), {"deps"}), [])
        git(w, "branch", "agent-branch")                                       # a ref lands in the shared .git
        (self.repo / "new.txt").write_text("x")
        found = project.differences(before, project.snapshot(self.repo, set()), {"deps"})
        self.assertIn("refs changed", found)
        self.assertIn("created new.txt", found)


if __name__ == "__main__":
    unittest.main()
