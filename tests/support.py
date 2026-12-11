"""Shared test scaffolding: a fake `claude` on PATH that records how it was called, and an isolated HOME."""
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

STUB = r'''#!/usr/bin/env python3
import json, os, sys
stdin = "" if sys.stdin.isatty() else sys.stdin.read()
keep = {k: v for k, v in os.environ.items()
        if k.startswith(("CLAUDE_CODE_", "DISABLE_", "CLAUDE_FREEHAND_", "BASH_", "MCP_TOOL_"))}
with open(os.environ["STUB_LOG"], "w") as f:
    json.dump({"argv": sys.argv[1:], "env": keep, "stdin": stdin}, f)
sys.stdout.write(os.environ.get("STUB_REPLY", ""))
'''


class Sandbox(unittest.TestCase):
    """Each test gets a temp HOME, a bin directory first on PATH holding the fake claude, and helpers to read it."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "home"
        self.bin = self.tmp / "bin"
        self.home.mkdir()
        self.bin.mkdir()
        self.log = self.tmp / "claude-call.json"
        self.write_exe("claude", STUB)
        (self.bin / "python3").symlink_to(sys.executable)              # the runs' Python is the one running the tests
        self.env = {"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin", "STUB_LOG": str(self.log),
                    "TMPDIR": str(self.tmp)}

    def tearDown(self):
        for folder in self.tmp.glob("claude-freehand-share.*"):        # a run's read-only copy of share/
            for path in [folder, *folder.rglob("*")]:
                path.chmod(path.stat().st_mode | stat.S_IWUSR)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_exe(self, name, text):
        path = self.bin / name
        path.write_text(text)
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return path

    def link(self, name):
        """Put one of the repository's commands on the sandbox PATH as a symlink, as install.sh does."""
        if not (self.bin / name).is_symlink():
            os.symlink(ROOT / "bin" / name, self.bin / name)

    def call(self):
        return json.loads(self.log.read_text())

    def user_settings(self, data):
        (self.home / ".claude").mkdir(exist_ok=True)
        (self.home / ".claude" / "settings.json").write_text(json.dumps(data))
