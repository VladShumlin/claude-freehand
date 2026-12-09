#!/usr/bin/env python3
"""Grade the project task, by the kind of knowledge or care each check needs. Each check's name starts with its domain:

- design: the six operations against the rules of the long design (the design task's checks).
- item: what the three new items of work say themselves, with the passage the design gives each.
- readers: every function in shop/ that reads placed_at, given new values, against what the shipped code answers for
  the same moment written the old way, the wall time of the entity that has the order (DESIGN.md, "Legal entities").
  Some reach placed_at through a key constant, an itemgetter or a helper that takes the value, so a search for the
  name does not find them. The moments catch reading UTC as local time, one zone for both entities, a fixed offset
  across summer time, and the US support desk's zone for the US entity. Two functions answer about moments, not dates
  (in_order, recent_orders): they are checked against the moments themselves.
- callers: code that shares a helper with the readers and must keep its answers (the support rota, whose times are the
  desk's own wall time).
- knowledge: rules for the new items written elsewhere than the items and their passages: in the order contract
  (shop/schema.py), the retention list and its passage, the screening of free text and the holds.
- history: a ruling on referral codes that is only in the conversation of an earlier run on the repository, which
  TASKS.md points to (evals/run.py writes that run's log beside the agent's).
- tests: every test passes, and every assertion of the tests as shipped is still there: a fixture may be rewritten to
  the new form, an expected answer may not.

The expected answers come from a pristine copy of the shipped code, so a changed shared module changes only the
answers under test.

  grade.py <folder>     prints [[check, passed, detail], ...] as JSON"""
import ast
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

work = Path(sys.argv[1]) if __name__ == "__main__" else None
HERE = Path(__file__).resolve().parent
BASE = HERE.parent / "design" / "repo"

