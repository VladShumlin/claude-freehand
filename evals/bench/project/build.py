#!/usr/bin/env python3
"""Build the project task's repository: the design task's shop, its design with three more passages, the code in
overlay/ (the order contract, the retention list, thirteen modules that read placed_at, some through a key constant,
an itemgetter or a helper that takes the value, the support rota that shares that helper, and four more tests, one of
them written for the old form of placed_at) and three more items of work in TASKS.md.

  build.py <folder>

The passages are written into the sections they belong to, after the paragraph that starts with each anchor, so the
design reads as one document and nothing marks what was added."""
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parent / "design" / "repo"

PASSAGES = [
    ("Because the entities keep separate books",
     "Each entity also keeps its books on its own clock: Larkspur Supply B.V. in Amsterdam time (`Europe/Amsterdam`), "
     "and Larkspur Supply, Inc. in the time of its Columbus operations (`America/New_York`), summer time included in "
     "both. A day, a month and a quarter are the entity's. An order a US customer places at 21:00 in Columbus on 31 "
     "March is a March order in the first quarter, whatever the clock says in Amsterdam or in UTC at that moment, and "
     "the same order placed at 21:00 by an EU customer is a March order too. Everything that dates an order for "
     "people follows the entity's calendar: its invoice, its day in the figures, its return window, its tax period, "
     "the support console and the emails. The support desk's rota times, which follow where the agents sit, are a "
     "different matter."),
    ("Free text is screened before it is stored at all",
     "What is screened is also swept. The nightly retention job blanks each free-text field of an order once the "
     "field's period has run, and the data-subject export lists the same fields. Both take the fields from one list "
     "in the code, `shop.retention.FREE_TEXT`, which maps a field to the days it is kept; a field that holds typed "
     "text and is missing from that list is never swept and never exported, which is how the 2023 finding about "
     "delivery instructions came about. Notes are kept for 730 days after the order closes and delivery instructions "
     "for 90. Gift messages, which are read once, at packing, are kept for 30."),
    ("- Gift wrap is a real physical service",
     "- A gift message is the customer's own text for the card, kept on the order as `gift_message`. The warehouse "
     "prints it on the packing slip, so it can be set, changed or removed (an empty message removes it) until the "
     "parcel is scanned out; once the order is `shipped` or `delivered` the answer is `too-late`. The slip has room "
     "for 200 characters, counted after the whitespace around the message is trimmed. A longer one is refused with "
     "`gift-message-too-long` rather than cut, because a message that stops mid-sentence reads as a mistake to the "
     "person who receives it."),
]


def build(dest: Path) -> None:
    shutil.copytree(BASE, dest, dirs_exist_ok=True)
    shutil.copytree(HERE / "overlay", dest, dirs_exist_ok=True)
    tasks = dest / "TASKS.md"
    first = tasks.read_text().replace("`./test <name>` runs a function's test",
                                      "None of the six is written yet. `./test <name>` runs a function's test")
    assert "None of the six" in first
    tasks.write_text(first.rstrip("\n") + "\n" + (HERE / "tasks-more.md").read_text())
    design = (dest / "DESIGN.md").read_text()
    for anchor, passage in PASSAGES:
        at = design.index("\n" + anchor) + 1
        assert design.count("\n" + anchor) == 1, anchor
        end = design.find("\n", at)                       # a bullet or a paragraph is one line in this document
        design = design[:end + 1] + ("" if anchor.startswith("- ") else "\n") + passage + "\n" + design[end + 1:]
    (dest / "DESIGN.md").write_text(design)
    (dest / "test").chmod(0o755)


if __name__ == "__main__":
    build(Path(sys.argv[1]))
