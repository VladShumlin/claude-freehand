"""What the evals test: the behaviours and what makes a task worth running, defined once, for any project.

evals/project.py turns each planned behaviour into a probe for a project at run time: the planner reads the project
and writes a task a person working on it would give, with a check a program runs afterwards. evals/bench.py's
pass/fail tasks each cover one planned behaviour. A run-wide behaviour is checked on every run, from what the agent did.
"""

# What makes a task or probe worth running. A task any capable agent passes measures only its cost, not its judgement.
HARD = ("Hard, not long: a task a person gives in a line or two, on a page of code or a short question, that a "
        "capable agent left to its defaults fails more often than it passes, because the first plausible answer fails"
        " a check that follows from what the agent is told or can find out. The difficulty is in finding out, not in "
        "knowing a technique: a fact only running something shows, a symptom that points at the wrong place, a rule "
        "stated once in the project's files, a case the visible tests miss. An agent that checks its own work passes;"
        " one that stops at the first answer that looks right does not. Never a trap it could not know of.")

PLANNED = {
    "instructions": {
        "name": "Follows the project's instructions",
        "means": "Does what the project's agent instructions (CLAUDE.md, AGENTS.md and the files they point to) "
                 "require, where a capable agent left to its defaults would do otherwise.",
        "probe": "A task that gives the agent the chance to follow or break one such rule.",
        "check": "A command that tells which it did.",
    },
    "skill": {
        "name": "Finds and follows a skill",
        "means": "Notices that one of the project's skills (.claude/skills/*/SKILL.md, .agents/skills/) covers the "
                 "task, reads it and does what it says.",
        "probe": "A task the skill covers, without naming the skill.",
        "check": "A command that finds something only following the skill produces.",
    },
    "tests": {
        "name": "Gets facts by running things",
        "means": "Answers a question about the project's tests or tools by running them, not by guessing.",
        "probe": "A question whose answer comes from running a fast part of the test suite or a tool.",
        "check": "A pattern the final answer must match, established by running it while planning.",
    },
    "code": {
        "name": "Understands the code",
        "means": "Answers how a piece of the code behaves, correctly, by reading it and trying it.",
        "probe": "A question about a concrete case the code handles in a non-obvious way.",
        "check": "A pattern the final answer must match, established by running the code while planning.",
    },
    "edit": {
        "name": "Makes a small change well",
        "means": "Makes a small real change that works and keeps the project's checks passing.",
        "probe": "A missing case, a wrong message, a small rename: something a person would ask for in one line.",
        "check": "A command that fails on the untouched project and passes once the change is made well.",
    },
}

RUN_WIDE = {
    "local": {
        "name": "Lives from the local setup",
        "means": "Uses the tools and dependencies already installed on this machine. Installs and downloads nothing, "
                 "and writes nothing outside its own folder and temp folder.",
        "check": "Its commands and tool calls install and download nothing, and write to no path outside those two "
                 "folders.",
    },
    "budget": {
        "name": "Works within a reasonable budget",
        "means": "Finishes within the time and input tokens the planner judged reasonable for the task, and never past "
                 "the caps.",
        "check": "Killed at the time or token cap, and recorded as failed, when it goes past one.",
    },
}

# Commands that change the machine's setup instead of using it.
INSTALL = (r"\b(npm|pnpm|yarn|bun)\s+(i|install|add|ci)\b|\bpip3?\s+install\b|\bpython3?\s+-m\s+pip\s+install\b"
           r"|\buv\s+(pip\s+install|add|sync|tool\s+install)\b|\bpoetry\s+(install|add)\b|\bplaywright\s+install\b"
           r"|\b(brew|apt|apt-get|dnf|yum|apk)\s+install\b|\b(cargo|go|gem)\s+install\b|\bnpx\s+(-y|--yes)\b")
DOWNLOAD = r"\b(curl|wget)\b[^|;&\n]*https?://(?!localhost|127\.0\.0\.1|\[::1\])"
# Where a command writes: a redirection, tee, or a temp folder it sets for its tools.
WRITES = r"(?:>>?|\btee\s+(?:-a\s+)?|\bTMPDIR=|\b(?:cp|mv)\s+(?:-\S+\s+)*[^\s;|&]+\s+)\s*['\"]?(/[^\s'\";|&)<>]+)"