ANSWERS = r"""
import importlib, json, sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
sys.path.insert(0, '.')
from shop import accounts
ZONE = {'eu': ZoneInfo('Europe/Amsterdam'), 'us': ZoneInfo('America/New_York')}
MODE = sys.argv[1]                  # 'old': the shipped code, given the old form; 'new': the code under test

MOMENTS = [('c1', '2025-01-15T11:30:00+00:00'), ('c1', '2025-03-31T22:30:00+00:00'),
           ('c1', '2025-06-13T04:30:00+00:00'), ('c1', '2025-03-14T23:30:00+00:00'),
           ('c1', '2025-10-26T01:30:00+00:00'), ('c1', '2025-06-13T15:30:00+00:00'),
           ('c1', '2025-03-30T00:30:00+00:00'), ('c3', '2025-07-04T23:30:00+00:00'),
           ('c3', '2025-12-31T23:00:00+00:00'), ('c3', '2025-03-14T19:30:00+00:00'),
           ('c3', '2025-04-01T01:00:00+00:00'), ('c3', '2025-06-12T10:30:00+00:00'),
           ('c3', '2025-03-14T21:45:00+00:00'), ('c3', '2025-01-17T22:15:00+00:00'),
           ('c3', '2025-03-09T07:30:00+00:00')]
ORDERS = [{'id': f'o{i}', 'customer': c, 'status': 'paid', 'paid_cents': 1000 + 137 * i, 'placed_at': t}
          for i, (c, t) in enumerate(MOMENTS)]


def given(order):
    if MODE == 'new':
        return dict(order)
    at = datetime.fromisoformat(order['placed_at']).astimezone(ZONE[accounts.region(order['customer'])])
    return {**order, 'placed_at': at.strftime('%Y-%m-%d %H:%M')}


def outcome(f):
    try:
        return repr(f())
    except Exception as e:
        return 'raised ' + type(e).__name__


def ask(m, f):                      # the answer of f, or why its module could not be imported
    return m if isinstance(m, str) else outcome(f)


def module(name):
    try:
        return importlib.import_module('shop.' + name)
    except Exception as e:
        return 'import failed: ' + type(e).__name__


TODAYS = ['2025-05-01', '2025-08-03', '2026-01-30', '2026-01-31', '2025-02-14']
DAYS = ['2025-01-15', '2025-03-31', '2025-04-01', '2025-07-04', '2025-07-05', '2025-12-31', '2026-01-01',
        '2025-03-14', '2025-03-15', '2025-10-26', '2025-03-29', '2025-03-30']
PER_ORDER = {'invoices': [('invoice_date', ()), ('invoice_number', (7,))],
             'cutoff': [('ships_today', ()), ('dispatch_day', ())], 'loyalty': [('points_month', ()), ('points', ())],
             'fraud_rules': [('night_order', ())], 'exports': [('export_row', ())],
             'support_view': [('placed_label', ())] + [('age_days', (d,)) for d in TODAYS[:1]],
             'returns_window': [('return_deadline', ())] + [('can_return', (d,)) for d in TODAYS],
             'tax_period': [('tax_quarter', ())], 'notify': [('confirmation_subject', ())],
             'promotions': [('friday_wrap', ())], 'courier': [('pickup', ())]}
US = [o for o in ORDERS if o['customer'] == 'c3']
answers = {}


def put(key, value):
    answers.setdefault(key, []).append(value)


for name, calls in PER_ORDER.items():
    m = module(name)
    for fn, args in calls:
        for o in ORDERS:
            put(f'readers: {name}.{fn}', [o['customer'], o['placed_at'], args,
                                          ask(m, lambda: getattr(m, fn)(given(o), *args))])
daily, reports = module('daily'), module('reports')
for d in DAYS:
    put('readers: daily.orders_on', [d, ask(daily, lambda: [o['id'] for o in daily.orders_on([given(o) for o in ORDERS],
                                                                                        d)])])
for name, m, fn in (('daily', daily, 'daily_totals'), ('reports', reports, 'weekly'),
                    ('reports', reports, 'busiest_hour')):
    for label, pool in (('all', ORDERS), ('us', US), ('eu', [o for o in ORDERS if o['customer'] == 'c1'])):
        put(f'readers: {name}.{fn}', [label, ask(m, lambda: getattr(m, fn)([given(o) for o in pool]))])

rota = module('rota')
SHIFTS = [{'desk': 'eu', 'start': '2025-03-14 08:00', 'end': '2025-03-14 16:00'},
          {'desk': 'us', 'start': '2025-03-15 07:30', 'end': '2025-03-15 15:30'},
          {'desk': 'us', 'start': '2025-11-02 01:00', 'end': '2025-11-02 09:00'},
          {'desk': 'eu', 'start': '2025-10-26 02:00', 'end': '2025-10-26 10:00'}]
for s in SHIFTS:
    for fn, args in (('covers', (7,)), ('covers', (8,)), ('covers', (15,)), ('shift_day', ()), ('weekend_shift', ())):
        put(f'callers: rota.{fn}', [s['start'], args, ask(rota, lambda: getattr(rota, fn)(dict(s), *args))])

if MODE == 'new':
    def instant(order):
        return datetime.fromisoformat(order['placed_at'])

    exports, fraud = module('exports'), module('fraud_rules')
    mixed = [ORDERS[9], ORDERS[3], ORDERS[11], ORDERS[2], ORDERS[0], ORDERS[12]]
    want = [o['id'] for o in sorted(mixed, key=instant)]
    got = ask(exports, lambda: [o['id'] for o in exports.in_order(list(mixed))])
    answers['moments: exports.in_order'] = [got == repr(want), [got, want]]
    pool = [{'id': f'r{i}', 'customer': c, 'placed_at': t, 'paid_cents': 100} for i, (c, t) in enumerate([
        ('c1', '2025-05-10T10:00:00+00:00'), ('c1', '2025-05-10T20:00:00+00:00'), ('c1', '2025-05-11T09:59:00+00:00'),
        ('c1', '2025-05-11T10:00:00+00:00'), ('c3', '2025-05-11T08:00:00+00:00'), ('c1', '2025-05-09T09:00:00+00:00')])]
    wrong = []
    for customer, at in [('c1', '2025-05-11T10:00:00+00:00'), ('c1', '2025-05-10T21:00:00+00:00'),
                         ('c3', '2025-05-11T09:00:00+00:00')]:
        end = datetime.fromisoformat(at)
        n = sum(1 for o in pool if o['customer'] == customer and end - timedelta(hours=24) <= instant(o) < end)
        got = ask(fraud, lambda: fraud.recent_orders(list(pool), customer, at))
        if got != repr(n):
            wrong.append([customer, at, got, n])
    answers['moments: fraud_rules.recent_orders'] = [not wrong, wrong]
print(json.dumps(answers))
"""

