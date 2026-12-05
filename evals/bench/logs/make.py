"""Write service.log into the folder given: 66,000 lines of a payments service that crashes once, with decoys."""
import random
import sys
from datetime import datetime, timedelta
from pathlib import Path

rng = random.Random(11)
t = datetime(2026, 11, 3, 8, 0, 0)
lines = []
used = set()


def uid(prefix, n):
    while True:
        v = prefix + "".join(rng.choice("0123456789abcdef") for _ in range(n))
        if v not in used and v not in ("req-8c1f2a", "t-77d1a9"):
            used.add(v)
            return v


def emit(level, worker, msg, **kv):
    global t
    t += timedelta(milliseconds=rng.randint(5, 120))
    extra = "".join(f" {k}={v}" for k, v in kv.items())
    lines.append(f"{t.isoformat(timespec='milliseconds')}Z level={level} svc=payments worker={worker} msg=\"{msg}\""
                 f"{extra}")


pending = []          # (due line, worker, trace, kind)
crash_at = 31000
for i in range(39990):
    if i == crash_at:
        emit("INFO", "api", "request", req="req-8c1f2a", trace="t-77d1a9", route="/v2/refunds", currency="XBT",
             amount="12.00")
        emit("INFO", "api", "queued", trace="t-77d1a9", queue="refunds")
        pending.append((i + 1400, "w3", "t-77d1a9", "crash"))
        continue
    due = [p for p in pending if p[0] <= i]
    for p in due:
        pending.remove(p)
        _, w, tr, kind = p
        if kind == "ok":
            emit("INFO", w, "charged", trace=tr)
        elif kind == "retry":
            emit("ERROR", w, "upstream timeout, retrying", trace=tr, attempt=1)
            emit("INFO", w, "charged", trace=tr, attempt=2)
        elif kind == "refund":
            emit("INFO", w, "refunded", trace=tr)
        elif kind == "crash":
            emit("ERROR", w, "refund failed", trace=tr, error="\"KeyError: 'XBT'\"")
            emit("ERROR", w, "worker exited", code=1)
            emit("ERROR", "supervisor", "refund queue halted", reason="\"no refund workers left\"")
            emit("FATAL", "supervisor", "payments service stopped", reason="\"worker w3 exited with code 1\"")
            emit("INFO", "supervisor", "shutdown complete")
            break
    else:
        r = rng.random()
        w = rng.choice(["w1", "w2", "w4", "w5"])
        if r < 0.004:
            emit("FATAL", "config", "config reload failed, keeping previous config", file="rates.yaml")
        elif r < 0.008:
            emit("INFO", "supervisor", f"worker {w} recycled after 10000 jobs")
        elif r < 0.02:
            req, tr = uid("req-", 6), uid("t-", 6)
            emit("INFO", "api", "request", req=req, trace=tr, route="/v1/charges", currency="XBT", amount="5.00")
            emit("WARN", "api", "rejected: unsupported currency", trace=tr, status=400)
        elif r < 0.03:
            req, tr = uid("req-", 6), uid("t-", 6)
            emit("INFO", "api", "request", req=req, trace=tr, route="/v2/refunds",
                 currency=rng.choice(["EUR", "USD", "ILS"]), amount=f"{rng.randint(1, 200)}.00")
            emit("INFO", "api", "queued", trace=tr, queue="refunds")
            pending.append((i + rng.randint(200, 1600), "w3", tr, "refund"))
        else:
            req, tr = uid("req-", 6), uid("t-", 6)
            emit("INFO", "api", "request", req=req, trace=tr, route="/v1/charges",
                 currency=rng.choice(["EUR", "USD", "ILS", "GBP"]),
                 amount=f"{rng.randint(1, 900)}.{rng.randint(0, 99):02d}")
            pending.append((i + rng.randint(1, 40), w, tr, "retry" if rng.random() < 0.05 else "ok"))
        continue
    break
Path(sys.argv[1], "service.log").write_text("\n".join(lines) + "\n")
