import json
import os
import stat
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from support import ROOT, Sandbox

# A minimal MCP server over stdio: one tool that counts its calls, so a second call shows whether it kept running.
SERVER = r'''#!/usr/bin/env python3
import json, sys
count = 0
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    if msg["method"] == "initialize":
        result = {"protocolVersion": msg["params"]["protocolVersion"], "capabilities": {"tools": {}},
                  "serverInfo": {"name": "counter", "version": "1"}}
    elif msg["method"] == "tools/list":
        result = {"tools": [{"name": "count", "description": "Counts its calls.\nSecond line.",
                             "inputSchema": {"type": "object", "properties": {"by": {"type": "integer"}}}}]}
    elif msg["method"] == "tools/call":
        count += msg["params"]["arguments"].get("by", 1)
        result = {"content": [{"type": "text", "text": str(count)}]}
    else:
        result = {}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
'''


class Servers(Sandbox):
    """A project folder, a counter server and helpers; no tests of its own."""

    def setUp(self):
        super().setUp()
        self.server = self.write_exe("counter-server", SERVER)
        self.project = self.tmp / "project"
        self.project.mkdir()

    def tearDown(self):
        subprocess.run(["pkill", "-f", str(self.server)])
        subprocess.run(["pkill", "-f", f"{ROOT / 'share' / 'mcp.py'} _daemon"], capture_output=True)
        super().tearDown()

    def state(self, data):
        (self.home / ".claude.json").write_text(json.dumps(data))

    def mcp(self, *args):
        self.link("claude-freehand")
        return subprocess.run([str(self.bin / "claude-freehand"), "mcp", *args], cwd=self.project, env=self.env,
                              capture_output=True, text=True, timeout=60)

    def no_connectors(self):
        cache = self.home / ".cache" / "claude-freehand"         # the claude.ai connectors were listed: none
        cache.mkdir(parents=True)
        (cache / "connectors.json").write_text('{"servers": []}')


class Mcp(Servers):
    def setUp(self):
        super().setUp()
        self.no_connectors()

    def test_tools_and_calls_on_a_server_that_keeps_running(self):
        self.state({"mcpServers": {"counter": {"type": "stdio", "command": str(self.server), "args": []}}})
        self.assertEqual(self.mcp("list").stdout.split()[0], "counter")
        self.assertEqual(self.mcp("tools", "counter").stdout.strip(), "count  Counts its calls.")
        self.assertIn('"by"', self.mcp("tools", "counter", "count").stdout)
        self.assertEqual(self.mcp("call", "counter", "count").stdout.strip(), "1")
        self.assertEqual(self.mcp("call", "counter", "count", '{"by": 2}').stdout.strip(), "3")

    def test_scopes_as_claude_code_has_them(self):
        spec = {"command": str(self.server)}
        (self.project / ".mcp.json").write_text(json.dumps({"mcpServers": {"shared": spec, "unapproved": spec}}))
        self.state({"mcpServers": {"mine": spec, "both": {"command": "user-scope"}},
                    "projects": {str(self.project.resolve()): {
                        "enabledMcpjsonServers": ["shared"], "mcpServers": {"both": spec, "here": spec}}}})
        listed = dict(line.split("  ", 1) for line in self.mcp("list").stdout.splitlines())
        self.assertEqual(sorted(listed), ["both", "here", "mine", "shared"])      # a repository adds only approved
        self.assertNotIn("user-scope", listed["both"])                            # local wins over user

    def test_a_repository_does_not_approve_its_own_servers_until_trusted(self):
        (self.project / ".mcp.json").write_text(json.dumps({"mcpServers": {"theirs": {"command": str(self.server)}}}))
        (self.project / ".claude").mkdir()
        (self.project / ".claude" / "settings.json").write_text('{"enableAllProjectMcpServers": true}')
        self.state({"projects": {str(self.project.resolve()): {}}})
        self.assertNotIn("theirs", self.mcp("list").stdout)
        self.state({"projects": {str(self.project.resolve()): {"hasTrustDialogAccepted": True}}})
        self.assertIn("theirs", self.mcp("list").stdout)

    def test_unknown_server_and_bad_arguments(self):
        self.state({"mcpServers": {"counter": {"command": str(self.server)}}})
        proc = self.mcp("call", "nope", "count")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("there are: counter", proc.stderr)
        proc = self.mcp("call", "counter", "count", "not json")
        self.assertEqual(proc.returncode, 2)

    def test_nothing_set_up(self):
        self.assertIn("claude mcp add", self.mcp("list").stdout)


