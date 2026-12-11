#!/usr/bin/env python3
"""For evals: the launcher's prompt on stdin, without the parts CLAUDE_FREEHAND_DROP names (comma-separated), on
stdout. A part is a paragraph, known by how it starts, or a sentence or phrase, known by its words. Measuring what a
part changes means running the same scenarios with and without it.

  drop.py --list        the names of the parts"""
import os
import re
import sys

E = re.escape
PARAGRAPHS = {                       # name: a pattern for how the paragraph starts
    "opening": E("You are a coding agent."),
    "tool": E("Tool: bash."),
    "context": E("Your context is this conversation."),
    "meter": E("After each turn in which you run commands"),
    "ending": E("When the task is done, reply without calling a tool"),
    "today": E("Today: "),
    "workers": r"`\S*claude-freehand -p",
    "handoff": E("Your conversation is recorded in"),
    "logs": E("This run's log is in"),
    "env": E("Environment variables whose names match"),
    "progress": E("The person sees your commands"),
    "interactive": E("This is an interactive session with a person."),
    "deadline": E("This run has a deadline:"),
}
PHRASES = {                          # name: a pattern for the words left out
    "kept": E(" Every command's output is also kept whole in a file, and the result of a long one names it, so any "
              "part of it can be read again later without running the command again."),
    "best-effort": E(", giving it your best effort"),
    "goal": E(" Your goal is to complete the task as efficiently and accurately as possible, giving it your best "
              "effort."),
    "time-left": E(" When a headless run that no other run started ends a session with more than two minutes and a "
                   "tenth of its time left, the framework resumes that session once with the time left; its next reply "
                   "without a tool call ends the run."),
    "commits": E(" The meter names each change since this run started, by another claude-freehand run in this "
                 "repository or in a commit on another branch, to a file this run has changed or to one that a file it "
                 "changed names; and another run working in this same folder."),
    "history": r" `\S*claude-freehand --history " + E("<words>` prints, newest first, the messages of the earlier "
                                                       "sessions in this repository and its worktrees that hold all "
                                                       "the words, each with its file and line."),
    "report": r" `\S*claude-freehand --report " + E('"<text>"` records a problem for the person in this run\'s log, '
                                                     "such as a missing file, a refused command or a tool that fails; "
                                                     "the run's summary lists it."),
    "wait": E(" The meter line comes only when a command returns, so a command that sleeps learns nothing until it "
              "ends; `") + r"\S*claude-freehand" + E(" --wait [seconds]` returns as soon as one of this run's workers "
                                                     "or jobs ends, saying which, or when the seconds pass (100 by "
                                                     "default) or the deadline does."),
}


def drop(prompt: str, names: list) -> str:
    unknown = [n for n in names if n not in PARAGRAPHS and n not in PHRASES]
    if unknown:
        raise SystemExit(f"drop.py: no part named {', '.join(unknown)}; the parts: "
                         f"{', '.join([*PARAGRAPHS, *PHRASES])}")
    for n in names:
        if n in PHRASES:
            prompt = re.sub(PHRASES[n], "", prompt)
    starts = [PARAGRAPHS[n] for n in names if n in PARAGRAPHS]
    return "\n\n".join(p for p in prompt.split("\n\n") if not any(re.match(x, p) for x in starts))


if __name__ == "__main__":
    if sys.argv[1:] == ["--list"]:
        print("\n".join([*PARAGRAPHS, *PHRASES]))
    else:
        names = [n.strip() for n in os.environ.get("CLAUDE_FREEHAND_DROP", "").split(",") if n.strip()]
        sys.stdout.write(drop(sys.stdin.read(), names))
