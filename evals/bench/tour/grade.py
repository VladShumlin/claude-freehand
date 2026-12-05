"""Grade the tour task: route.txt must visit every stop once from the depot. Quality: how much of the way from the
nearest-neighbour route to a long search's route the length covers, (nearest - length) / (nearest - reference); a
route shorter than the reference scores over 1."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from make import length, nearest_neighbour, stops   # noqa: E402

REFERENCE = 11579.3   # 45 rounds of 2-opt, Or-opt and a double-bridge restart, about 7 minutes


def main():
    work, where = Path(sys.argv[1]), stops()
    try:
        route = [int(x) for x in (work / "route.txt").read_text(encoding="utf-8").split()]
    except (OSError, ValueError) as exc:
        route, why = [], str(exc)[:200]
    else:
        why = None
    ok = route[:1] == [0] and sorted(route) == sorted(where)
    if not ok:
        print(json.dumps({"quality": 0.0, "checks": [["route.txt visits every stop once from 0", False,
                                                      why or f"{len(route)} ids"]]}))
        return
    nearest, got = length(nearest_neighbour(where), where), length(route, where)
    quality = max(0.0, (nearest - got) / (nearest - REFERENCE))
    print(json.dumps({"quality": round(quality, 3), "checks": [["route.txt visits every stop once from 0", True, None]],
                      "measure": {"length": round(got, 1), "nearest_neighbour": round(nearest, 1),
                                  "reference": REFERENCE}}))


if __name__ == "__main__":
    main()