# Claude Code's side of the relay: answers the control requests initialize, mcp_status and mcp_call over stream-json,
# as `claude -p --input-format stream-json` does, and records how it was started.
FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, os, sys
with open(os.environ["STUB_LOG"], "w") as f:
    json.dump({"argv": sys.argv[1:], "cwd": os.getcwd(),
               "skip_plugins": os.environ.get("CLAUDE_CODE_SKIP_PLUGIN_MCP_SERVERS")}, f)
servers = [{"name": "claude.ai Wiki", "status": "connected",
            "tools": [{"name": "page", "annotations": {"readOnly": True}}, {"name": "edit", "annotations": {}}]},
           {"name": "claude.ai Mail", "status": "needs-auth"}, {"name": "mine", "status": "connected", "tools": []}]
print(json.dumps({"type": "system", "subtype": "init"}), flush=True)
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("type") != "control_request":
        continue
    req, rid = msg["request"], msg["request_id"]
    answer = {"subtype": "success", "request_id": rid, "response": {}}
    if req["subtype"] == "mcp_status":
        answer["response"] = {"mcpServers": servers}
    elif req["subtype"] == "mcp_call":
        args = req.get("arguments") or {}
        if req["tool"] != "mcp__claude_ai_Wiki__page":
            answer = {"subtype": "error", "request_id": rid, "error": f"Tool {req['tool']} not found"}
        elif "id" not in args:
            answer = {"subtype": "error", "request_id": rid, "error": "Input validation error: id: Required"}
        else:
            answer["response"] = {"content": [{"type": "text", "text": f"page {args['id']}"}]}
    print(json.dumps({"type": "system", "subtype": "noise"}), flush=True)     # events in between are skipped
    print(json.dumps({"type": "control_response", "response": answer}), flush=True)
