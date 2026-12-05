import json
import os
import subprocess
import time
from pathlib import Path

from support import ROOT, Sandbox


class Launcher(Sandbox):
    def run_launcher(self, *args, cwd=None, env=None):
        self.link("claude-freehand")
        proc = subprocess.run([str(self.bin / "claude-freehand"), *args], env={**self.env, **(env or {})},
                              cwd=cwd or self.tmp,
                              capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        argv = self.call()["argv"]
        return argv, argv[argv.index("--system-prompt") + 1]

    def test_one_tool_and_nothing_preloaded(self):
        argv, prompt = self.run_launcher("-p", "task")
        self.assertEqual(argv[argv.index("--tools") + 1], "")               # none of Claude Code's own
        server = json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"]["freehand"]
        self.assertEqual(server["args"][1], str(self.tmp.resolve()))
        self.assertEqual(Path(server["args"][0]).name, "shell.py")
        self.assertIn("\nTool: bash. ", prompt)
        self.assertIn("--strict-mcp-config", argv)
        self.assertNotIn("--disable-slash-commands", argv)      # it would take /model, /compact and /clear away
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "project,local")
        env = self.call()["env"]
        for var in ("DISABLE_AUTO_COMPACT", "CLAUDE_CODE_DISABLE_AUTO_MEMORY", "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS",
                    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"):
            self.assertEqual(env.get(var), "1", var)

    def test_claude_codes_tools_are_refused(self):
        self.link("claude-freehand")
        proc = subprocess.run([str(self.bin / "claude-freehand"), "--tools", "Bash", "-p", "task"], env=self.env,
                              cwd=self.tmp, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(proc.returncode, 2)
        self.assertFalse(self.log.exists(), "claude must not start")

    def test_prompt_is_the_runtime_description(self):
        _, prompt = self.run_launcher("-p", "task")
        self.assertTrue(prompt.startswith((ROOT / "share" / "prompt.md").read_text().strip()[:80]))
        here = str(self.tmp.resolve()).replace("/private", "")
        # the same prompt in every folder: read from the cache
        self.assertNotIn(here, prompt.replace("/private", ""))

    def test_says_sessions_can_be_started_from_bash(self):
        _, prompt = self.run_launcher("-p", "task")
        self.assertIn('`claude-freehand -p "<brief>"` starts a session like this one', prompt)
        self.assertIn("Calls made in one reply run at the same time.", prompt)
        self.assertIn("their cost at API prices", prompt)

    def test_interactive_note_only_when_interactive(self):
        _, headless = self.run_launcher("-p", "task")
        _, interactive = self.run_launcher()
        self.assertNotIn("interactive session", headless)
        self.assertIn("interactive session", interactive)

    def pinned(self, argv):
        """The run's own copy of share/, which its hooks and its bash use."""
        return Path(json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"]["freehand"]["args"][0]).parent

    def test_hooks_run_from_a_read_only_copy_apart_from_the_run_folder(self):
        self.write_exe("claude", PINNED)
        argv, _ = self.run_launcher("-p", "task")
        seen = self.call()["pinned"]
        settings = json.loads(argv[argv.index("--settings") + 1])
        command = settings["hooks"]["PostToolUse"][-1]["hooks"][0]["command"]
        self.assertIn(str(self.pinned(argv).resolve() / "meter.py"), command)
        self.assertEqual(seen["meter"], (ROOT / "share" / "meter.py").read_text())
        self.assertEqual((seen["writable"], seen["inside_run_dir"], seen["others"]), (False, False, 0))
        self.assertFalse(self.pinned(argv).exists() or Path(seen["run_dir"]).exists())       # both go at the end

    def test_undo_hooks_around_each_turn(self):
        argv, _ = self.run_launcher("-p", "task")
        hooks = json.loads(argv[argv.index("--settings") + 1])["hooks"]
        snapshot = str(self.pinned(argv).resolve() / "snapshot.py")
        self.assertTrue(hooks["UserPromptSubmit"][-1]["hooks"][0]["command"].endswith(f"'{snapshot}' begin"))
        self.assertTrue(hooks["Stop"][-1]["hooks"][0]["command"].endswith(f"'{snapshot}' end"))

    def test_undo_command(self):
        self.link("claude-freehand")
        proc = subprocess.run([str(self.bin / "claude-freehand"), "undo"], env=self.env, cwd=self.tmp,
                              capture_output=True, text=True)
        self.assertEqual((proc.returncode, proc.stdout.strip()), (1, "Nothing to undo in this folder."))

    def test_the_model_sets_the_time_up_to_a_day(self):
        self.run_launcher("-p", "task")
        env = self.call()["env"]
        self.assertEqual(env["MCP_TOOL_TIMEOUT"], "90000000")
        self.run_launcher("-p", "task", env={"MCP_TOOL_TIMEOUT": "600000"})
        self.assertEqual(self.call()["env"]["MCP_TOOL_TIMEOUT"], "600000")

    def test_progress_updates_only_when_interactive(self):
        _, headless = self.run_launcher("-p", "task")
        self.assertEqual(self.call()["env"]["CLAUDE_FREEHAND_PROGRESS"], "0")
        _, interactive = self.run_launcher()
        self.assertEqual(self.call()["env"]["CLAUDE_FREEHAND_PROGRESS"], "1")
        _, off = self.run_launcher(env={"CLAUDE_FREEHAND_PROGRESS": "0"})
        self.assertNotIn("not your thinking", headless + off)
        self.assertIn("not your thinking", interactive)

    def test_defaults_and_user_overrides(self):
        self.user_settings({"model": "opus"})
        argv, _ = self.run_launcher("-p", "task")
        self.assertEqual(argv[argv.index("--model") + 1], "opus")
        self.assertEqual(argv[argv.index("--effort") + 1], "high")
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "auto")
        argv, _ = self.run_launcher("-p", "task", "--model", "claude-fable-5-2", "--effort", "low",
                                    "--permission-mode", "manual")
        self.assertEqual(argv[argv.index("--model") + 1], "claude-fable-5-2")
        self.assertEqual(argv.count("--model"), 1)
        self.assertEqual(argv.count("--effort"), 1)
        self.assertEqual(argv.count("--permission-mode"), 1)

    def test_mcp_servers_listed_only_when_set_up(self):
        _, none = self.run_launcher("-p", "task")
        self.assertNotIn("<mcp_servers>", none)
        (self.home / ".claude.json").write_text(json.dumps({"mcpServers": {"docs": {"url": "https://x"},
                                                                            "files": {"command": "files-mcp"}}}))
        _, listed = self.run_launcher("-p", "task")
        self.assertIn("`claude-freehand mcp tools '<server>'` lists a server's tools", listed)
        self.assertIn("- docs\n- files", listed)

    def test_instructions_and_skills_reach_the_prompt(self):
        (self.tmp / "AGENTS.md").write_text("The codeword is PELICAN.")
        skill = self.tmp / ".claude" / "skills" / "release"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: release\ndescription: Cut a release.\n---\n")
        _, prompt = self.run_launcher("-p", "task")
        self.assertIn("PELICAN", prompt)
        self.assertIn("- release: Cut a release.", prompt)

    def test_session_id_and_transcript_path(self):
        argv, prompt = self.run_launcher("-p", "task")
        sid = argv[argv.index("--session-id") + 1]
        self.assertIn("~/.claude/projects/*/$CLAUDE_FREEHAND_SESSION.jsonl", prompt)
        self.assertEqual(self.call()["env"]["CLAUDE_FREEHAND_SESSION"], sid)
        self.assertNotIn(sid, prompt)       # the same prompt for every session, so it is read from the cache
        _, again = self.run_launcher("-p", "task")
        self.assertEqual(prompt, again)

    def test_resuming_keeps_its_own_session(self):
        for flag in (["-c"], ["--resume", "abc"], ["--session-id", "x"]):
            argv, prompt = self.run_launcher("-p", "task", *flag)
            self.assertEqual(argv.count("--session-id"), 1 if "--session-id" in flag else 0, flag)
            self.assertNotIn("Your conversation is recorded", prompt)

    def test_run_log(self):
        argv, prompt = self.run_launcher("-p", "task")
        sid = argv[argv.index("--session-id") + 1]
        log = self.home / ".local" / "state" / "claude-freehand" / "runs" / sid
        self.assertEqual((log / "prompt.txt").read_text().strip(), prompt.strip())
        summary = json.loads((log / "summary.json").read_text())
        self.assertEqual((summary["exit"], summary["sessions"][0]["id"]), (0, sid))
        self.assertIn("commands.log a line per command", prompt)
        self.assertIn("meter.py", (log / "settings.json").read_text())
        launch = json.loads((log / "launch.json").read_text())
        self.assertEqual(launch["session_id"], sid)
        self.assertEqual(launch["args"], ["-p", "task"])
        self.assertEqual(launch["env"]["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"], "1")
        self.assertIn("This run's log is in $CLAUDE_FREEHAND_LOG_DIR:", prompt)
        self.assertEqual(self.call()["env"]["CLAUDE_FREEHAND_LOG_DIR"], str(log))

    def test_run_log_off(self):
        argv, prompt = self.run_launcher("-p", "task", env={"CLAUDE_FREEHAND_LOG": "0"})
        self.assertNotIn("run's log", prompt)
        self.assertFalse((self.home / ".local" / "state" / "claude-freehand" / "runs").exists())

    def test_logs_older_than_30_days_go(self):
        runs = self.home / ".local" / "state" / "claude-freehand" / "runs"
        for name, days in (("old", 40), ("recent", 2)):
            (runs / name).mkdir(parents=True)
            when = time.time() - days * 86400
            os.utime(runs / name, (when, when))
        self.run_launcher("-p", "task")
        self.assertFalse((runs / "old").exists())
        self.assertTrue((runs / "recent").exists())

    def test_summary_when_stopped_by_a_signal(self):
        self.write_exe("claude", "#!/bin/sh\nsleep 3\n")
        self.link("claude-freehand")
        proc = subprocess.Popen([str(self.bin / "claude-freehand"), "-p", "task"], env=self.env, cwd=self.tmp,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.5)
        proc.terminate()
        proc.wait(timeout=10)
        [summary] = (self.home / ".local" / "state" / "claude-freehand" / "runs").glob("*/summary.json")
        self.assertEqual(json.loads(summary.read_text())["exit"], "stopped by a signal")
        self.assertEqual(len(list(self.tmp.glob("claude-freehand-share.*"))), 1)    # kept for a claude still running

    def test_opus_or_stronger_only(self):
        self.link("claude-freehand")
        for args in (["--model", "sonnet"], ["--model=claude-haiku-5-5"], ["--model", "Sonnet[1m]"]):
            proc = subprocess.run([str(self.bin / "claude-freehand"), "-p", "task", *args], env=self.env,
                                  cwd=self.tmp, capture_output=True, text=True, stdin=subprocess.DEVNULL)
            self.assertEqual(proc.returncode, 2, args)
            self.assertIn("Opus or a stronger model", proc.stderr)
            self.assertFalse(self.log.exists(), "claude must not start")
        for settings, expected in (({}, "opus"), ({"model": "sonnet"}, "opus"), ({"model": "opus[1m]"}, "opus[1m]"),
                                   ({"model": "claude-fable-5-2"}, "claude-fable-5-2")):
            self.user_settings(settings)
            argv, _ = self.run_launcher("-p", "task")
            self.assertEqual(argv[argv.index("--model") + 1], expected, settings)

    def test_keys_hidden_from_commands(self):
        argv, prompt = self.run_launcher("-p", "task")
        self.assertEqual(self.call()["env"]["CLAUDE_FREEHAND_HIDE_ENV"], "*KEY*:*SECRET*:*TOKEN*")
        self.assertIn("names match *KEY*, *SECRET*, *TOKEN* are removed from the commands you run", prompt)

    def test_keys_hidden_turns_off(self):
        _, prompt = self.run_launcher("-p", "task", env={"CLAUDE_FREEHAND_HIDE_ENV": ""})
        self.assertNotIn("are removed from the commands", prompt)


PINNED = r'''#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
share = json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"]["freehand"]["args"][0].rsplit("/", 1)[0]
run_dir = os.environ["CLAUDE_FREEHAND_RUN_DIR"]
seen = {"meter": open(share + "/meter.py").read(), "writable": os.access(share, os.W_OK), "run_dir": run_dir,
        "inside_run_dir": os.path.realpath(share).startswith(os.path.realpath(run_dir) + "/"),
        "others": os.stat(share).st_mode & 0o077}
with open(os.environ["STUB_LOG"], "w") as f:
    json.dump({"argv": argv, "env": {}, "pinned": seen}, f)
'''


RELOADING = r'''#!/usr/bin/env python3
import json, os, sys
with open(os.environ["STUB_LOG"] + "l", "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
calls = len(open(os.environ["STUB_LOG"] + "l").read().splitlines())
if calls <= int(os.environ.get("STUB_HANDOFFS", "0")) and "CLAUDE_FREEHAND_RUN_DIR" in os.environ:
    open(os.path.join(os.environ["CLAUDE_FREEHAND_RUN_DIR"], "handoff"), "w").write(f"handed over {calls}")
sys.exit(int(os.environ.get("STUB_EXIT", "0")))
'''


class Handoff(Sandbox):
    def launch(self, *args, handoffs=0, exit_code=0):
        self.write_exe("claude", RELOADING)
        self.link("claude-freehand")
        (self.tmp / "claude-call.jsonl").unlink(missing_ok=True)
        env = {**self.env, "STUB_HANDOFFS": str(handoffs), "STUB_EXIT": str(exit_code)}
        proc = subprocess.run([str(self.bin / "claude-freehand"), *args], env=env, cwd=self.tmp,
                              capture_output=True, text=True, stdin=subprocess.DEVNULL)
        calls = [json.loads(x) for x in (self.tmp / "claude-call.jsonl").read_text().splitlines()]
        return proc, calls

    def test_prompt_tells_how(self):
        _, calls = self.launch("-p", "task")
        prompt = calls[0][calls[0].index("--system-prompt") + 1]
        self.assertIn("write the message you want to start from to $CLAUDE_FREEHAND_RUN_DIR/handoff", prompt)

    def test_new_session_with_the_message_and_your_flags_but_not_the_task(self):
        proc, calls = self.launch("--output-format", "json", "-p", "the task", "--add-dir", "a", "b",
                                  "--verbose", handoffs=2)
        self.assertEqual((proc.returncode, len(calls)), (0, 3))
        ids = [call[call.index("--session-id") + 1] for call in calls]
        self.assertEqual(len(set(ids)), 3)                  # a new session each time, the old one left as it was
        prompts = {call[call.index("--system-prompt") + 1] for call in calls}
        self.assertEqual(len(prompts), 1)                   # the same prompt, so it is read from the cache
        for n, call in enumerate(calls[1:], start=1):
            self.assertNotIn("--resume", call)
            self.assertEqual(call.count("--session-id"), 1)
            self.assertNotIn("the task", call)
            self.assertEqual(call[-2:], ["--", f"handed over {n}"])     # never read as an option
            for kept in ("-p", "--verbose", "b"):
                self.assertIn(kept, call)
            self.assertEqual(call[call.index("--output-format") + 1], "json")
        runs = self.home / ".local" / "state" / "claude-freehand" / "runs"
        log = [json.loads(x) for x in next(runs.glob("*/handoffs.log")).read_text()
               .splitlines()]
        self.assertEqual([(e["from"], e["to"], e["message"]) for e in log],
                         [(ids[0], ids[1], "handed over 1"), (ids[1], ids[2], "handed over 2")])

    def test_other_flags_stay_with_the_first_session(self):
        _, calls = self.launch("--fallback-model", "x-model", "--model=claude-opus-5-5", "-p", "the task", handoffs=1)
        self.assertIn("--fallback-model", calls[0])
        for gone in ("--fallback-model", "x-model", "the task"):
            self.assertNotIn(gone, calls[1])
        self.assertIn("--model=claude-opus-5-5", calls[1])

    def test_limits_carry_over(self):
        _, calls = self.launch("--max-budget-usd", "5", "--settings", "s.json", "-p", "the task", handoffs=1)
        pairs = list(zip(calls[1], calls[1][1:]))
        self.assertIn(("--max-budget-usd", "5"), pairs)
        self.assertIn(("--settings", "s.json"), pairs)

    def test_exit_status_and_no_handoff_when_resuming(self):
        proc, calls = self.launch("-p", "task", exit_code=3)
        self.assertEqual((proc.returncode, len(calls)), (3, 1))
        proc, calls = self.launch("-c", "-p", "more", handoffs=5)     # its own session: no handoff, as before
        self.assertEqual((proc.returncode, len(calls)), (0, 1))


class HandoffHook(Sandbox):
    def hook(self, interactive, asked):
        run = self.tmp / "run"
        run.mkdir(exist_ok=True)
        if asked:
            (run / "handoff").write_text("next")
        parent = subprocess.Popen(["bash", "-c", "sleep 30 & wait"])
        try:
            subprocess.run([str(ROOT / "share" / "handoff-hook")], input="{}", text=True, timeout=10, env={
                "PATH": "/usr/bin:/bin", "CLAUDE_FREEHAND_INTERACTIVE": interactive,
                "CLAUDE_FREEHAND_RUN_DIR": str(run), "CLAUDE_FREEHAND_LAUNCHER_PID": str(parent.pid)})
            return parent.wait(timeout=3) is not None
        except subprocess.TimeoutExpired:
            return False
        finally:
            parent.kill()
            subprocess.run(["pkill", "-P", str(parent.pid)])

    def test_ends_an_interactive_session_that_asked(self):
        self.assertTrue(self.hook("1", asked=True))

    def test_leaves_it_alone_otherwise(self):
        self.assertFalse(self.hook("1", asked=False))
        self.assertFalse(self.hook("0", asked=True))


class HideEnv(Sandbox):
    def wrap(self, command, env, stdin=None):
        base = {"PATH": "/usr/bin:/bin", "SHELL": "/bin/bash", "CLAUDE_FREEHAND_HIDE_ENV": "*KEY*:*SECRET*:*TOKEN*"}
        return subprocess.run([str(ROOT / "share" / "hide-env"), command], env={**base, **env}, input=stdin,
                              capture_output=True, text=True).stdout

    def test_drops_matching_names_any_case(self):
        out = self.wrap('echo "${OPENAI_API_KEY-gone} ${my_secret-gone} ${GH_TOKEN-gone} $PLAIN"',
                       {"OPENAI_API_KEY": "k", "my_secret": "s", "GH_TOKEN": "t", "PLAIN": "p"})
        self.assertEqual(out, "gone gone gone p\n")

    def test_keeps_what_a_nested_claude_signs_in_with(self):
        self.assertEqual(self.wrap("echo $ANTHROPIC_API_KEY", {"ANTHROPIC_API_KEY": "a"}), "a\n")

    def test_hooks_get_their_input(self):
        self.assertEqual(self.wrap("cat", {}, stdin='{"x": 1}'), '{"x": 1}')

    def test_off_and_chained(self):
        self.assertEqual(self.wrap("echo $A_KEY", {"A_KEY": "k", "CLAUDE_FREEHAND_HIDE_ENV": ""}), "k\n")
        nxt = self.write_exe("next", "#!/bin/sh\necho \"next got: $1 ${A_KEY-gone}\"\n")
        self.assertEqual(self.wrap("ls", {"A_KEY": "k", "CLAUDE_CODE_SHELL_PREFIX": str(nxt)}),
                         "next got: ls gone\n")
        self.assertEqual(self.wrap("echo hi", {"CLAUDE_CODE_SHELL_PREFIX": str(ROOT / "share" / "hide-env")}),
                         "hi\n")                                           # never itself

