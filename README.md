<div align="center">

# claude-freehand

**Claude Code, started the [Freehand](https://github.com/microsoft/FreeHand) way.**<br/>
A short prompt, the shell, a meter, and every decision left to the model.

[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
![Python 3.14+](https://img.shields.io/badge/python-3.14%2B-blue)
![macOS | Linux](https://img.shields.io/badge/os-macOS%20%7C%20Linux-lightgrey)
![No dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)

`9/9 tasks solved` · `3.2× fewer input tokens` · `46% less time` than a fresh Claude Code<br/>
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

**You need** Claude Code (signed in, with access to Opus), macOS or Linux with `bash`, `git` and a full `ps` (procps on Linux; BusyBox's lacks `lstart`), and Python 3.14 or newer (as `python3` or `python3.14` on PATH, or named by `CLAUDE_FREEHAND_PYTHON`).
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
| The same, with a time the model counts down to | `claude-freehand --deadline 11:00 -p "…"` (or `--max-minutes 30`) |
| The same, with your check run on the finished work | `claude-freehand --done "make test" -p "…"`: a failure goes back to the session, 3 times at most |
| What earlier sessions in this repository found | `claude-freehand --history rounding ledger`: their messages holding all the words, newest first, with file and line |
| The last session here, continued | `claude-freehand -c` |
| What the last turn changed, put back | `claude-freehand undo` (in a session: `! claude-freehand undo`) |
| Claude Code's classifier on each command | `claude-freehand --permission-mode auto` |
| To be asked before each command | `claude-freehand --permission-mode manual` |

Your project's `CLAUDE.md` or `AGENTS.md`, skills and settings carry over, and so do your own permission rules, hooks
and MCP servers. Your `Bash(...)` deny rules are applied by freehand's `bash` itself (Claude Code applies them only to its own Bash tool), to each command and to one run from inside another (`bash -c`, `eval`, `$(…)`, an interpreter's inline code), though not for one in a script file or built at run time ([details](docs/how-it-works.md#deny-rules)). Your plugins do not load. Flags you add are passed to `claude`.
[Using it on a project](docs/using-on-a-project.md) covers UI checks, wiki lookups, workers and safety.

## What changes

| | Claude Code | `claude-freehand` |
|---|---|---|
| **Prompt** | A long default, plus what plugins, skills and memory add | [~300 words](share/prompt.md) that describe the runtime, no rules |
| **Tools** | Dozens: built-in, plugin, MCP | One, [`bash`](share/shell.py): a command, its time limit (up to 24 hours), images to see |
| **Context** | Compacted near the limit | Never trimmed for it: the model decides, and can [start fresh](#going-on-in-a-fresh-context) |
| **Feedback** | A status line for you | A [meter line](#the-model-sees-what-it-spends) for the model: context, tokens, cost, time, and the time left, workers, jobs, and other runs' overlapping changes, when there are |
| **Skills, MCP servers** | Loaded as tools | Listed by name, read or called from the shell when wanted |
| **Parallel work** | Subagents, as tools | Commands with `&`, and [workers](#time-and-workers): `claude-freehand -p` runs the model starts itself |
| **Undo** | `/rewind`, for its editing tools | [`claude-freehand undo`](#undo), for whatever a turn's commands changed |
| **Keys in the environment** | Visible to every command | `*KEY*`, `*SECRET*`, `*TOKEN*` removed from commands |
| **Approvals** | Asks, or auto mode's classifier | None, as in Freehand |
| **Model** | Any | Opus or stronger, effort high |

## The model sees what it spends

Nothing is trimmed from the context behind the model's back, so it is shown what it uses. After each turn that runs
commands, a hook adds one line. In an interactive session it also says when you have heard nothing for a while.

<p align="center"><img src="docs/figures/meter.svg" alt="A command's output followed by the meter line: turn, context size, cost, elapsed time" width="85%"></p>

## Going on in a fresh context

When the context grows, the model writes the message it wants to continue from and ends its turn. The launcher starts
a new session with the same prompt, so it begins from the cache, holding only that message. It keeps `-p`, the model,
effort and permission flags, `--settings`, `--add-dir` and tool rules; other flags stay with the first session.
`--max-budget-usd` is the whole run's: each new session gets what is left, and none starts once it is spent.

<p align="center"><img src="docs/figures/handoff.svg" alt="Session 1 at 67.6K context writes a handoff; session 2 starts at 12.4K with only that message" width="85%"></p>

## Time and workers

A run can be given a deadline, `--deadline 11:00` or `--max-minutes 30`. The meter then counts down to it, in
every session of the run and in the runs started from it; nothing stops the run when it passes, so the model decides
what to finish and what to leave. A run's commands can start more runs, its **workers**, with
`claude-freehand -p "<brief>"`, each in its own worktree. They share its deadline and its model; given `--model`,
a worker may run a weaker one (Opus under Fable or Mythos), never a stronger one. The meter shows them, with what they
cost:

```
[meter] turn 31 · context 88.4K of 1M · $1.62 · 11m 4s · 18m left · workers 3 running, $2.40 · job ended: `bash scripts/test-all.sh > $TMPDIR/all.log`
```

The meter also names each job a command left running (ended with `&`) and each worker once it ends, so the model is
not left polling for them, and `claude-freehand --wait` returns as soon as one of them ends. The meter's time says how
much of it went to commands. A run stopped by a signal (Ctrl-C, or `kill` to the launcher) stops its claude, the commands still
running, its workers and their jobs; a run that ends by itself leaves its workers and jobs to finish.
`summary.json` lists each worker, its brief, its log and its cost, and `cost_usd` is the whole run's, workers included (`cost_usd_workers` says how much of it). When the computer slept during the run, the meter and `summary.json` (`asleep_min`) say for how long. The meter shows the machine's load, and `summary.json` says how many workers ran at once (`concurrency`) and how long each finish check took.

A worker started with `claude-freehand --resume $CLAUDE_FREEHAND_SESSION --fork-session -p "<brief>"` starts from
a copy of its parent's conversation as it stands: it has what the parent has read. That part comes from the prompt
cache, so a fork's first turn reads its parent's context at the cache price. A
fork is a session of its own, with its own run log and meter, which count only what it does after it starts. The evals
`fork` and `team_split` in `evals/run.py` check it.

How many workers, for which parts, forked or fresh, or none, is the model's call: the harness gives it the time,
the machine's cores, what each worker costs and how to pass on what it knows, and leaves the method to it. [Giving a run its task](docs/using-on-a-project.md#giving-a-run-its-task)
says what helps it choose.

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
| Use a local MCP server's tool | `claude-freehand mcp call chrome-devtools take_screenshot '{}'` | about a second first call, a fraction after |
| Use a claude.ai connector (a wiki, mail, a tracker) | `claude-freehand mcp call <connector> <tool> '{…}'` | a few seconds first call, under a second after, **no tokens** |

MCP servers are the ones you set up for Claude Code (`claude mcp add`). A server keeps running between calls, so a
browser keeps its page. Connectors go through Claude Code, which holds their sign-in, with no model turn.

## Measured

Twelve tasks from `python3 evals/bench.py`. Nine are pass/fail with hidden graders; three have no single right answer
and are scored on quality, on data the agent never sees. Each runs three ways:

- **`claude-freehand`**, without your own settings, `CLAUDE.md` and skills (`CLAUDE_FREEHAND_USER_SETTINGS=0`,
  `CLAUDE_FREEHAND_USER_SKILLS=0`), as fresh Claude Code runs without them
- **Claude Code**, fresh: its own prompt and tools, nothing installed. The fair comparison, and the one in the headline.
- **Claude Code + plugins**: the same with the plugins and MCP servers of the machine the benchmark ran on. Everything
  you install adds to every request; this shows how much for one well-stocked setup. With few plugins, yours is
  closer to the fresh column.

<p align="center"><img src="docs/figures/bench.svg" alt="Over twelve tasks, input tokens: claude-freehand 1,722K, fresh Claude Code 5,532K, Claude Code with plugins 10,508K. Wall time: 1,260 s, 2,320 s, 2,644 s. Pass/fail tasks solved: 9, 8 and 9 of 9. Mean quality on the three graded tasks: 0.91, 0.89, 0.90" width="100%"></p>

<details>
<summary>Per task</summary>
<br/>

| Task | `claude-freehand` | Claude Code | Claude Code + plugins |
|---|---|---|---|
| bug fix to a spec | ✅ 25 s · 19K | ✅ 29 s · 124K | ✅ 49 s · 308K |
| feature from a written spec | ✅ 32 s · 18K | ✅ 31 s · 188K | ✅ 49 s · 360K |
| rename across 24 modules | ✅ 23 s · 21K | ✅ 40 s · 220K | ✅ 62 s · 491K |
| order-dependent test failures | ✅ 23 s · 20K | ✅ 19 s · 120K | ✅ 58 s · 650K |
| crash in a 66,000-line log | ✅ 27 s · 45K | ✅ 24 s · 162K | ✅ 33 s · 330K |
| match `git check-ignore` in pure Python | ✅ 511 s · 177K | ✅ 492 s · 602K | ✅ 311 s · 622K |
| rounding under a versioning rule | ✅ 23 s · 16K | ✅ 28 s · 115K | ✅ 49 s · 351K |
| durations written five ways | ✅ 23 s · 16K | ✅ 32 s · 148K | ✅ 42 s · 359K |
| six operations ruled by a 50,000-word design | ✅ 190 s · 931K | ❌ 157 s · 883K | ✅ 203 s · 1,965K |
| **pass/fail** | **9/9 · 876 s · 1,264K · $2.54** | 8/9 · 853 s · 2,562K · $3.24 | 9/9 · 858 s · 5,435K · $6.71 |
| make a slow report fast | 0.91 · 114 s · 74K | 0.85 · 417 s · 1,061K | 0.88 · 715 s · 2,429K |
| route support tickets | 0.81 · 190 s · 353K | 0.79 · 668 s · 1,591K | 0.80 · 833 s · 1,772K |
| round trip through 600 stops | 1.03 · 80 s · 32K | 1.04 · 382 s · 318K | 1.04 · 238 s · 871K |
| **graded, mean quality** | **0.91 · 384 s · 459K · $1.03** | 0.89 · 1,467 s · 2,970K · $2.72 | 0.90 · 1,786 s · 5,073K · $4.80 |

Claude Opus 5.5, effort high, auto mode, Claude Code 2.1.280, one run per task. Tokens include cached ones; dollars
are API-equivalent (a subscription is not charged per token, but tokens use up its limits). Quality 1 reaches the
task's target; the round trip can beat it. The arms took 90, 122 and 140 turns. Every run stopped by itself.
</details>

Fresh Claude Code missed 2 of the design task's 70 rules. One run per task is too few to call a quality difference.
`python3 evals/bench.py --reps 3` runs each task three times per arm; each cell then gives the pass count (2/3) and
the median of seconds, tokens and dollars with their range, and a run that failed (an agent error, a non-zero exit, a
cap, no tokens, a crash) counts as one that did not pass. The results JSON keeps every run.

### Behaviours

`python3 evals/run.py` checks what the model does with the harness, one scenario each.

<p align="center"><img src="docs/figures/behaviours.svg" alt="The behaviour evals of evals/run.py: 24 of 25 scenarios passed in one run each; accept failed with 29 of 35 of the person's cases right, and accept_done, the same task given --done, passed" width="100%"></p>

`accept` fails by design: without `--done` the model's own tests pass and 6 of 35 hidden cases do not.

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
gives the goal, what done looks like, the limits and the facts it cannot see; the time goes in `--deadline HH:MM`. It
has the shell, reads the project's skills, runs its e2e and sees the screenshots, starts workers of its own, and
reaches MCP servers and claude.ai connectors with `claude-freehand mcp`.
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

The harness itself makes no model calls and uses no network, except where it reaches MCP servers on purpose
(`share/mcp.py`: HTTP/SSE servers, and claude.ai connectors through `claude -p`); the model calls are those of the
`claude` it starts. `tests/test_no_network.py` holds the code to that: it scans it and fails on any network use its
allowlist does not name.

## Docs

- [Using it on a project](docs/using-on-a-project.md): what carries over, UI checks, wikis, MCP servers, workers
- [How it works](docs/how-it-works.md): every flag, one turn, the meter, undo, MCP, the evals
- [Contributing](CONTRIBUTING.md): the rule a change must keep, tests and evals (`tests/` offline in seconds;
  `evals/run.py`, `bench.py` and `project.py` run the real agent)

## License

MIT, see [LICENSE](LICENSE). Parts are adapted from Freehand (MIT, Microsoft): see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