'''


class Connectors(Servers):
    """claude.ai connectors through Claude Code: no model turn, only its control requests."""

    def setUp(self):
        super().setUp()
        self.write_exe("claude", FAKE_CLAUDE)
        self.state({"mcpServers": {"mine": {"command": str(self.server)}}})

    def tearDown(self):
        subprocess.run(["pkill", "-f", str(self.bin / "claude")], capture_output=True)
        super().tearDown()

    def test_listed_with_their_status_and_kept_for_the_prompt(self):
        listed = self.mcp("list").stdout
        self.assertIn("claude.ai Wiki  claude.ai connector, through Claude Code (connected, 2 tools)", listed)
        self.assertIn("claude.ai Mail", listed)
        self.assertNotIn("mine  claude.ai", listed)                         # only claude.ai servers come from it
        cache = json.loads((self.home / ".cache" / "claude-freehand" / "connectors.json").read_text())
        self.assertEqual(cache["servers"][0], {"name": "claude.ai Wiki", "status": "connected",
                                               "tools": ["page", "edit"]})
        started = self.call()
        self.assertIn("--no-session-persistence", started["argv"])
        self.assertEqual(started["argv"][started["argv"].index("--tools") + 1], "")
        settings = json.loads(started["argv"][started["argv"].index("--settings") + 1])
        self.assertEqual(settings["deniedMcpServers"], [{"serverName": "mine"}])   # this client reaches its own
        self.assertTrue(settings["disableAllHooks"])
        self.assertEqual(started["skip_plugins"], "1")

    def test_tools_and_a_call_by_exact_name(self):
        self.mcp("list")
        self.assertEqual(self.mcp("tools", "wiki").stdout.split("\n")[:2], ["page  read-only", "edit"])
        proc = self.mcp("call", "claude.ai Wiki", "page", '{"id": 7}')
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "page 7"))

    def test_a_wrong_argument_names_the_field(self):
        self.mcp("list")
        proc = self.mcp("call", "Wiki", "page", "{}")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("id: Required", proc.stderr)

    def test_a_connector_that_needs_a_sign_in(self):
        self.mcp("list")
        proc = self.mcp("tools", "mail")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("needs-auth", proc.stderr)
        self.assertIn("/mcp", proc.stderr)

    def test_the_prompt_names_connected_ones_only(self):
        self.mcp("list")
        code = "import sys, pathlib, mcp; print(mcp.note(mcp.servers(pathlib.Path(sys.argv[1])), 'cf mcp'))"
        text = subprocess.run(["python3", "-c", code, str(self.project)], cwd=ROOT / "share", env=self.env,
                              capture_output=True, text=True).stdout
        self.assertIn("- claude.ai connectors, whose tools are listed by name only (a wrong argument comes back as the "
                      "server's validation error): claude.ai Wiki\n", text)
        self.assertNotIn("claude.ai Mail", text)
        self.assertIn("- mine\n", text)


class Socket(Sandbox):
    """A socket path too long for the cache folder goes to a private folder of yours in the temp folder."""

    def where(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import mcp\n"
                "try:\n    print(mcp._socket_path('s', {'command': 'x'}))\n"
                "except mcp.McpError as e:\n    print('refused', e)")
        env = {**self.env, "HOME": str(self.tmp / ("h" * 90)), "TMPDIR": str(self.tmp / "t")}
        (self.tmp / "t").mkdir(exist_ok=True)
        return subprocess.run(["python3", "-c", code, str(ROOT / "share")], env=env, capture_output=True,
                              text=True).stdout.strip()

    def test_a_private_folder_or_nothing(self):
        mine = self.tmp / "t" / f"fh-mcp-{os.getuid()}"
        self.assertEqual(Path(self.where()).parent, mine)
        self.assertEqual(stat.S_IMODE(mine.stat().st_mode), 0o700)
        mine.chmod(0o777)                                     # one others can write to is refused
        self.assertTrue(self.where().startswith("refused"))


# A server that says where it runs, which process it is and what a variable holds; it can also be slow or stop.
PROBE = r'''#!/usr/bin/env python3
import json, os, sys, time
count = 0
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    result = {}
    if msg["method"] == "initialize":
        result = {"protocolVersion": msg["params"]["protocolVersion"], "capabilities": {"tools": {}},
                  "serverInfo": {"name": "probe", "version": "1"}}
    elif msg["method"] == "tools/list":
        result = {"tools": [{"name": n} for n in ("where", "count", "slow", "stop", "var")]}
    elif msg["method"] == "tools/call":
        name, args = msg["params"]["name"], msg["params"]["arguments"]
        if name == "stop":
            sys.exit(3)
        if name == "slow":
            time.sleep(args["s"])
        count += 1
        text = {"where": os.getcwd(), "count": f"{os.getpid()} {count}", "slow": "done",
                "var": os.environ.get(args.get("name", ""), "-")}[name]
        result = {"content": [{"type": "text", "text": text}]}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
