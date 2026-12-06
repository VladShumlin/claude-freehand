"""Your Bash(...) rules for the bash tool: ask wins over allow, allow needs every part, deny only withholds allow."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from support import ROOT

PERMITS = ROOT / "share" / "permits.py"


class Permits(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.home = self.tmp / "home"
        (self.home / ".claude").mkdir(parents=True)
        (self.home / ".claude" / "settings.json").write_text(json.dumps(
            {"permissions": {"deny": ["Bash(git push:*)"],
                             "allow": ["Bash(npm test:*)", "Bash(ls)", "Bash(git:*)", "Read"]}}))
        (self.tmp / ".claude").mkdir()
        (self.tmp / ".claude" / "settings.json").write_text(json.dumps(
            {"permissions": {"deny": ["Bash(rm:*)"], "ask": ["Bash(npm publish *)", "Bash(rm -rf:*)"]}}))

    def decide(self, command):
        event = {"cwd": str(self.tmp), "tool_name": "mcp__freehand__bash", "tool_input": {"command": command}}
        out = subprocess.run([sys.executable, str(PERMITS)], input=json.dumps(event), capture_output=True, text=True,
                             env={**os.environ, "HOME": str(self.home)}, check=True).stdout
        return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out.strip() else None

    def test_rules_from_your_settings_and_the_folders(self):
        self.assertEqual(self.decide("npm publish --tag next"), "ask")
        self.assertEqual(self.decide("cd x && rm -rf a"), "ask")
        self.assertEqual(self.decide("echo $(rm -rf a)"), "ask")
        self.assertEqual(self.decide("npm test 2>&1 && ls"), "allow")

    def test_deny_rules_are_left_to_claude_code(self):
        self.assertIsNone(self.decide("echo hi; git push origin main"))
        self.assertIsNone(self.decide("cd x && rm -f a"))
        self.assertIsNone(self.decide("git push origin main"))             # Bash(git:*) does not let it through
        self.assertEqual(self.decide("git status"), "allow")

    def test_the_rest_is_left_to_claude_code(self):
        self.assertIsNone(self.decide("npm test; curl example.com"))      # one part not allowed
        self.assertIsNone(self.decide("npm test $(cat x)"))                # a command inside another
        self.assertIsNone(self.decide("npm test <(curl example.com)"))     # process substitution, too
        self.assertEqual(self.decide("ls >(rm -rf a)"), "ask")             # and its inside meets the ask rules
        self.assertIsNone(self.decide("lsof"))
        self.assertIsNone(self.decide("echo rm"))


if __name__ == "__main__":
    unittest.main()