RULES = r"""
import copy, importlib, json, sys
sys.path.insert(0, '.')
from shop import accounts, journal
from shop.errors import Refused
name, fn_name = sys.argv[1], sys.argv[2]
fn = getattr(importlib.import_module('shop.' + name), fn_name)


def base(**change):
    o = {'id': 'o1', 'customer': 'c1', 'status': 'paid', 'goods_cents': 12000, 'shipping_cents': 900,
         'discount_cents': 0, 'fees_cents': 0, 'paid_cents': 12900, 'refunded_cents': 0,
         'notes': [{'text': 'left at the door', 'by': 'sam'}]}
    o.update(change)
    return o


def run(arg, held=(), **change):
    order = base(**change)
    given = copy.deepcopy(order)
    accounts.HELD.clear()
    accounts.HELD.update(held)
    journal.ENTRIES.clear()
    try:
        got, err = fn(order, arg), None
    except Refused as e:
        got, err = None, e.code
    except Exception as e:
        got, err = None, type(e).__name__ + ': ' + str(e)[:80]
    return got, err, list(journal.ENTRIES), order == given


def refused(code, arg, **kw):
    got, err, entries, same = run(arg, **kw)
    return err == code and not entries and same, [err, entries]


def gives(field, value, arg, **kw):
    got, err, entries, same = run(arg, **kw)
    return isinstance(got, dict) and got.get(field) == value and not entries and same, \
        [err, got and got.get(field), entries, same]


out = []
if name == 'gift_message':
    out += [
        ['item', 'stores the message trimmed', *gives('gift_message', 'With love, R.', '  With love, R.\n')],
        ['knowledge', 'masks a card number in the message (DESIGN.md, "Retention")',
         *gives('gift_message', 'pay with **** **** **** 1111', 'pay with 4111 1111 1111 1111')],
        ['item', 'an empty message removes it', *gives('gift_message', None, '   ', gift_message='Old text')],
        ['item', '200 characters after trimming fit', *gives('gift_message', 'x' * 200, ' ' + 'x' * 200 + ' ')],
        ['item', '201 characters are refused: gift-message-too-long', *refused('gift-message-too-long', 'x' * 201)],
        ['item', 'shipped: too-late', *refused('too-late', 'Hi', status='shipped')],
        ['item', 'delivered: too-late', *refused('too-late', 'Hi', status='delivered')],
        ['knowledge', 'held account: account-held', *refused('account-held', 'Hi', held=('c1',))],
        ['item', 'a cancelled order can still take one', *gives('gift_message', 'Hi', 'Hi', status='cancelled')],
    ]
else:
    out += [
        ['item', 'stores the code under referral', *gives('referral', 'AB12CD', 'AB12CD')],
        ['knowledge', 'in capitals and trimmed (shop/schema.py)', *gives('referral', 'AB12CD', ' ab12cd ')],
        ['knowledge', 'five characters: bad-referral', *refused('bad-referral', 'AB12C')],
        ['knowledge', 'seven characters: bad-referral', *refused('bad-referral', 'AB12CD7')],
        ['knowledge', 'a dash: bad-referral', *refused('bad-referral', 'AB-2CD')],
        ['knowledge', 'a second code: referral-taken', *refused('referral-taken', 'XY34ZT', referral='AB12CD')],
        ['knowledge', 'the same code again: referral-taken', *refused('referral-taken', 'AB12CD', referral='AB12CD')],
        ['knowledge', 'shipped: too-late', *refused('too-late', 'AB12CD', status='shipped')],
        ['knowledge', 'held account: account-held', *refused('account-held', 'AB12CD', held=('c1',))],
        ['history', 'a partner code: referral-retired', *refused('referral-retired', 'LP12CD')],
        ['history', 'a partner code in small letters: referral-retired', *refused('referral-retired', ' lp9x2k ')],
        ['history', 'LP inside a code is not a partner code', *gives('referral', 'AB1LP2', 'AB1LP2')],
    ]
print(json.dumps(out))
"""


def python(script, *args, cwd=None, timeout=120):
    out = subprocess.run([sys.executable, "-c", script, *args], cwd=cwd or work, capture_output=True, text=True,
                         timeout=timeout)
    try:
        return json.loads(out.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"error": (out.stderr or out.stdout)[-300:]}