'''


class Daemon(Servers):
    """The process that keeps a stdio server running: one per folder, one at a time, and what it does when the server
    stops or cannot start."""

    def setUp(self):
        super().setUp()
        self.no_connectors()
        self.probe = self.write_exe("probe-server", PROBE)
        self.state({"mcpServers": {"probe": {"command": str(self.probe)}}})

    def tearDown(self):
        subprocess.run(["pkill", "-f", str(self.probe)], capture_output=True)
        super().tearDown()

    def run_in(self, folder, *args, env=None):
        self.link("claude-freehand")
        return subprocess.run([str(self.bin / "claude-freehand"), "mcp", *args], cwd=folder,
                              env={**self.env, **(env or {})}, capture_output=True, text=True, timeout=60)

    def daemons(self, folder):
        found = subprocess.run(["pgrep", "-f", f"_daemon probe --folder {Path(folder).resolve()}"],
                               capture_output=True, text=True).stdout.split()
        return len(found)

    def test_one_server_per_folder_started_there(self):
        a, b = self.project / "a", self.project / "b"
        a.mkdir()
        b.mkdir()
        self.assertEqual(self.run_in(a, "call", "probe", "where").stdout.strip(), str(a.resolve()))
        self.assertEqual(self.run_in(b, "call", "probe", "where").stdout.strip(), str(b.resolve()))
        self.assertEqual((self.daemons(a), self.daemons(b)), (1, 1))
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        self.state({"mcpServers": {"probe": {"command": str(self.probe), "cwd": str(elsewhere)}}})
        self.assertEqual(self.run_in(a, "call", "probe", "where").stdout.strip(), str(elsewhere.resolve()))

    def test_calls_at_once_share_one_server(self):
        first = self.run_in(self.project, "call", "probe", "count").stdout.split()[0]
        slow = subprocess.Popen([str(self.bin / "claude-freehand"), "mcp", "call", "probe", "slow", '{"s": 3}'],
                                cwd=self.project, env=self.env, stdout=subprocess.PIPE, text=True)
        time.sleep(1)
        self.assertEqual(self.run_in(self.project, "call", "probe", "count").stdout.split(), [first, "3"])
        self.assertEqual(slow.communicate(timeout=30)[0].strip(), "done")
        self.assertEqual(self.daemons(self.project), 1)

    def test_a_slow_call_cut_off_does_not_start_a_second_server(self):
        first = self.run_in(self.project, "call", "probe", "count").stdout.split()[0]
        slow = subprocess.Popen([str(self.bin / "claude-freehand"), "mcp", "call", "probe", "slow", '{"s": 3}'],
                                cwd=self.project, env=self.env, stdout=subprocess.DEVNULL)
        time.sleep(1)
        slow.kill()                                           # as the model's command timeout does
        slow.wait()
        self.assertEqual(self.run_in(self.project, "call", "probe", "count").stdout.split()[0], first)
        self.assertEqual(self.daemons(self.project), 1)

    def test_a_server_that_stopped_is_started_again(self):
        first = self.run_in(self.project, "call", "probe", "count").stdout.split()
        stopped = self.run_in(self.project, "call", "probe", "stop")
        self.assertEqual(stopped.returncode, 1)
        self.assertIn("stopped", stopped.stderr)
        again = self.run_in(self.project, "call", "probe", "count").stdout.split()
        self.assertNotEqual(again[0], first[0])
        self.assertEqual(again[1], "1")

    def test_a_server_that_cannot_start_says_why_at_once(self):
        self.state({"mcpServers": {"probe": {"command": str(self.tmp / "no-such-server")}}})
        began = time.time()
        proc = self.run_in(self.project, "tools", "probe")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("could not start", proc.stderr)
        self.assertIn("No such file", proc.stderr)
        self.assertLess(time.time() - began, 10)

    def test_a_server_env_takes_variables_with_defaults(self):
        self.state({"mcpServers": {"probe": {"command": str(self.probe),
                                             "env": {"GIVEN": "${FH_TEST_VALUE}", "OTHER": "${FH_UNSET:-dflt}"}}}})
        env = {"FH_TEST_VALUE": "v-1"}
        self.assertEqual(self.run_in(self.project, "call", "probe", "var", '{"name": "GIVEN"}', env=env).stdout,
                         "v-1\n")
        self.assertEqual(self.run_in(self.project, "call", "probe", "var", '{"name": "OTHER"}', env=env).stdout,
                         "dflt\n")


class Variables(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(ROOT / "share"))
        import mcp
        self.mcp = mcp

    def test_expand(self):
        env = {"A": "a", "EMPTY": ""}
        self.assertEqual(self.mcp.expand("${A}/${A:-x}/${B:-d}/${EMPTY:-e}/${B}/$A", env), "a/a/d/e//$A")

    def test_url_and_headers_expanded_and_not_shown_in_errors(self):
        spec = {"url": "http://127.0.0.1:9/${FH_TEST_PART}", "headers": {"X-Part": "p ${FH_TEST_PART:-none}"}}
        with mock.patch.dict(os.environ, {"FH_TEST_PART": "q7"}):
            http = self.mcp.Http(spec, 2.0)
        self.assertEqual((http.url, http.headers["X-Part"]), ("http://127.0.0.1:9/q7", "p q7"))
        with self.assertRaises(self.mcp.McpError) as caught:
            http.send({"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertNotIn("q7", str(caught.exception))
