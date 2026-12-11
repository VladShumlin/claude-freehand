import json
import os
import shlex
import shutil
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

    def settings(self, *given):
        out = subprocess.run(["python3", str(CONTEXT), "settings", *given], cwd=self.tmp, env=self.env,
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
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
        self.assertNotIn(str(self.repo), text)                      # no folder's own path: the same in every worktree
        self.assertNotIn("a second one", text)
        # the project has skills of its own: yours by name, their descriptions in the files
        self.assertIn("In ~/.claude/skills/<name>/SKILL.md, by name (the description at the top of each file says "
                      "when it applies): notes\n", text)
        self.assertNotIn("Keep meeting notes", text)
        self.assertLess(text.index("- release:"), text.index(": notes\n"))      # the project's first
        self.env["CLAUDE_FREEHAND_USER_SKILLS"] = "full"
        self.assertIn("In ~/.claude/skills/<name>/SKILL.md:\n- notes: Keep meeting notes.", self.prompt())
        self.env["CLAUDE_FREEHAND_USER_SKILLS"] = "1"
        shutil.rmtree(self.repo / ".claude")
        shutil.rmtree(self.repo / ".agents")
        self.assertIn("- notes: Keep meeting notes.", self.prompt())                # none of its own: yours in full
        (two / "SKILL.md").write_text("---\nname: notes\ndescription: " + "word " * 200 + "\n---\n")
        self.assertIn("- notes: " + ("word " * 100)[:250] + "…\n", self.prompt())   # folded and cut at 250
        self.env["CLAUDE_FREEHAND_USER_SKILLS"] = "0"
        self.assertNotIn("notes", self.prompt())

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

    def test_claude_config_dir_is_where_your_settings_are(self):
        moved = self.tmp / "elsewhere"
        moved.mkdir()
        (moved / "settings.json").write_text(json.dumps({"permissions": {"deny": ["Bash(rm:*)"]}}))
        self.env["CLAUDE_CONFIG_DIR"] = str(moved)
        self.assertEqual(self.settings()["permissions"], {"deny": ["Bash(rm:*)"]})

    def test_settings_without_user_settings(self):
        s = self.settings()
        self.assertEqual(list(s), ["hooks"])
        self.assertEqual(sorted(s["hooks"]), ["PostToolUse", "Stop", "UserPromptSubmit"])
        self.assertIn("meter.py", s["hooks"]["PostToolUse"][0]["hooks"][0]["command"])
        self.assertIn("handoff-hook", s["hooks"]["Stop"][0]["hooks"][0]["command"])

    def test_given_settings_merged_over_yours(self):
        self.user_settings({"permissions": {"allow": ["Bash(pwd)"]}, "env": {"A": "1", "B": "1"}})
        (self.tmp / "s.json").write_text(json.dumps({"permissions": {"allow": ["Bash(ls)"]}, "env": {"B": "2"}}))
        s = self.settings("s.json", '{"env": {"C": "3"}, "hooks": {"Stop": [{"hooks": []}]}}')
        self.assertEqual(s["permissions"]["allow"], ["Bash(pwd)", "Bash(ls)"])     # lists joined
        self.assertEqual(s["env"], {"A": "1", "B": "2", "C": "3"})                 # later values win
        self.assertEqual(len(s["hooks"]["Stop"]), 3)                              # yours, then handoff and undo

    def test_user_settings_off(self):
        self.user_settings({"env": {"A": "1"}})
        (self.home / ".claude" / "CLAUDE.md").write_text("my rules")
        self.env["CLAUDE_FREEHAND_USER_SETTINGS"] = "0"
        self.assertNotIn("env", self.settings())
        self.assertNotIn("my rules", self.prompt())

    def test_regular_expression_matchers_see_bash(self):
        entries = [{"matcher": m, "hooks": []} for m in (".*", "Ba.h", "Edit", "(")]
        self.user_settings({"hooks": {"PreToolUse": entries}})
        matchers = [e["matcher"] for e in self.settings()["hooks"]["PreToolUse"][:4]]
        self.assertEqual(matchers, [".*|mcp__freehand__bash", "Ba.h|mcp__freehand__bash", "Edit", "("])

    def test_hook_commands_quoted(self):
        odd = self.tmp / "it's here"
        shutil.copytree(ROOT / "share", odd)
        out = subprocess.run(["python3", str(odd / "context.py"), "settings"], env=self.env, capture_output=True,
                             text=True, check=True)
        command = json.loads(out.stdout)["hooks"]["PostToolUse"][-1]["hooks"][0]["command"]
        python, *rest = shlex.split(command)                              # the Python that wrote the settings
        self.assertEqual(rest, [str((odd / "meter.py").resolve())])
        self.assertTrue(os.path.basename(python).startswith("python3"), python)

    def test_a_failing_section_leaves_the_others(self):
        (self.repo / "AGENTS.md").write_text("root rules")
        skills = self.repo / ".claude" / "skills"
        skills.mkdir(parents=True)
        os.chmod(skills, 0)
        try:
            self.assertIn("root rules", self.prompt())
        finally:
            os.chmod(skills, 0o700)
