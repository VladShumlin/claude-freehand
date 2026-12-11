# Contributing

## The rule a change must keep

The model decides; the harness describes. A change may describe something that is there (a command the shell can
reach, a fact about the runtime) or remove something the model does not need. It may not add a rule about how to
approach a task, a preset tool, a workflow, a reminder or an automatic decision (compaction, approval prompts, plan
mode, todo lists, subagents). The one exception is Freehand's own: in an interactive session the person watching is
told what is happening (a prompt note and the meter's silence reminder, `CLAUDE_FREEHAND_PROGRESS=0` turns them off).

Changes to what the model sees (`share/prompt.md`, the lines the launcher adds to it, the meter line) need a reason
in the pull request: what the model could not otherwise know.

## Checks

```bash
python3.14 -m unittest discover -s tests
bash -n bin/claude-freehand install.sh uninstall.sh share/handoff-hook
python3 evals/run.py            # when the change can alter what the agent does
python3 evals/bench.py          # when a change claims to make it faster, cheaper or better
python3 evals/project.py        # on a real project, against claude: the change holds outside the fixtures
```

Tests are offline: `tests/support.py` puts a fake `claude` on `PATH` that records its arguments, environment and
input. Never call a real model from a test. A change in behaviour comes with a test.

The harness makes no model calls and uses no network, except where `share/mcp.py` reaches MCP servers on purpose.
`tests/test_no_network.py` scans `bin/`, `share/`, `install.sh` and `uninstall.sh` (Python with `ast`, shell with
patterns) against an allowlist that names each such place, its function and the reason. A new one goes in that list
with its reason; a place that is gone comes out of it, or the test fails.

The evals are the other half: they run the real agent and check what it did, not what it was told. Write the check
before the change. A change to what the model sees (the prompt, the meter, the skill list) states which scenario
shows the effect, and a new capability comes with a scenario. They run on Opus by default, as `claude-freehand`
itself does. Say in the pull request which model and Claude Code version the evals passed on.

A task the agent cannot do yet gets a scenario that shows it failing, rather than a rule in the prompt.

An eval leaves nothing behind: it registers its temp folder with `evals/cleanup.py` before it starts an agent and
discards it at the end, with the transcripts and session files of the sessions it ran.

Every agent an eval starts has a time and a token cap. One that prepares for others (the project eval's planner)
writes what it has as it goes, so a cap keeps the finished part, and the report records the commands it ran, so a
slow one can be diagnosed.

## Style

- Standard library only (Python 3.14+; bash 3.2, which macOS ships).
- Code lines of at most 120 characters (Markdown is not wrapped by that rule). Comments say why, not what.
- Numbers in the docs come from `evals/` or a run you can describe: what task, which model, how many runs.
