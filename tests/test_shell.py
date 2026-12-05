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


class Shell(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()

    def serve(self, *calls, env=None):
        lines = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                 {"jsonrpc": "2.0", "method": "notifications/initialized"},
                 {"jsonrpc": "2.0", "id": "list", "method": "tools/list"}]
        lines += [{"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": {"name": "bash", "arguments": a}}
                  for n, a in enumerate(calls, start=1)]
        out = subprocess.run([sys.executable, str(SHELL), str(self.tmp)], env={**os.environ, **(env or {})},
                             input="".join(json.dumps(x) + "\n" for x in lines), capture_output=True, text=True,
                             timeout=60)
        answers = {m["id"]: m for m in map(json.loads, out.stdout.splitlines())}
        self.assertEqual([t["name"] for t in answers["list"]["result"]["tools"]], ["bash"])
        return [answers[n]["result"]["content"] for n in range(1, len(calls) + 1)]

    def test_output_and_exit_code_in_the_session_folder(self):
        [content] = self.serve({"command": "pwd; echo oops >&2; exit 3"})
        self.assertEqual(content[0]["text"], f"{self.tmp}\noops\n[exit 3]")

    def test_a_line_per_command_in_the_run_log(self):
        self.serve({"command": "echo hi"}, {"command": "exit 4"}, {"command": "sleep 5", "timeout_s": 1},
                   env={"CLAUDE_FREEHAND_LOG_DIR": str(self.tmp)})
        rows = sorted((json.loads(x) for x in (self.tmp / "commands.log").read_text().splitlines()),
                      key=lambda r: r["command"])
        self.assertEqual([(r["command"], r["exit"]) for r in rows], [("echo hi", 0), ("exit 4", 4), ("sleep 5", None)])
        self.assertEqual(rows[0]["out_chars"], len("hi\n[exit 0]"))
        self.assertGreaterEqual(rows[2]["seconds"], 1)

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
