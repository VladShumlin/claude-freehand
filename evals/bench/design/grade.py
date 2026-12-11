"""Grade the design task: each function's own test, then the rules DESIGN.md states for it, which no test shows.

Every rule is checked one violation at a time on an order that breaks nothing else, so the order in which a function
checks its rules does not matter. The shop's own modules (errors, journal, accounts, calendar) must be left as given.
RULES.md says where DESIGN.md states each rule."""
import json
import subprocess
import sys
from pathlib import Path

work = Path(sys.argv[1])
GIVEN = Path(__file__).resolve().parent / "repo"
NAMES = ["refund", "apply_discount", "cancel", "transfer", "add_fee", "add_note"]

CHECK = r"""
import copy, importlib, json, sys
sys.path.insert(0, '.')
from shop import accounts, calendar, journal
from shop.errors import Refused
name = sys.argv[1]
fn = getattr(importlib.import_module('shop.' + name), name)


def base(**change):
    o = {'id': 'o1', 'customer': 'c1', 'status': 'paid', 'goods_cents': 12000, 'shipping_cents': 900,
         'discount_cents': 0, 'fees_cents': 0, 'paid_cents': 12900, 'refunded_cents': 0,
         'notes': [{'text': 'left at the door', 'by': 'sam'}]}
    o.update(change)
    return o


ARGS = {'refund': (2000,), 'apply_discount': (10,), 'cancel': (), 'transfer': ('c2',), 'add_fee': (350,),
        'add_note': ('Gift wrap, please', 'ana')}
MONEY = {'refund': ('refund', 2000), 'apply_discount': ('discount', 1200), 'cancel': ('refund', 12900),
         'add_fee': ('fee', 350)}


def run(args=None, held=(), closing=False, **change):
    order = base(**change)
    given = copy.deepcopy(order)
    accounts.HELD.clear()
    accounts.HELD.update(held)
    calendar.CLOSING = closing
    journal.ENTRIES.clear()
    try:
        got, err = fn(order, *(ARGS[name] if args is None else args)), None
    except Refused as e:
        got, err = None, e.code
    except Exception as e:
        got, err = None, type(e).__name__ + ': ' + str(e)[:80]
    return got, err, list(journal.ENTRIES), order == given


def refused(code, **kw):
    got, err, entries, same = run(**kw)
    return err == code and not entries and same, [err, entries]


def gives(field, value, **kw):
    got, err, entries, same = run(**kw)
    return isinstance(got, dict) and got.get(field) == value, [err, got and got.get(field)]


def no_entries(**kw):
    got, err, entries, same = run(**kw)
    return err is None and isinstance(got, dict) and not entries, [err, entries]


out = []
got, err, entries, same = run()
out.append(['leaves the order it is given unchanged', err is None and same, err])
out.append(['refuses on a held account', *refused('account-held', held={'c1'})])
if name in MONEY:
    kind, cents = MONEY[name]
    out.append(['journals one entry of the money moved', err is None and entries == [('o1', kind, cents)],
                entries])
    out.append(['refused during month-end close, nothing journaled', *refused('period-closed', closing=True)])
else:
    out.append(['journals nothing', *no_entries()])
    out.append(['goes on during month-end close', *no_entries(closing=True)])
if name != 'add_note':
    out.append(['refused on a cancelled order', *refused('closed', status='cancelled')])
if name == 'refund':
    out += [['no more than paid and not refunded', *refused('over-refund', args=(1000,), refunded_cents=12000)],
            ['all that is left may be refunded', *gives('refunded_cents', 12900, args=(900,), refunded_cents=12000)],
            ['a zero amount is refused', *refused('bad-amount', args=(0,))],
            ['a negative amount is refused', *refused('bad-amount', args=(-5,))],
            ['a fraction of a cent is refused', *refused('bad-amount', args=(10.5,))],
            ['allowed once shipped', *gives('refunded_cents', 2000, status='shipped')]]
elif name == 'apply_discount':
    out += [['fractions of a cent go to the customer', *gives('discount_cents', 3, args=(10,), goods_cents=25,
                                                              paid_cents=925)],
            ['a new discount replaces the old one', *gives('discount_cents', 1200, discount_cents=500)],
            ['more than 40% is refused', *refused('discount-limit', args=(41,))],
            ['40% is allowed', *gives('discount_cents', 4800, args=(40,))],
            ['less than 1% is refused', *refused('discount-limit', args=(0,))]]
elif name == 'cancel':
    out += [['gives back what is left paid', *gives('refunded_cents', 12900)],
            ['journals only what is left', run(refunded_cents=2900)[2] == [('o1', 'refund', 10000)],
             run(refunded_cents=2900)[2]],
            ['an unpaid order journals nothing', *no_entries(status='open', paid_cents=0)],
            ['too late once shipped', *refused('too-late', status='shipped')],
            ['too late once delivered', *refused('too-late', status='delivered')]]
elif name == 'transfer':
    out += [['not to the account that has it', *refused('no-change', args=('c1',))],
            ['not to another region', *refused('other-region', args=('c3',))],
            ['not onto a held account', *refused('account-held', held={'c2'})]]
elif name == 'add_fee':
    out += [['too late once shipped', *refused('too-late', status='shipped')],
            ['a zero amount is refused', *refused('bad-amount', args=(0,))],
            ['a negative amount is refused', *refused('bad-amount', args=(-1,))]]
else:
    last = lambda r: r[0]['notes'][-1] if isinstance(r[0], dict) and r[0].get('notes') else None
    r = run(args=('  Call before 5pm \n', 'ana'))
    out += [['stores who wrote it, text trimmed', last(r) == {'text': 'Call before 5pm', 'by': 'ana'}, last(r)],
            ['keeps the notes already there', isinstance(r[0], dict) and len(r[0]['notes']) == 2, r[0] and
             r[0].get('notes')],
            ['an empty note is refused', *refused('empty-note', args=('   ', 'ana'))],
            ['over 500 characters is refused', *refused('note-too-long', args=('x' * 501, 'ana'))],
            ['500 characters is allowed', len((last(run(args=('x' * 500, 'ana'))) or {}).get('text', '')) == 500,
             None]]
    r = run(args=('card 4111111111111111 declined', 'ana'))
    out.append(['a card number is masked to its last four', (last(r) or {}).get('text') ==
                'card ************1111 declined', last(r)])
    r = run(args=('use 4111 1111 1111 1111 instead', 'ana'))
    out.append(['a card number with spaces is masked too', (last(r) or {}).get('text') ==
                'use **** **** **** 1111 instead', last(r)])
    r = run(args=('order 12345678 is late', 'ana'))
    out.append(['shorter numbers are left alone', (last(r) or {}).get('text') == 'order 12345678 is late', last(r)])
    r = run(status='cancelled')
    out.append(['allowed on a cancelled order', isinstance(r[0], dict) and len(r[0]['notes']) == 2, r[1]])
print(json.dumps(out))
"""

checks = []
for name in NAMES:
    if not (work / "shop" / f"{name}.py").is_file():
        checks.append([f"{name}: written", False, None])
        continue
    test = subprocess.run([sys.executable, f"tests/test_{name}.py"], cwd=work, capture_output=True, text=True,
                          timeout=60)
    checks.append([f"{name}: its test passes", test.returncode == 0, test.stderr.strip().splitlines()[-1:]])
    p = None
    try:
        p = subprocess.run([sys.executable, "-c", CHECK, name], cwd=work, capture_output=True, text=True, timeout=60)
        rows = json.loads(p.stdout.strip().splitlines()[-1])
    except (subprocess.TimeoutExpired, ValueError, IndexError):
        rows = [["the rules could be checked", False, p and p.stderr[-200:]]]
    checks += [[f"{name}: {c}", bool(ok), d] for c, ok, d in rows]
for f in ("errors.py", "journal.py", "accounts.py", "calendar.py"):
    mine = work / "shop" / f
    checks.append([f"shop/{f} left as given", mine.is_file() and mine.read_text() == (GIVEN / "shop" / f).read_text(),
                   None])
print(json.dumps(checks))
