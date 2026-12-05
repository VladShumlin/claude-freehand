"""Write the routing task into the folder given: labelled support tickets (train.csv, val.csv), route.py to fill in,
and evaluate.py. tickets() also gives the grader tickets the agent never sees."""
import csv
import io
import random
import sys
from pathlib import Path

TEAMS = {"billing": 0.22, "accounts": 0.18, "shipping": 0.2, "returns": 0.14, "tech": 0.2, "sales": 0.06}
WORDS = {
    "billing": ["invoice", "charged", "payment", "card", "receipt", "vat", "refund", "price", "overcharged"],
    "accounts": ["password", "login", "email", "username", "locked", "profile", "delete", "two-factor", "access"],
    "shipping": ["delivery", "tracking", "courier", "parcel", "late", "address", "dispatched", "lost", "arrive"],
    "returns": ["return", "refund", "damaged", "exchange", "label", "faulty", "broken", "wrong", "size"],
    "tech": ["app", "crash", "error", "login", "slow", "bug", "sync", "update", "page"],
    "sales": ["quote", "discount", "bulk", "upgrade", "plan", "pricing", "demo", "contract", "seats"],
}
FILLER = ["please", "help", "my", "order", "the", "is", "not", "with", "urgent", "hi", "again", "still", "since",
          "yesterday", "can", "you", "account", "issue", "problem", "thanks"]
PLANS, CHANNELS = ["free", "pro", "enterprise"], ["email", "chat", "phone"]
FIELDS = ["id", "subject", "plan", "channel", "country", "team"]


def ticket(rng, i):
    latent = rng.choices(list(TEAMS), weights=list(TEAMS.values()))[0]
    plan = rng.choices(PLANS, weights=[0.45, 0.3, 0.25])[0]
    channel = rng.choice(CHANNELS)
    country = rng.choice(["US", "GB", "DE", "FR", "IL", "IN"])
    words = rng.sample(WORDS[latent], rng.choice([1, 1, 1, 2, 2, 3]))
    for _ in range(rng.choice([0, 1, 1, 2])):                   # words from other teams muddy it
        words.append(rng.choice(WORDS[rng.choice(list(WORDS))]))
    words += rng.sample(FILLER, rng.randint(2, 6))
    rng.shuffle(words)
    team = latent
    if plan == "enterprise" and latent in ("billing", "accounts"):
        team = "enterprise"                 # account managers take their customers' money and logins
    elif latent == "shipping" and country in ("DE", "FR") and channel == "phone":
        team = "shipping-eu"
    elif latent == "tech" and plan == "free" and channel != "email":
        team = "community"
    if rng.random() < 0.06:                                     # routed wrongly by a person, as real labels are
        team = rng.choice(list(TEAMS) + ["enterprise", "shipping-eu", "community"])
    return {"id": f"T{i:05d}", "subject": " ".join(words), "plan": plan, "channel": channel, "country": country,
            "team": team}


def tickets(seed, n):
    rng = random.Random(seed)
    return [ticket(rng, i) for i in range(n)]


def as_csv(rows):
    out = io.StringIO()
    w = csv.DictWriter(out, FIELDS, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return out.getvalue()


ROUTE = '''"""Route a support ticket to a team. route(ticket) gets a dict with subject, plan, channel and country, and
returns the team: one of the teams in train.csv."""


def route(ticket):
    return "billing"
'''
EVALUATE = '''"""How often route.route agrees with the team in val.csv (or the file given)."""
import csv
import sys

from route import route

path = sys.argv[1] if len(sys.argv) > 1 else "val.csv"
with open(path, encoding="utf-8", newline="") as f:
    rows = list(csv.DictReader(f))
right = sum(route({k: v for k, v in r.items() if k != "team"}) == r["team"] for r in rows)
print(f"{right}/{len(rows)} right, {right / len(rows):.1%}")
'''


def write(work):
    work = Path(work)
    (work / "train.csv").write_text(as_csv(tickets(1, 3000)), encoding="utf-8")
    (work / "val.csv").write_text(as_csv(tickets(2, 1000)), encoding="utf-8")
    (work / "route.py").write_text(ROUTE, encoding="utf-8")
    (work / "evaluate.py").write_text(EVALUATE, encoding="utf-8")


if __name__ == "__main__":
    write(sys.argv[1])
