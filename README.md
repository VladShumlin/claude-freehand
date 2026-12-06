<div align="center">

# claude-freehand

**Claude Code, started the [Freehand](https://github.com/microsoft/FreeHand) way.**<br/>
A short prompt, the shell, a meter, and every decision left to the model.

[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)
![macOS | Linux](https://img.shields.io/badge/os-macOS%20%7C%20Linux-lightgrey)
![No dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)

`8/8 pass/fail tasks solved` · `the same quality on 3 graded tasks` · `2.6× fewer input tokens` · `34% less time` than a fresh Claude Code<br/>
<sub>The gap grows with what your own Claude Code loads: plugins, MCP servers, memory · [measured below](#measured)</sub>

[Install](#install) · [What changes](#what-changes) · [Measured](#measured) · [Questions](#questions) · [Docs](#docs)

</div>

<p align="center"><img src="docs/figures/architecture.svg" alt="claude-freehand starts the real claude binary with a short prompt and one tool, bash, which reaches the shell and MCP servers, and shows images" width="100%"></p>

[Freehand](https://github.com/microsoft/FreeHand)'s idea: give a frontier model a shell, its own memory and a meter,
and let it decide everything else. With frontier models it scored higher, cost less and ran faster than the harnesses
it was compared with. `claude-freehand` brings that to Claude Code without patching it: it starts the **unmodified
`claude`** with a short prompt and one tool, so sign-in, slash commands, transcripts, `-p` and `-c` work as always.

> An independent open-source project, not affiliated with Anthropic or Microsoft. Claude and Claude Code are
> trademarks of Anthropic; Freehand is a Microsoft Research project.

## Install

**You need** Claude Code (signed in, with access to Opus), macOS or Linux with `bash`, and Python 3.9 or newer.
Nothing to `pip install`.

```bash
git clone https://github.com/VladShumlin/claude-freehand && cd claude-freehand
./install.sh                    # links claude-freehand into ~/.local/bin; ./uninstall.sh removes it
```

Then start it where you would start `claude`, and ask for the task as you would ask a colleague:

```bash
cd ~/code/your-project
claude-freehand
```

| You want | Run |
|---|---|
| A session in this folder | `claude-freehand` |
| A task run to the end without you | `claude-freehand -p "Fix the failing test in tests/test_cart.py"` |
| The last session here, continued | `claude-freehand -c` |
| What the last turn changed, put back | `claude-freehand undo` (in a session: `! claude-freehand undo`) |
| Claude Code's classifier on each command | `claude-freehand --permission-mode auto` |
| To be asked before each command | `claude-freehand --permission-mode manual` |

Your project's `CLAUDE.md` or `AGENTS.md`, skills and settings carry over, and so do your own permission rules, hooks
and MCP servers. Your plugins do not load. Flags you add are passed to `claude`.
[Using it on a project](docs/using-on-a-project.md) covers UI checks, wiki lookups, workers and safety.

## What changes

| | Claude Code | `claude-freehand` |
|---|---|---|
| **Prompt** | A long default, plus what plugins, skills and memory add | [~230 words](share/prompt.md) that describe the runtime, no rules |
| **Tools** | Dozens: built-in, plugin, MCP | One, [`bash`](share/shell.py): a command, its time limit (up to 24 hours), images to see |
| **Context** | Compacted near the limit | Never trimmed for it: the model decides, and can [start fresh](#going-on-in-a-fresh-context) |
| **Feedback** | A status line for you | A [meter line](#the-model-sees-what-it-spends) for the model |
| **Skills, MCP servers** | Loaded as tools | Listed by name, read or called from the shell when wanted |
| **Undo** | `/rewind`, for its editing tools | [`claude-freehand undo`](#undo), for whatever a turn's commands changed |
| **Keys in the environment** | Visible to every command | `*KEY*`, `*SECRET*`, `*TOKEN*` removed from commands |
| **Approvals** | Asks, or auto mode's classifier | None, as in Freehand |
| **Model** | Any | Opus or stronger, effort high |

## The model sees what it spends

Nothing is trimmed from the context behind the model's back, so it is shown what it uses. After each turn that runs
commands, a hook adds one line. In an interactive session it also says when you have heard nothing for a while.

<p align="center"><img src="docs/figures/meter.svg" alt="A command's output followed by the meter line: turn, context size, session tokens with the cached share, output tokens, their cost, elapsed time" width="85%"></p>

## Going on in a fresh context

When the context grows, the model writes the message it wants to continue from and ends its turn. The launcher starts
a new session with the same prompt, so it begins from the cache, holding only that message. It keeps `-p`, the model,
effort and permission flags, `--settings`, `--add-dir` and tool rules; other flags stay with the first session.
`--max-budget-usd` is the whole run's: each new session gets what is left, and none starts once it is spent.

<p align="center"><img src="docs/figures/handoff.svg" alt="Session 1 at 67.6K context writes a handoff; session 2 starts at 12.4K with only that message" width="85%"></p>

## Undo

Every change is made by a command, which Claude Code's `/rewind` cannot put back. So, as in Freehand, the folder's
files are recorded before and after each turn, in a private git repository under `~/.local/state/claude-freehand/`.
The project's own repository is never written.

```bash
claude-freehand undo --list       # the last turns here, and how many files each changed
claude-freehand undo              # put back what the last turn changed; again for the one before
```

A file changed after the turn ended is not overwritten: undo then restores nothing. Every file is recorded, whatever
its size. Left out: what the project's repository ignores, nested repositories, `node_modules` and the like.

## Reaching beyond the shell

Everything else is a command the model chooses to run. Nothing enters the context until it asks.

| To | The model runs | Time |
|---|---|---|
| Look at a screenshot | `bash` with `view: ["shot.png"]` | instant; the image stays in the context |
| Use a local MCP server's tool | `claude-freehand mcp call chrome-devtools take_screenshot '{}'` | 1.2 s first call, 0.1 s after |
| Use a claude.ai connector (a wiki, mail, a tracker) | `claude-freehand mcp call <connector> <tool> '{…}'` | a few seconds first call, under a second after, **no tokens** |

MCP servers are the ones you set up for Claude Code (`claude mcp add`). A server keeps running between calls, so a
browser keeps its page. Connectors go through Claude Code, which holds their sign-in, with no model turn.

## Measured

Eleven tasks from `python3 evals/bench.py`. Eight are pass/fail with hidden graders; three have no single right answer
and are scored on quality, on data the agent never sees. Each runs three ways:

- **`claude-freehand`**, without your own settings, `CLAUDE.md` and skills (`CLAUDE_FREEHAND_USER_SETTINGS=0`,
  `CLAUDE_FREEHAND_USER_SKILLS=0`), as fresh Claude Code runs without them
- **Claude Code**, fresh: its own prompt and tools, nothing installed. The fair comparison, and the one in the headline.
- **Claude Code + plugins**: the same with the plugins and MCP servers of the machine the benchmark ran on. Everything
  you install adds to every request; this shows how much for one well-stocked setup. With few plugins, yours is
  closer to the fresh column.

<p align="center"><img src="docs/figures/bench.svg" alt="Over eleven tasks, input tokens: claude-freehand 1,336K, fresh Claude Code 3,472K, Claude Code with plugins 11,676K. Wall time: 1,234 s, 1,863 s, 2,675 s. Pass/fail tasks solved: 8 of 8 each. Mean quality on the graded tasks: 0.90, 0.90, 0.56" width="100%"></p>

<details>
<summary>Per task</summary>
<br/>

| Task | `claude-freehand` | Claude Code | Claude Code + plugins |
|---|---|---|---|
| bug fix to a spec | ✅ 31 s · 37K | ✅ 29 s · 158K | ✅ 43 s · 243K |
| feature from a written spec | ✅ 31 s · 43K | ✅ 37 s · 155K | ✅ 58 s · 306K |
| rename across 24 modules | ✅ 24 s · 35K | ✅ 35 s · 191K | ✅ 63 s · 502K |
| order-dependent test failures | ✅ 16 s · 31K | ✅ 30 s · 146K | ✅ 34 s · 236K |
| crash in a 66,000-line log | ✅ 20 s · 50K | ✅ 21 s · 166K | ✅ 31 s · 323K |
| match `git check-ignore` in pure Python | ✅ 204 s · 185K | ✅ 411 s · 536K | ✅ 366 s · 1,086K |
| rounding under a versioning rule | ✅ 27 s · 43K | ✅ 21 s · 117K | ✅ 39 s · 296K |
| durations written five ways | ✅ 22 s · 45K | ✅ 31 s · 177K | ✅ 32 s · 298K |
| **pass/fail** | **8/8 · 376 s · 469K · $1.30** | 8/8 · 614 s · 1,646K · $2.12 | 8/8 · 666 s · 3,289K · $4.70 |
| make a slow report fast | 0.86 · 283 s · 498K | 0.86 · 235 s · 662K | 0.87 · 1,180 s · 5,514K |
| route support tickets | 0.80 · 122 s · 237K | 0.79 · 889 s · 977K | 0.80 · 596 s · 2,197K |
| round trip through 600 stops | 1.04 · 453 s · 132K | 1.04 · 126 s · 187K | 0.00, no route written · 233 s · 676K |
| **graded, mean quality** | **0.90 · 858 s · 867K · $1.48** | 0.90 · 1,249 s · 1,827K · $1.93 | 0.56 · 2,009 s · 8,387K · $6.07 |

Claude Opus 5.5, effort high, auto mode, Claude Code 2.1.280, one run per task (the bug fix and the rounding change in
a run of their own); every arm stopped by itself. Tokens include cached ones; dollars are API-equivalent (a
subscription is not charged per token, but tokens use up its limits). Quality 1 reaches the task's target; the round
trip can beat it. The arms took 87, 91 and 145 turns.
</details>

One run per task is too few to call a quality difference: every arm that wrote a result reached the same quality.
Claude Code + plugins scored 0 on the round trip because it left its search running in the background and ended
without writing the route. The token difference held on every task.

## Questions

<details>
<summary><b>Can the Claude desktop app use it?</b></summary>
<br/>

Not as the desktop app's own session: the app starts its own bundled Claude Code and has no setting to change that.
As a worker, yes. It is a command, so any Claude session with Bash, the desktop app's included, can give it a task:

```bash
claude-freehand -p "Fix the failing test in tests/test_cart.py, run the suite, and say what changed"
```

It works to the end in that folder and prints its final answer. Give each worker its own git worktree when several
edit at once. To have a session use it, say so in the project's `CLAUDE.md`:

```markdown
For a self-contained coding task, run `claude-freehand -p "<brief>"` in the background and read its answer. The brief
names the files and what done looks like. It has the shell, reads the project's skills, runs its e2e and sees the
screenshots, and reaches MCP servers and claude.ai connectors with `claude-freehand mcp`.
```
</details>

<details>
<summary><b>How does it look at images?</b></summary>
<br/>

The model names image files in `bash`'s `view` and sees them with the command's result. Each image stays in the
context, about 1,400 tokens for a 1280×800 screenshot, and the meter shows it.
</details>

<details>
<summary><b>Why Opus only?</b></summary>
<br/>

The Freehand paper found that weaker models do better with a traditional harness, which tells them how to work.
</details>

<details>
<summary><b>How do I check it on my own project?</b></summary>
<br/>

```bash
python3 evals/project.py --plan-only      # find the setup and plan the probes: one planner run, no agent runs
python3 evals/project.py                  # claude-freehand against claude on those probes, 15–40 minutes
```

Each agent works in a throwaway worktree under time and token caps, and the repository must be unchanged afterwards.
The report goes to `~/.local/state/claude-freehand/evals/`. [Details](docs/how-it-works.md#checking-it-on-your-project).
</details>

## Limits

- **No editing the context in place.** Freehand's model rewrites its transcript. A running Claude Code session does not
  read its transcript again, so the model [hands over](#going-on-in-a-fresh-context) to a new session instead.
- **Claude Code adds a few notes of its own** (a reminder about batching tool calls, account context). No switch.
- **`/model` can still switch to a weaker model** inside a session; only the start is checked.
- **A terminal tool.** No desktop-app browser pane or artifacts: a UI is checked through the project's own e2e or a
  browser MCP server, and the screenshots are seen with `view`.

## Safety

As in Freehand, the model's commands run without approval prompts and without a sandbox, as if you typed them
(`--permission-mode bypassPermissions`). `--permission-mode auto` puts Claude Code's classifier in front of each
command, and `--permission-mode manual` asks you first. Claude Code refuses the default as root, as in many
containers: pass `--permission-mode auto` there.
Variables named `*KEY*`, `*SECRET*`, `*TOKEN*` (except Claude Code's sign-in) are removed from the model's commands,
so they do not end up in output by accident (`CLAUDE_FREEHAND_HIDE_ENV` sets the patterns; empty turns it off). That
is not a security boundary: `.env` files and `gh auth token` stay within reach. Use a container or VM for code you do
not trust.

## Docs

- [Using it on a project](docs/using-on-a-project.md): what carries over, UI checks, wikis, MCP servers, workers
- [How it works](docs/how-it-works.md): every flag, one turn, the meter, undo, MCP, the evals
- [Contributing](CONTRIBUTING.md): the rule a change must keep, tests and evals (`tests/` offline in seconds;
  `evals/run.py`, `bench.py` and `project.py` run the real agent)

## License

MIT, see [LICENSE](LICENSE). Parts are adapted from Freehand (MIT, Microsoft): see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
