"""The one tool: a command's output and exit code, the time the model sets, hidden variables, images to see."""
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from support import ROOT

SHELL = ROOT / "share" / "shell.py"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9aw"
                       "AAAABJRU5ErkJggg==")


# The environment without a session's own variables, so a test run from inside a session sees none of its folders.
OUTSIDE = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDE_FREEHAND_HIDDEN", "CLAUDE_FREEHAND_RUN_DIR", "CLAUDE_FREEHAND_LOG_DIR")}


class Shell(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()

    def serve(self, *calls, env=None):
        lines = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                 {"jsonrpc": "2.0", "method": "notifications/initialized"},
                 {"jsonrpc": "2.0", "id": "list", "method": "tools/list"}]
        lines += [{"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": {"name": "bash", "arguments": a}}
                  for n, a in enumerate(calls, start=1)]
        out = subprocess.run([sys.executable, str(SHELL), str(self.tmp)], env={**OUTSIDE, **(env or {})},
                             input="".join(json.dumps(x) + "\n" for x in lines), capture_output=True, text=True,
                             timeout=60)
        answers = {m["id"]: m for m in map(json.loads, out.stdout.splitlines())}
        self.assertEqual([t["name"] for t in answers["list"]["result"]["tools"]], ["bash"])
        return [answers[n]["result"]["content"] for n in range(1, len(calls) + 1)]

    def test_output_and_exit_code_in_the_session_folder(self):
        [content] = self.serve({"command": "pwd; echo oops >&2; exit 3"})
        self.assertEqual(content[0]["text"], f"{self.tmp}\noops\n[exit 3]")

    def test_a_long_output_kept_whole_and_named_a_short_one_as_before(self):
        run_dir = self.tmp / "run"
        run_dir.mkdir()
        short, long = self.serve({"command": "echo hi"}, {"command": "seq 1 5000"},
                                 env={"CLAUDE_FREEHAND_RUN_DIR": str(run_dir)})
        self.assertEqual(short[0]["text"], "hi\n[exit 0]")
        tail = long[0]["text"].splitlines()[-1]
        self.assertTrue(tail.startswith("[exit 0] [output kept whole in "), tail)
        path = Path(tail.split(" in ", 1)[1].split(":")[0])
        self.assertEqual(path.parent, run_dir / "outputs")
        self.assertEqual(path.read_text(), "".join(f"{i}\n" for i in range(1, 5001)))
        self.assertIn(": 5000 lines]", tail)
        self.assertEqual(len(list((run_dir / "outputs").glob("*.txt"))), 2)    # the short one is kept too
        sizes = [json.loads(x)["chars"] for x in (run_dir / "outputs" / "sizes.jsonl").read_text().splitlines()]
        self.assertEqual(sorted(sizes), [3, len(path.read_text())])

    def test_a_line_per_command_in_the_run_log(self):
        self.serve({"command": "echo hi"}, {"command": "exit 4"}, {"command": "sleep 5", "timeout_s": 1},
                   env={"CLAUDE_FREEHAND_LOG_DIR": str(self.tmp)})
        rows = sorted((json.loads(x) for x in (self.tmp / "commands.log").read_text().splitlines()),
                      key=lambda r: r["command"])
        self.assertEqual([(r["command"], r["exit"]) for r in rows], [("echo hi", 0), ("exit 4", 4), ("sleep 5", None)])
        self.assertEqual(rows[0]["out_chars"], len("hi\n[exit 0]"))
        self.assertGreaterEqual(rows[2]["seconds"], 1)

    def test_calls_of_one_reply_at_the_same_time_and_a_job_left_running(self):
        started = time.monotonic()
        self.serve({"command": "sleep 2"}, {"command": "sleep 2"},
                   {"command": f"(sleep 4; echo done > {self.tmp}/job) > /dev/null 2>&1 &"})
        self.assertLess(time.monotonic() - started, 3.5)                     # neither the sleeps nor the job waited
        self.assertFalse((self.tmp / "job").exists())
        time.sleep(3)
        self.assertEqual((self.tmp / "job").read_text(), "done\n")

    def test_keys_left_out_of_commands_and_kept_for_mcp(self):
        mine = {"OPENAI_API_KEY": "k", "my_secret": "s", "npm_config_//r.example/:_authToken": "n", "A.B_SECRET": "d"}
        env = {"CLAUDE_FREEHAND_HIDE_ENV": "*KEY*:*SECRET*:*TOKEN*", "ANTHROPIC_API_KEY": "a", "PLAIN": "p", **mine}
        [content] = self.serve({"command": 'echo "${OPENAI_API_KEY-gone} ${my_secret-gone} ${ANTHROPIC_API_KEY} '
                                           '$PLAIN"; env | grep -ci -e r.example -e a.b_secret; '
                                           'python3 -c "import json,os;h=json.load(open('
                                           'os.environ[\'CLAUDE_FREEHAND_HIDDEN\']));print(sorted(h.items()))"; '
                                           'stat -f %Lp "$CLAUDE_FREEHAND_HIDDEN" 2>/dev/null || '
                                           'stat -c %a "$CLAUDE_FREEHAND_HIDDEN"'}, env=env)
        lines = content[0]["text"].splitlines()
        self.assertEqual(lines[:2], ["gone gone a p", "0"])               # no unset errors, nothing leaked
        hidden = dict(eval(lines[2]))
        self.assertEqual({k: hidden.get(k) for k in mine}, mine)          # for claude-freehand mcp
        self.assertNotIn("ANTHROPIC_API_KEY", hidden)
        self.assertEqual(lines[3], "600")

    def test_nothing_hidden_when_off_and_your_prefix_runs(self):
        [off] = self.serve({"command": "echo $A_KEY ${CLAUDE_FREEHAND_HIDDEN-none}"},
                           env={"CLAUDE_FREEHAND_HIDE_ENV": "", "A_KEY": "k"})
        self.assertEqual(off[0]["text"], "k none\n[exit 0]")
        prefix = self.tmp / "prefix"
        prefix.write_text('#!/bin/sh\necho "prefix got: $1"\n')
        prefix.chmod(0o755)
        [wrapped] = self.serve({"command": "ls"}, env={"CLAUDE_CODE_SHELL_PREFIX": str(prefix)})
        self.assertEqual(wrapped[0]["text"], "prefix got: ls\n[exit 0]")

    def test_progress_setting_is_the_sessions_own(self):
        [content] = self.serve({"command": "echo ${CLAUDE_FREEHAND_PROGRESS-unset}"},
                               env={"CLAUDE_FREEHAND_PROGRESS": "1"})
        self.assertEqual(content[0]["text"], "unset\n[exit 0]")

    def test_the_model_sets_the_time(self):
        started = time.monotonic()
        quick, = self.serve({"command": "echo started; sleep 30", "timeout_s": 1})
        self.assertEqual(quick[0]["text"], "started\n[stopped after 1 s]")
        self.assertLess(time.monotonic() - started, 15)

    def test_hidden_variables_stay_hidden(self):
        [content] = self.serve({"command": "echo [$MY_SECRET] [$PLAIN]"},
                               env={"MY_SECRET": "s3", "PLAIN": "p", "CLAUDE_FREEHAND_HIDE_ENV": "*SECRET*"})
        self.assertEqual(content[0]["text"], "[] [p]\n[exit 0]")

    def test_input_is_empty_so_a_prompt_does_not_wait(self):
        [content] = self.serve({"command": "read -r answer; echo got:$answer", "timeout_s": 10})
        self.assertEqual(content[0]["text"], "got:\n[exit 0]")

    def test_images_to_see(self):
        (self.tmp / "dot.png").write_bytes(PNG)
        (self.tmp / "notes.txt").write_text("x")
        [content] = self.serve({"command": "true", "view": ["dot.png", "notes.txt", "gone.png"]})
        self.assertEqual(content[1], {"type": "image", "mimeType": "image/png", "data": base64.b64encode(PNG).decode()})
        self.assertIn("[view notes.txt: not a PNG, JPEG, GIF or WebP file]", content[0]["text"])
        self.assertIn("[view gone.png: ", content[0]["text"])


if __name__ == "__main__":
    unittest.main()