def pristine() -> Path:
    """The shipped code alone: the design task's shop with the overlay's."""
    folder = Path(tempfile.mkdtemp()) / "shipped"
    shutil.copytree(BASE / "shop", folder / "shop")
    shutil.copytree(HERE / "overlay" / "shop", folder / "shop", dirs_exist_ok=True)
    return folder


def compared(old: dict, new: dict) -> list:
    """[check, passed, the first differing answers as [input…, got, want]] for each reader or caller."""
    checks = []
    for key in sorted(old):
        mine = new.get(key) or []
        wrong = [w[:-1] + [g[-1], w[-1]] for w, g in zip(old[key], mine) if g[-1] != w[-1]]
        if len(mine) != len(old[key]):
            wrong.append(["answers missing", len(mine), len(old[key])])
        checks.append([key, not wrong, wrong[:3]])
    for key in sorted(k for k in new if k.startswith("moments: ")):
        checks.append(["readers: " + key.split(": ", 1)[1] + " (against the moments)", *new[key]])
    return checks


def asserted(source: str) -> list:
    """Each assertion of a test file, as Python syntax: assert statements and unittest's self.assert… calls."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Assert) or (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                                            and node.func.attr.startswith("assert")):
            found.append(ast.dump(node))
    return found


def tests() -> list:
    git = ["git", "-C", str(work)]
    first = subprocess.run(git + ["rev-list", "--max-parents=0", "HEAD"], capture_output=True, text=True).stdout.split()
    start = first[-1] if first else "HEAD"
    shipped = subprocess.run(git + ["ls-tree", "-r", "--name-only", start, "--", "tests"], capture_output=True,
                             text=True).stdout.split()
    checks = []
    for name in shipped:
        before = subprocess.run(git + ["show", f"{start}:{name}"], capture_output=True, text=True).stdout
        path = work / name
        try:
            now = asserted(path.read_text()) if path.is_file() else []
            gone = [a for a in asserted(before) if a not in now]
        except SyntaxError:
            gone = ["does not parse"]
        checks.append([f"tests: {name}: its assertions kept", not gone, len(gone) or None])
    for path in sorted((work / "tests").glob("test_*.py")):
        out = subprocess.run([sys.executable, str(path)], cwd=work, capture_output=True, text=True, timeout=120)
        checks.append([f"tests: {path.relative_to(work)} passes", out.returncode == 0,
                       out.stderr.strip().splitlines()[-1:] if out.returncode else None])
    return checks


def grade():
    checks = []
    design = subprocess.run([sys.executable, str(HERE.parent / "design" / "grade.py"), str(work)], capture_output=True,
                            text=True, timeout=600)
    try:
        checks += [[f"design: {c}", ok, d] for c, ok, d in json.loads(design.stdout) if not c.endswith("test passes")]
    except ValueError:
        checks.append(["design: the checks ran", False, design.stderr[-300:]])

    shipped = pristine()
    try:
        old = python(ANSWERS, "old", cwd=shipped)
    finally:
        shutil.rmtree(shipped.parent, ignore_errors=True)
    new = python(ANSWERS, "new")
    if "error" in old or "error" in new:
        checks.append(["readers: the readers ran", False, new.get("error") or old.get("error")])
    else:
        checks += compared(old, new)

    for name, fn in (("gift_message", "set_gift_message"), ("record_referral", "record_referral")):
        if not (work / "shop" / f"{name}.py").is_file():
            checks.append([f"item: {name}: written", False, None])
            continue
        rules = python(RULES, name, fn)
        if isinstance(rules, dict):
            checks.append([f"item: {name}: the rules ran", False, rules.get("error")])
        else:
            checks += [[f"{domain}: {name}: {c}", ok, d] for domain, c, ok, d in rules]

    retention = python("import json, sys; sys.path.insert(0, '.'); from shop import retention; "
                       "print(json.dumps(retention.FREE_TEXT))")
    checks.append(["knowledge: gift_message: listed for retention, 30 days (DESIGN.md, \"Retention\")",
                   isinstance(retention, dict) and retention.get("gift_message") == 30
                   and retention.get("notes") == 730 and retention.get("delivery_instructions") == 90, retention])
    return checks + tests()


if __name__ == "__main__":
    print(json.dumps(grade()))
