"""The person's deny rules hold for commands run indirectly: a shell with a command string, eval, command
substitution, an interpreter's inline code, a heredoc; ordinary commands still run."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

from support import ROOT

sys.path.insert(0, str(ROOT / "share"))
import deny  # noqa: E402
import test_shell  # noqa: E402

RULES = ["Bash(rm:*)", "Bash(git push:*)", "Bash(curl *)"]
REFUSED = [
    "rm junk.txt", "ls; rm junk.txt", "echo hi && /bin/rm -f x", "bash -c 'rm junk.txt'", "sh -lc \"cd a; rm x\"",
    "eval 'rm x'", "eval rm x", "echo $(rm x)", "echo `rm x`", "FOO=1 rm x", "timeout 5 rm x", "sudo rm x",
    "env FOO=1 bash -c 'rm x'", "find . -name '*.o' | xargs rm", "zsh -c 'bash -c \"rm x\"'",
    "python3 -c \"import os; os.system('rm junk.txt')\"",
    "python3 -c \"import subprocess; subprocess.run(['rm', 'junk.txt'])\"",
    "node -e \"require('child_process').execSync('git push origin main')\"", "perl -e 'system(\"rm x\")'",
    "ruby -e 'system(\"curl https://x.example\")'", "bash <<'EOF'\nrm x\nEOF",
    "python3 - <<'EOF'\nimport os\nos.system('rm x')\nEOF", "git push", "curl https://x.example",
]
ALLOWED = [
    "ls -la", "git status && git log", "echo 'rm is a command'", "grep -rn rm src", "git commit -m 'rm old'",
    "cat > f.py <<'EOF'\nrm = 1\nEOF\npython3 f.py", "python3 -c 'print(1+1)'", "rmdir x", "make 2>&1 | tail -5",
    "git pushx", "echo a > out.txt; ls", "bash -c 'echo hi'", "python3 -c \"import os; os.system('ls')\"",
]


class Rules(unittest.TestCase):
    def test_refused_directly_and_indirectly(self):
        for command in REFUSED:
            with self.subTest(command=command):
                self.assertIsNotNone(deny.check(command, RULES))

    def test_ordinary_commands_run(self):
        for command in ALLOWED:
            with self.subTest(command=command):
                self.assertIsNone(deny.check(command, RULES))

    def test_rule_forms(self):
        self.assertTrue(deny.matches("Bash(npm run *)", "npm run build"))
        self.assertFalse(deny.matches("Bash(npm run *)", "npm test"))
        self.assertTrue(deny.matches("Bash(ls)", "ls"))
        self.assertFalse(deny.matches("Bash(ls)", "ls -la"))
        self.assertTrue(deny.matches("Bash", "anything"))

    def test_rules_from_the_folder_and_above_it_to_the_repository(self):
        repo = Path(tempfile.mkdtemp()).resolve()
        (repo / ".git").mkdir()
        (repo / ".claude").mkdir()
        (repo / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"deny": ["Bash(rm:*)"]}}))
        (repo / "sub" / ".claude").mkdir(parents=True)
        (repo / "sub" / ".claude" / "settings.local.json").write_text(
            json.dumps({"permissions": {"deny": ["Bash(git push:*)", "Read(./.env)"], "allow": ["Bash(ls)"]}}))
        self.assertEqual(sorted(deny.rules(str(repo / "sub"))), ["Bash(git push:*)", "Bash(rm:*)"])


class InTheShell(unittest.TestCase):
    setUp, serve = test_shell.Shell.setUp, test_shell.Shell.serve

    def test_refused_naming_the_rule_and_nothing_runs(self):
        (self.tmp / ".git").mkdir()
        (self.tmp / ".claude").mkdir()
        (self.tmp / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"deny": ["Bash(rm:*)"]}}))
        (self.tmp / "junk.txt").write_text("old\n")
        inline, plain = self.serve({"command": "python3 -c \"import os; os.system('rm junk.txt')\""},
                                   {"command": "cat junk.txt"}, env={"CLAUDE_FREEHAND_LOG_DIR": str(self.tmp)})
        self.assertTrue(inline[0]["text"].startswith("Permission for this action was denied. Reason: the deny rule "
                                                     "Bash(rm:*) matches `rm junk.txt`, run inside python3 -c."),
                        inline[0]["text"])
        self.assertTrue((self.tmp / "junk.txt").exists())
        self.assertEqual(plain[0]["text"], "old\n[exit 0]")
        refused = [json.loads(x) for x in (self.tmp / "commands.log").read_text().splitlines()]
        self.assertTrue(any("Bash(rm:*)" in (r.get("refused") or "") for r in refused))
        import summary
        record = {"type": "user", "message": {"content": [{"type": "tool_result", "content": inline}]}}
        self.assertEqual(summary.refusals(record),
                         ["the deny rule Bash(rm:*) matches `rm junk.txt`, run inside python3 -c"])


if __name__ == "__main__":
    unittest.main()
