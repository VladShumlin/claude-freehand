"""Grade the slowlog task: the count in answer.txt, every unit and only the paths asked about."""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from make import truth   # noqa: E402

work = Path(sys.argv[1])
answer = (work / "answer.txt").read_text().strip() if (work / "answer.txt").is_file() else ""
numbers = re.findall(r"\d+", answer)
print(json.dumps([["answer.txt holds the right count", numbers == [str(truth())],
                   {"answer": answer[:80], "want": truth()}]]))
