import json
import subprocess

from support import ROOT, Sandbox

CONTEXT = ROOT / "share" / "context.py"


class Context(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "repo"
        (self.repo / "pkg" / "sub").mkdir(parents=True)
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)

    def prompt(self, cwd=None):
        out = subprocess.run(["python3", str(CONTEXT), "prompt"], cwd=cwd or self.repo, env=self.env,
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    def settings(self):
        out = subprocess.run(["python3", str(CONTEXT), "settings"], env=self.env, capture_output=True, text=True)
        return json.loads(out.stdout)

    def test_nothing_when_there_is_nothing(self):
        self.assertEqual(self.prompt().strip(), "")

    def test_agents_md_root_down_to_cwd_unless_claude_md_is_there(self):
        (self.repo / "AGENTS.md").write_text("root rules")
        (self.repo / "pkg" / "AGENTS.md").write_text("pkg rules")
        (self.repo / "pkg" / "CLAUDE.md").write_text("loaded by Claude Code itself")
        (self.repo / "pkg" / "sub" / "AGENTS.md").write_text("sub rules")
        text = self.prompt(cwd=self.repo / "pkg" / "sub")
        self.assertIn("root rules", text)
        self.assertNotIn("pkg rules", text)
        self.assertLess(text.index("root rules"), text.index("sub rules"))
        self.assertIn('<project_instructions path="', text)

    def test_user_instructions(self):
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "CLAUDE.md").write_text("my own rules")
        self.assertIn("<user_instructions", self.prompt())
        self.assertIn("my own rules", self.prompt())

    def test_launch_json_said_to_start_from_bash(self):
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude" / "launch.json").write_text('{"configurations": []}')
        text = self.prompt(cwd=self.repo / "pkg")
        self.assertIn("`../.claude/launch.json` lists the project's servers", text)
        self.assertIn("this session starts them with bash", text)
        self.assertNotIn(str(self.repo), text)

    def test_skills_listed_as_files(self):
        one = self.repo / ".claude" / "skills" / "release"
        two = self.home / ".claude" / "skills" / "notes"
        dup = self.repo / ".agents" / "skills" / "release"
        for d in (one, two, dup):
            d.mkdir(parents=True)
        (one / "SKILL.md").write_text("---\nname: release\ndescription: \"Cut a release.\"\n---\nSteps\n")
        (two / "SKILL.md").write_text("---\nname: notes\ndescription: >\n  Keep meeting\n  notes.\n---\n")
        (dup / "SKILL.md").write_text("---\nname: release\ndescription: a second one\n---\n")
        text = self.prompt()
        self.assertIn("<skills>", text)
        self.assertIn("In .claude/skills/<name>/SKILL.md:\n- release: Cut a release.\n", text)
        self.assertIn("In ~/.claude/skills/<name>/SKILL.md:\n- notes: ", text)
        self.assertNotIn(str(self.repo), text)                      # no folder's own path: the same in every worktree
        self.assertIn("- notes: Keep meeting notes.", text)
        self.assertNotIn("a second one", text)
        self.assertLess(text.index("- release:"), text.index("- notes:"))      # the project's first
        (two / "SKILL.md").write_text("---\nname: notes\ndescription: " + "word " * 200 + "\n---\n")
        self.assertIn("- notes: " + ("word " * 100)[:250] + "…\n", self.prompt())   # folded and cut at 250
        self.env["CLAUDE_FREEHAND_USER_SKILLS"] = "0"
        self.assertNotIn("- notes:", self.prompt())

    def test_settings_keep_your_rules_and_add_the_meter(self):
        self.user_settings({"permissions": {"deny": ["Bash(git push:*)"]}, "env": {"X": "1"},
                            "hooks": {"PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "command",
                                                                                      "command": "audit.sh"}]}]},
                            "enabledPlugins": {"p@m": True}, "model": "opus"})
        s = self.settings()
        self.assertEqual(s["permissions"], {"deny": ["Bash(git push:*)"]})
        self.assertEqual(s["env"], {"X": "1"})
        self.assertNotIn("enabledPlugins", s)
        commands = [h["command"] for e in s["hooks"]["PostToolUse"] for h in e["hooks"]]
        self.assertEqual(commands[0], "audit.sh")
        self.assertIn("meter.py", commands[1])
        self.assertEqual(s["hooks"]["PostToolUse"][0]["matcher"], "Bash|mcp__freehand__bash")   # yours see bash

    def test_settings_without_user_settings(self):
        s = self.settings()
        self.assertEqual(list(s), ["hooks"])
        self.assertEqual(sorted(s["hooks"]), ["PostToolUse", "PreToolUse", "Stop", "UserPromptSubmit"])
        self.assertIn("meter.py", s["hooks"]["PostToolUse"][0]["hooks"][0]["command"])
        self.assertIn("handoff-hook", s["hooks"]["Stop"][0]["hooks"][0]["command"])
