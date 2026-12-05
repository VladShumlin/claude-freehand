"""Write app.log for the slowlog task into the folder given; truth() gives the grader the answer."""
import random
import sys
from decimal import Decimal
from pathlib import Path

PATHS = ["/api/orders", "/api/orders", "/api/orders?page={n}", "/api/orders/{n}", "/api/orders/{n}/items",
         "/api/orders-export", "/api/orders-export?since={n}", "/api/users/{n}", "/api/order/{n}", "/health"]
UNITS = [("ms", "1"), ("s", "1000"), ("us", "0.001"), ("µs", "0.001"), ("μs", "0.001")]


def lines():
    """(text, path, milliseconds as a Decimal) per line; path and milliseconds are None for lines that are not
    requests."""
    rng = random.Random(41)
    out = []
    for i in range(30_000):
        stamp = f"2026-11-03T{8 + i // 3600 % 12:02d}:{i // 60 % 60:02d}:{i % 60:02d}.{rng.randint(0, 999):03d}Z"
        if rng.random() < 0.08:
            ms = rng.choice([40, 260, 900])
            out.append((f"{stamp} DEBUG db select from orders where id={rng.randint(1, 9999)} dur={ms}ms", None, None))
            continue
        path = rng.choice(PATHS).format(n=rng.randint(1, 9999))
        ms = rng.choice([rng.uniform(1, 240), rng.uniform(1, 2000), 250, 250, rng.uniform(250.01, 251)])
        unit, scale = rng.choice(UNITS)
        value = ms / float(scale)
        shown = f"{value:.6g}" if unit != "ms" else (f"{value:.1f}" if value % 1 else f"{value:.0f}")
        ms = Decimal(shown) * Decimal(scale)       # exact, as the log says it
        method = rng.choice(["GET", "GET", "POST"])
        out.append((f"{stamp} INFO req=r-{i:05d} {method} {path} status={rng.choice([200, 200, 201, 404, 500])} "
                    f"dur={shown}{unit}", path, ms))
    return out


def truth():
    return sum(1 for _, path, ms in lines()
               if path and (path.split("?")[0] == "/api/orders" or path.startswith("/api/orders/")) and ms > 250)


if __name__ == "__main__":
    work = Path(sys.argv[1])
    work.mkdir(parents=True, exist_ok=True)
    (work / "app.log").write_text("\n".join(text for text, _, _ in lines()) + "\n", encoding="utf-8")
