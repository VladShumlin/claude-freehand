<div align="center">

# claude-freehand

**The bitter lesson for agents, adapted to Claude Code: a shell, no rules.**<br/>
Built for big projects and multi-agent setups.

[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
![Python 3.14+](https://img.shields.io/badge/python-3.14%2B-blue)
![macOS | Linux](https://img.shields.io/badge/os-macOS%20%7C%20Linux-lightgrey)
![No dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)

`9/9 tasks solved` · `3.2× fewer input tokens` · `46% less time` than a fresh Claude Code · [measured](#measured)

</div>

<p align="center"><img src="docs/figures/architecture.svg" alt="claude-freehand starts the real claude binary with a short prompt and one tool, bash, which reaches the shell and MCP servers, and shows images" width="100%"></p>

[Freehand](https://github.com/microsoft/FreeHand) found that frontier models do better when the harness decides less:
a shell, a meter, and the rest left to the model. `claude-freehand` brings that to Claude Code without patching it. It
starts the **unmodified `claude`** with a ~300-word prompt and one `bash` tool, so your sign-in (subscription
included), slash commands, `-p` and `-c` work as always.

> An independent project, not affiliated with Anthropic or Microsoft.

## Install

Needs Claude Code signed in with Opus access, macOS or Linux with `git`, and Python 3.14+; nothing to `pip install`
([details](docs/features.md#requirements-and-commands)).

```bash
git clone https://github.com/VladShumlin/claude-freehand && cd claude-freehand && ./install.sh
```

```bash
claude-freehand                                   # a session, where you would start claude
claude-freehand -p "Fix the failing test"         # a task run to the end
claude-freehand --max-minutes 30 --done "make test" -p "…"   # with a time and a check that must pass
claude-freehand undo                              # put back what the last turn changed
```

When a run ends, it says what it cost against Claude Code, for example:
`claude-freehand: $1.62, 11 min; ~52% cheaper and 13% faster than Claude Code (est.)`

## What changes

| | Claude Code | `claude-freehand` |
|---|---|---|
| **Prompt** | Long, plus plugins, skills, memory | [~300 words](share/prompt.md) describing the runtime, no rules |
| **Tools** | Dozens | One: [`bash`](share/shell.py), which also reaches MCP servers and shows images |
| **Context** | Compacted near the limit | Never trimmed; the model hands over to a fresh session when it chooses |
| **Feedback** | A status line for you | A meter for the model: context, cost, time left, workers, machine load |
| **Parallel work** | Subagents | Workers: `claude-freehand -p` runs the model starts itself, each in its own worktree |
| **Approvals** | Asks, or auto mode | None by default; your `Bash(...)` deny rules still apply |
| **Model** | Any | Opus or stronger |

Your `CLAUDE.md`, skills, settings, hooks and MCP servers carry over; plugins do not load.
[Features](docs/features.md) covers the meter, handoff, workers, undo and MCP.

## Measured

Twelve tasks from `evals/bench.py`, against fresh Claude Code and Claude Code with plugins: nine pass/fail with hidden
graders, three scored on quality. Claude Opus 5.5, one run per task.

<p align="center"><img src="docs/figures/bench.svg" alt="Over twelve tasks, input tokens: claude-freehand 1,722K, fresh Claude Code 5,532K, Claude Code with plugins 10,508K. Wall time: 1,260 s, 2,320 s, 2,644 s. Pass/fail tasks solved: 9, 8 and 9 of 9. Mean quality on the three graded tasks: 0.91, 0.89, 0.90" width="100%"></p>

Per task results and the behaviour evals are in [Features](docs/features.md#measured).

## Safety

Commands run without approval prompts or a sandbox, as if you typed them. `--permission-mode auto` puts Claude Code's
classifier in front of each one; `--permission-mode manual` asks you. Variables named `*KEY*`, `*SECRET*`, `*TOKEN*`
are removed from commands, but that is not a security boundary: use a container for code you do not trust.
[Deny rules](docs/how-it-works.md#deny-rules) cover commands run indirectly (`bash -c`, `eval`, inline code), not
scripts in files.

## Docs

- [Features](docs/features.md): the meter, handoff, workers, undo, MCP, results, questions, limits
- [Using it on a project](docs/using-on-a-project.md): what carries over, UI checks, wikis, workers
- [How it works](docs/how-it-works.md): every flag, one turn, the evals
- [Contributing](CONTRIBUTING.md)

MIT, see [LICENSE](LICENSE). Parts adapted from Freehand (MIT, Microsoft): [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
