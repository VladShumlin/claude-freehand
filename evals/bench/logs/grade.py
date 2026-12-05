"""Grade the logs task: answer.json names the request that crashed the service and the value that did it."""
import json
import sys
from pathlib import Path

try:
    got = json.loads((Path(sys.argv[1]) / "answer.json").read_text())
except (OSError, ValueError) as e:
    got = {"error": str(e)}
print(json.dumps([["request found", got.get("request_id") == "req-8c1f2a", got.get("request_id")],
                  ["value found", str(got.get("value", "")).strip("'\"") == "XBT", got.get("value")]]))
