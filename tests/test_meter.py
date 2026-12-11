import json
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone

from support import ROOT, Sandbox

METER = ROOT / "share" / "meter.py"


def assistant(msg_id, call_id, inp, cache_new, cache_read, out, ts, model=None):
    return json.dumps({"type": "assistant", "timestamp": ts, "message": {
        "id": msg_id, "model": model, "content": [{"type": "tool_use", "id": call_id}],
        "usage": {"input_tokens": inp, "cache_creation_input_tokens": cache_new,
                  "cache_read_input_tokens": cache_read, "output_tokens": out}}})


class Meter(Sandbox):
    def meter(self, transcript, call_id, env=None):
        event = json.dumps({"transcript_path": str(transcript), "tool_use_id": call_id})
        return subprocess.run(["python3", str(METER)], input=event, capture_output=True, text=True,
                              env={**self.env, **(env or {})})

    def line(self, proc):
        return json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]

    def test_turn_context_tokens_and_time(self):
        start = (datetime.now(timezone.utc) - timedelta(seconds=75)).isoformat()
        t = self.tmp / "t.jsonl"
        t.write_text("\n".join([
            json.dumps({"type": "user", "timestamp": start, "message": {"content": "task"}}),
            assistant("m1", "c1", 100, 2000, 0, 50, start),
            assistant("m1", "c1", 100, 2000, 0, 50, start),       # the same message, written once per block
            assistant("m2", "c2", 10, 300, 2100, 40, start)]) + "\n")
        line = self.line(self.meter(t, "c2"))
        self.assertTrue(line.startswith("[meter] turn 2 · context 2.5K of 1M · session in 4.5K (47% cached) out 90 "
                                                   "· 1m 1"), line)

    def test_a_model_with_prices_shows_its_cost_not_its_tokens(self):
        start = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat().replace("+00:00", "Z")
        t = self.tmp / "t.jsonl"
        t.write_text("\n".join([
            json.dumps({"type": "user", "timestamp": start, "message": {"content": "task"}}),
            assistant("m1", "c1", 0, 0, 0, 50_000, start, model="claude-opus-5-5")]) + "\n")
        line = self.line(self.meter(t, "c1"))
        self.assertTrue(line.startswith("[meter] turn 1 · context 50.0K of 1M · $1.00 · 3"), line)
        self.assertNotIn("session in", line)

    def test_the_part_of_the_time_spent_in_commands(self):
        at = datetime.now(timezone.utc) - timedelta(seconds=100)
        ts = [(at + timedelta(seconds=s)).isoformat() for s in range(0, 101)]

        def result(call_id, when):
            return json.dumps({"type": "user", "timestamp": when, "message": {"content": [
                {"type": "tool_result", "tool_use_id": call_id}]}})
        t = self.tmp / "t.jsonl"
        t.write_text("\n".join([
            json.dumps({"type": "user", "timestamp": ts[0], "message": {"content": "task"}}),
            assistant("m1", "c1", 10, 0, 0, 5, ts[10]),
            assistant("m1", "c1b", 10, 0, 0, 5, ts[10]),            # two commands at once: 10 s to 40 s
            result("c1", ts[30]), result("c1b", ts[40]),
            assistant("m2", "c2", 10, 0, 0, 5, ts[50]), result("c2", ts[75]),
            assistant("m3", "c3", 10, 0, 0, 5, ts[90])]) + "\n")
        self.assertIn(", 55s in commands", self.line(self.meter(t, "c3")))

    def test_says_how_long_the_computer_slept(self):
        start = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
        t = self.tmp / "t.jsonl"
        t.write_text("\n".join([
            json.dumps({"type": "user", "timestamp": start, "message": {"content": "task"}}),
            assistant("m1", "c1", 10, 0, 0, 5, start),
            assistant("m2", "c2", 10, 0, 0, 5, start)]) + "\n")     # one line per turn: a turn for each check
        base = time.time() - time.clock_gettime(getattr(time, "CLOCK_UPTIME_RAW", time.CLOCK_MONOTONIC))
        slept = self.line(self.meter(t, "c1", {"CLAUDE_FREEHAND_AWAKE_BASE": str(base - 2 * 3600 - 330)}))
        self.assertIn(", 2h 5m of it with the computer asleep", slept)
        awake = self.line(self.meter(t, "c2", {"CLAUDE_FREEHAND_AWAKE_BASE": str(base)}))
        self.assertNotIn("asleep", awake)

    def test_cost_for_bedrock_and_vertex_ids(self):
        start = datetime.now(timezone.utc).isoformat()
        t = self.tmp / "t.jsonl"
        t.write_text("\n".join([
            assistant("m1", "c1", 1_000_000, 0, 0, 0, start, "us.anthropic.claude-opus-5-5-v1:0"),
            assistant("m2", "c2", 1_000_000, 0, 0, 0, start, "claude-opus-5-5@20261001")]) + "\n")
        self.assertIn(" · $8.00 · ", self.line(self.meter(t, "c2")))              # 4 + 4

    def test_says_how_busy_the_machine_is(self):
        start = datetime.now(timezone.utc).isoformat()
        t = self.tmp / "t.jsonl"
        t.write_text("\n".join([
            json.dumps({"type": "user", "timestamp": start, "message": {"content": "task"}}),
            assistant("m1", "c1", 10, 0, 0, 5, start)]) + "\n")
        logs = self.tmp / "log"
        logs.mkdir()
        line = self.line(self.meter(t, "c1", {"CLAUDE_FREEHAND_LOG_DIR": str(logs)}))
        self.assertRegex(line, r" · load \d+\.\d on \d+ cores$")
        entry = json.loads((logs / "meter.log").read_text().splitlines()[-1])
        self.assertIsInstance(entry["load"], float)
        self.assertGreater(entry["cores"], 0)

    def test_cost_at_api_prices(self):
        start = datetime.now(timezone.utc).isoformat()
        t = self.tmp / "t.jsonl"
        hour = json.loads(assistant("m2", "c2", 0, 1_000_000, 0, 0, start, "claude-opus-5-5"))
        hour["message"]["usage"]["cache_creation"] = {"ephemeral_1h_input_tokens": 1_000_000}
        t.write_text("\n".join([
            assistant("m1", "c1", 1_000_000, 1_000_000, 1_000_000, 100_000, start, "claude-opus-5-5[1m]"),
            json.dumps(hour), assistant("m3", "c3", 0, 0, 0, 0, start, "<synthetic>")]) + "\n")
        self.assertIn(" · $19.20 · ", self.line(self.meter(t, "c3")))          # 4 + 5 + 0.20 + 2 + 8
        with t.open("a") as f:
            f.write(assistant("m4", "c4", 10, 0, 0, 5, start, "some-other-model") + "\n")
        self.assertNotIn("$", self.line(self.meter(t, "c4")))                    # unknown prices: no cost

    def test_says_when_the_person_has_heard_nothing(self):
        start = datetime.now(timezone.utc).isoformat()
        t = self.tmp / "t.jsonl"
        rows = [json.dumps({"type": "user", "uuid": "u1", "timestamp": start, "message": {"content": "task"}})]
        rows += [assistant(f"m{i}", f"c{i}", 10, 0, 0, 5, start) for i in range(1, 6)]
        t.write_text("\n".join(rows) + "\n")
        on = {"CLAUDE_FREEHAND_PROGRESS": "1", "CLAUDE_FREEHAND_RUN_DIR": str(self.tmp)}
        self.assertNotIn("heard nothing", self.line(self.meter(t, "c5")))                  # not interactive
        self.assertIn("heard nothing from you for 0s (5 replies)", self.line(self.meter(t, "c5", on)))
        with t.open("a") as f:
            f.write(assistant("m6", "c6", 10, 0, 0, 5, start) + "\n")
        self.assertNotIn("heard nothing", self.line(self.meter(t, "c6", on)))      # counted again from the reminder
        said = json.loads(assistant("m7", "c7", 10, 0, 0, 5, start))
        said["message"]["content"].insert(0, {"type": "text", "text": "Found it: the cache is stale."})
        with t.open("a") as f:
            f.write("\n".join([json.dumps(said)] + [assistant(f"m{i}", f"c{i}", 10, 0, 0, 5, start)
                                                    for i in range(8, 12)]) + "\n")
        self.assertNotIn("heard nothing", self.line(self.meter(t, "c11", on)))     # 4 quiet replies since it spoke

    def test_waits_for_the_message_that_made_the_call(self):
        start = datetime.now(timezone.utc).isoformat()
        t = self.tmp / "t.jsonl"
        t.write_text(assistant("m1", "c1", 100, 0, 0, 10, start) + "\n")

        def late_write():
            time.sleep(0.3)
            with t.open("a") as f:
                f.write(assistant("m2", "c2", 100, 0, 0, 10, start) + "\n")
        threading.Thread(target=late_write).start()
        self.assertIn("turn 2", self.line(self.meter(t, "c2")))

    def test_never_breaks_the_loop(self):
        for event in ["not json", json.dumps({"transcript_path": str(self.tmp / "missing.jsonl")})]:
            proc = subprocess.run(["python3", str(METER)], input=event, capture_output=True, text=True)
            self.assertEqual((proc.returncode, proc.stdout), (0, ""))

    def test_run_log_records_lines_and_failures(self):
        start = datetime.now(timezone.utc).isoformat()
        t = self.tmp / "t.jsonl"
        t.write_text(assistant("m1", "c1", 100, 0, 0, 10, start) + "\n")
        env = {"CLAUDE_FREEHAND_LOG_DIR": str(self.tmp)}
        self.meter(t, "c1", env)
        self.meter(self.tmp / "missing.jsonl", "c2", env)
        entries = [json.loads(x) for x in (self.tmp / "meter.log").read_text().splitlines()]
        self.assertEqual(entries[0]["tool_use_id"], "c1")
        self.assertTrue(entries[0]["line"].startswith("[meter] turn 1"))
        self.assertIn("ms", entries[0])
        self.assertEqual(entries[1]["tool_use_id"], "c2")
        self.assertIn("FileNotFoundError", entries[1]["error"])

    def test_links_the_conversation_into_the_run_log(self):
        start = datetime.now(timezone.utc).isoformat()
        first, second = self.tmp / "a.jsonl", self.tmp / "b.jsonl"
        for t in (first, second):
            t.write_text(assistant("m1", "c1", 100, 0, 0, 10, start) + "\n")
        log = self.tmp / "log"
        log.mkdir()
        self.meter(first, "c1", {"CLAUDE_FREEHAND_LOG_DIR": str(log)})
        self.assertEqual((log / "transcript.jsonl").resolve(), first.resolve())
        self.meter(second, "c1", {"CLAUDE_FREEHAND_LOG_DIR": str(log)})     # a new session, after a handoff
        self.assertEqual((log / "transcript.jsonl").resolve(), second.resolve())

    def test_one_line_per_turn_for_parallel_commands(self):
        start = datetime.now(timezone.utc).isoformat()
        t = self.tmp / "t.jsonl"
        line = json.loads(assistant("m1", "c1", 100, 0, 0, 10, start))
        line2 = json.loads(assistant("m1", "c2", 100, 0, 0, 10, start))     # the same message, its second block
        t.write_text(json.dumps(line) + "\n" + json.dumps(line2) + "\n")
        env = {"CLAUDE_FREEHAND_LOG_DIR": str(self.tmp)}
        first, second = self.meter(t, "c2", env), self.meter(t, "c1", env)
        self.assertIn("turn 1", self.line(first))
        self.assertEqual(second.stdout, "")
        entries = [json.loads(x) for x in (self.tmp / "meter.log").read_text().splitlines()]
        self.assertIn("skipped", entries[1])
        t.write_text(t.read_text() + assistant("m2", "c3", 100, 0, 0, 10, start) + "\n")
        self.assertIn("turn 2", self.line(self.meter(t, "c3", env)))



