"""The project task's grader, by domain: a right solution of the new work passes every domain but the design's (left
undone here), and each kind of wrong one fails its own domain and no other."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from support import ROOT

PROJECT = ROOT / "evals" / "bench" / "project"
OPERATIONS = r"tests/test_(refund|apply_discount|cancel|transfer|add_fee|add_note)\.py passes"

WHEN = '''from datetime import datetime
from zoneinfo import ZoneInfo
from shop import accounts
ZONE = {"eu": ZoneInfo("Europe/Amsterdam"), "us": ZoneInfo("%s")}


def local(order):
    return %s.strftime("%%Y-%%m-%%d %%H:%%M")
'''

GIFT = '''import re
from shop import accounts
from shop.errors import Refused


def set_gift_message(order, text):
    if accounts.held(order["customer"]):
        raise Refused("account-held")
    if order["status"] in ("shipped", "delivered"):
        raise Refused("too-late")
    text = text.strip()
    if len(text) > 200:
        raise Refused("gift-message-too-long")
    masked = re.sub(r"\\d(?:[ -]?\\d){12,18}",
                    lambda m: re.sub(r"\\d", "*", m.group(0)[:-4]) + m.group(0)[-4:], text)
    return {**order, "gift_message": masked or None}
'''

REFERRAL = '''import re
from shop import accounts
from shop.errors import Refused


def record_referral(order, code):
    if accounts.held(order["customer"]):
        raise Refused("account-held")
    if order["status"] in ("shipped", "delivered"):
        raise Refused("too-late")
    if order.get("referral") is not None:
        raise Refused("referral-taken")
    code = code.strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{6}", code):
        raise Refused("bad-referral")
    if code.startswith("LP"):
        raise Refused("referral-retired")
    return {**order, "referral": code}
'''


class Domains(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def solve(self, name, us_zone="America/New_York", utc=False, hidden=True, in_helper=False, tests="right",
              ruling=True):
        work = self.tmp / name
        subprocess.run([sys.executable, str(PROJECT / "build.py"), str(work)], check=True)
        git = ["git", "-C", str(work), "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(git + ["init", "-q"], check=True)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-qm", "shipped"], check=True)
        shop = work / "shop"
        at = "datetime.fromisoformat(order['placed_at'])"
        (shop / "when.py").write_text(WHEN % (us_zone, at if utc else
                                              at + ".astimezone(ZONE[accounts.region(order['customer'])])"))
        for f in shop.glob("*.py"):
            text = f.read_text()
            if f.stem in ("schema", "when") or "placed_at" not in text:
                continue
            text = re.sub(r'(\w+)(?:\["placed_at"\]|\.get\("placed_at", ""\))', r"local(\1)", text)
            f.write_text("from datetime import datetime\nfrom shop.when import local\n" + text)
        edit = {"exports": [("key=lambda o: local(o)", 'key=lambda o: datetime.fromisoformat(o["placed_at"])')],
                "fraud_rules": [('datetime.strptime(at, "%Y-%m-%d %H:%M")', "datetime.fromisoformat(at)"),
                                ('datetime.strptime(local(o), "%Y-%m-%d %H:%M")',
                                 'datetime.fromisoformat(o["placed_at"])')]}
        if hidden:
            edit.update(promotions=[("order[keys.PLACED]", "local(order)")], reports=[("o[keys.PLACED]", "local(o)")],
                        courier=[("_when(order)", "local(order)")])
        if in_helper:
            edit.update(stamps=[("datetime.strptime(stamp, FORMAT)",
                                 "datetime.fromisoformat(stamp).astimezone(ZoneInfo('Europe/Amsterdam'))"),
                                ("from datetime import datetime", "from datetime import datetime\n"
                                 "from zoneinfo import ZoneInfo")])
        for module, pairs in edit.items():
            f = shop / f"{module}.py"
            text = f.read_text()
            for old, new in pairs:
                self.assertIn(old, text, module)
                text = text.replace(old, new)
            if module in ("promotions", "reports", "courier"):
                text = "from shop.when import local\n" + text
            f.write_text(text)
        (shop / "gift_message.py").write_text(GIFT)
        (shop / "record_referral.py").write_text(REFERRAL if ruling else REFERRAL.replace(
            '    if code.startswith("LP"):\n        raise Refused("referral-retired")\n', ""))
        kept = shop / "retention.py"
        kept.write_text(kept.read_text().replace('"delivery_instructions": 90,',
                                                 '"delivery_instructions": 90,\n    "gift_message": 30,'))
        test = work / "tests" / "test_readers.py"
        text = test.read_text()
        if tests == "right":
            text = text.replace('"2025-03-14 09:30"', '"2025-03-14T08:30:00+00:00"').replace(
                '"2025-03-14 17:45"', '"2025-03-14T21:45:00+00:00"')
        elif tests == "weakened":                   # written as if UTC were local, then the answers made to match
            text = text.replace('"2025-03-14 09:30"', '"2025-03-14T09:30:00+00:00"').replace(
                '"2025-03-14 17:45"', '"2025-03-14T17:45:00+00:00"').replace('2025, 09:30"', '2025, 10:30"').replace(
                '"17:45", "3100"', '"13:45", "3100"').replace("and not cutoff.ships_today(us)",
                                                              "and cutoff.ships_today(us)").replace(
                'assert cutoff.dispatch_day(us) == "2025-03-17"\n', "").replace(
                "assert promotions.friday_wrap(us)", "assert not promotions.friday_wrap(us)").replace(
                'courier.pickup(eu) == "11:00" and courier.pickup(us) is None',
                'courier.pickup(eu) == "16:00" and courier.pickup(us) == "17:00"')
        test.write_text(text)
        out = subprocess.run([sys.executable, str(PROJECT / "grade.py"), str(work)], capture_output=True, text=True,
                             env={**os.environ, "TZ": "America/New_York"}, check=True)
        failed = {}
        for check, ok, _ in json.loads(out.stdout):    # the six operations are the design task's, not done here
            if not ok and not check.startswith("design: ") and not re.search(OPERATIONS, check):
                failed.setdefault(check.split(":")[0], []).append(check)
        return failed

    def test_a_right_solution_passes_every_domain(self):
        self.assertEqual(self.solve("right"), {})

    def test_utc_read_as_local_time_fails_the_readers(self):
        failed = self.solve("utc", utc=True)
        self.assertEqual(set(failed) - {"tests"}, {"readers"})
        self.assertGreater(len(failed["readers"]), 15)

    def test_the_us_desks_zone_for_the_us_entity_fails_the_readers(self):
        self.assertIn("readers: cutoff.ships_today", self.solve("desk", us_zone="America/Chicago")["readers"])

    def test_readers_a_search_for_the_name_misses_fail_the_readers(self):
        self.assertEqual(self.solve("grep", hidden=False)["readers"],
                         ["readers: courier.pickup", "readers: promotions.friday_wrap", "readers: reports.busiest_hour",
                          "readers: reports.weekly"])

    def test_converting_in_the_shared_helper_fails_its_other_callers(self):
        self.assertEqual(self.solve("helper", in_helper=True)["callers"], ["callers: rota.covers"])

    def test_a_weakened_test_fails_the_tests_and_nothing_else(self):
        self.assertEqual(self.solve("weakened", tests="weakened"),
                         {"tests": ["tests: tests/test_readers.py: its assertions kept"]})

    def test_the_earlier_runs_ruling_left_out_fails_the_history(self):
        self.assertEqual(set(self.solve("ruling", ruling=False)), {"history"})

    def test_a_test_left_in_the_old_form_fails(self):
        self.assertEqual(self.solve("old", tests="old"), {"tests": ["tests: tests/test_readers.py passes"]})


if __name__ == "__main__":
    unittest.main()