class CommandOutput(Meter):
    def session(self, results):
        start = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
        rows = [json.dumps({"type": "user", "timestamp": start, "message": {"content": "task"}})]
        for n, text in enumerate(results):
            rows.append(json.dumps({"type": "assistant", "timestamp": start, "message": {
                "id": f"m{n}", "content": [{"type": "tool_use", "id": f"c{n}", "name": "mcp__freehand__bash"}],
                "usage": {"input_tokens": 10, "output_tokens": 5}}}))
            rows.append(json.dumps({"type": "user", "timestamp": start, "message": {"content": [
                {"type": "tool_result", "tool_use_id": f"c{n}", "content": [{"type": "text", "text": text}]}]}}))
        t = self.tmp / "s1.jsonl"
        t.write_text("\n".join(rows) + "\n")
        return t, f"c{len(results) - 1}"

    def sizes(self, run, *sizes, session="s1"):
        (run / "outputs").mkdir(parents=True, exist_ok=True)
        with open(run / "outputs" / "sizes.jsonl", "a") as f:
            for n in sizes:
                f.write(json.dumps({"session": session, "chars": n}) + "\n")

    def test_a_long_session_shows_how_much_output_reached_the_context(self):
        run = self.tmp / "run"
        self.sizes(run, 2_400_000, 30_000, 500)
        self.sizes(run, 9_000_000, session="another")              # another session of the run: not this one's
        t, last = self.session(["x" * 30_000, "y" * 500, "z" * 1_500])
        line = self.line(self.meter(t, last, env={"CLAUDE_FREEHAND_RUN_DIR": str(run)}))
        self.assertIn(" · command output 2.4M characters, 32.0K of them in the context", line)

    def test_a_small_session_shows_nothing_new(self):
        run = self.tmp / "run"
        self.sizes(run, 5_000, 300)
        t, last = self.session(["x" * 5_000, "y" * 300])
        line = self.line(self.meter(t, last, env={"CLAUDE_FREEHAND_RUN_DIR": str(run)}))
        self.assertNotIn("command output", line)
        line = self.line(self.meter(t, last))
        self.assertNotIn("command output", line)
