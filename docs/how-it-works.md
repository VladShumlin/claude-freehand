# How it works

`claude-freehand` starts the real `claude` with a different prompt, one tool and a few hooks. Nothing in Claude Code is
patched: sign-in, slash commands, transcripts, `-p`, `-c` and `--resume` work as they always do.

<p align="center"><img src="figures/architecture.svg" alt="claude-freehand starts the real claude binary with a short prompt and one tool, bash, which reaches the shell and MCP servers, and shows images" width="100%"></p>

## What changes

| | Claude Code | `claude-freehand` |
|---|---|---|
| **Prompt** | Its long default, plus what plugins, skills and memory add | [`share/prompt.md`](../share/prompt.md), about 300 words that describe the runtime, plus a line per skill (yours by name when the project has its own) and per MCP server |
| **Tools** | Its own, each with rules in its description | One: `bash(command, timeout_s, view)`, about 150 tokens ([`share/shell.py`](../share/shell.py)) |
| **Plugins, your MCP servers** | Loaded as tools | Not loaded; MCP servers are [reachable as commands](#mcp-servers-and-connectors) |
| **Compaction** | At a fixed threshold | Never on its own; `/compact` when you ask |
| **Memory, built-in skills, telemetry** | On | Off |
| **Permissions** | Asks, or the mode you chose | No approval prompts by default (`--permission-mode` to change it), plus your `Bash(...)` deny rules, applied by `bash` itself to each command and [what it runs indirectly](#deny-rules) |
| **Secrets** | Visible to commands | `*KEY*`, `*SECRET*`, `*TOKEN*` variables removed from every command |
| **Model** | Your choice | Your choice if it is Opus or stronger, else Opus; effort high |
| **Kept** | | Your hooks, permissions and `env`; the project's settings, `CLAUDE.md` and `AGENTS.md` |

The prompt is the same for a whole session, so every request after the first reads it from the prompt cache. It names
neither the folder nor the session's temp folder, so sessions in different worktrees share the cache too.

<details>
<summary>Every flag and variable the launcher sets</summary>
<br/>

| Set | Why |
|---|---|
| `--system-prompt` | `share/prompt.md`; the date, platform and cores; the runtime (workers, handoff, run log); then what `share/context.py` finds: your `~/.claude/CLAUDE.md`, `AGENTS.md` files, skills, the project's `.claude/launch.json` servers, MCP servers; last, the deadline if there is one |
| `--tools ""`, `--mcp-config`, `--strict-mcp-config` | No tool but `bash`. A `--tools` you pass is refused |
| `--setting-sources project,local` | Leaves out your user settings, which carry plugins |
| `--settings` | One file: your own permissions, hooks and `env`, the `--settings` you pass merged in, plus the meter, handoff and undo hooks. A hook of yours on `Bash` also sees `bash` |
| `--model`, `--effort high`, `--permission-mode bypassPermissions` | Yours replace them when you pass them. No approval prompts, as in Freehand; `auto` adds Claude Code's classifier, `manual` asks you |
| `--session-id` | So the prompt can name the session's transcript. A session you resume keeps its id, and the prompt stays the same |
| `DISABLE_AUTO_COMPACT=1` | The context is the model's to manage |
| `MCP_TOOL_TIMEOUT` (25 hours) | A command may run as long as the model allows, up to 24 hours |
| `CLAUDE_CODE_DISABLE_AUTO_MEMORY`, `..._BUNDLED_SKILLS`, `..._NONESSENTIAL_TRAFFIC` | No memory, built-in skills, telemetry or update checks (a faster start) |

The launcher's own flags, not passed to `claude`:

| Flag | Effect |
|---|---|
| `--deadline HH:MM` or an ISO time | A deadline the meter counts down to, in every session of the run and in its workers. Not enforced |
| `--max-minutes N` | The same, N minutes from the start. A headless run that no other run started, ending a session with more than two minutes and a tenth of its time left, is resumed once with the time left; its next reply without a tool call ends the run (`time-left` in `CLAUDE_FREEHAND_DROP` turns it off) |
| `--max-budget-usd N` | Claude Code's, made the whole run's: each session after a handoff gets what is left |
| `--done "<command>"` | With `-p`: when the task ends, the command runs in the start folder; if it fails, its exit code and last 60 lines go back to the same session as the next message, at most 3 times (`--done-tries N`). The task, not the system prompt, says so, so a fork's prompt stays the same as its parent's. It also says that the session is paused while the check runs, that its workers and jobs go on, and that the check is a command the session can run itself at any time, for instance in the background while work goes on. A failure says how long the check took. `summary.json` records each exit and its minutes |

A worker runs its parent's effort, as it runs its parent's model, unless given `--effort`; a run of its own runs
`high`. From a run's commands, `claude-freehand --report "<text>"` records a problem for the person (a missing file,
a refused command, a tool that fails) in the run's `problems.jsonl`; headless runs are told it exists.
`claude-freehand --history <words>` prints the messages of earlier sessions in this repository and its worktrees
(claude-freehand's runs, gone worktrees included, and Claude Code's sessions recorded for those folders) that hold all
the words, case ignored, newest first, each with its file and line; twenty at most, and how many more. A line is
parsed only when its bytes hold the words, so even large histories are searched in seconds.

For evals, `CLAUDE_FREEHAND_DROP=<part>,…` leaves named paragraphs or sentences out of the prompt (`python3
share/drop.py --list` names them), so what each part changes can be measured by running the same scenarios with and
without it.

Your own switches:

| Variable | Default | Effect |
|---|---|---|
| `CLAUDE_FREEHAND_HIDE_ENV` | `*KEY*:*SECRET*:*TOKEN*` | Variables hidden from commands; empty turns it off. Claude Code's own sign-in variables stay |
| `CLAUDE_FREEHAND_PROGRESS` | `1` interactive, `0` headless | Tells the model what you see, and adds silence reminders to the meter |
| `CLAUDE_FREEHAND_USER_SKILLS` | `1` | Your own skills: in full, or by name when the project has skills of its own. `full` always in full; `0` leaves them out |
| `CLAUDE_FREEHAND_PERMISSION_MODE` | `bypassPermissions` | The default `--permission-mode`. A run started from a session's commands gets that session's |
| `CLAUDE_FREEHAND_USER_SETTINGS` | `1` | `0` leaves out your `~/.claude/settings.json` and `~/.claude/CLAUDE.md` |
| `CLAUDE_FREEHAND_WINDOW` | 1M | The context window the meter reports |
| `CLAUDE_FREEHAND_UNDO` | `1` | `0` turns undo off |
| `CLAUDE_FREEHAND_LOG` | `1` | `0` turns the run log off |
</details>

## One turn

<p align="center"><img src="figures/turn.svg" alt="One turn: an undo point, then the model runs commands without your keys, each result coming back with the meter line, until it replies; then another undo point" width="100%"></p>

- **Secrets hidden** ([`share/shell.py`](../share/shell.py)) runs each command without the matching variables, and
  keeps them in a private file for `claude-freehand mcp`. It is not a sandbox: a `.env` file stays readable.
- **The command** runs with bash in the session's folder, for `timeout_s` seconds (120 when left out). Stopped at
  that default, the result says so and names the maximum, since the model may not have chosen it. `view` attaches
  image files to the result, which is how the model sees a screenshot.
- **The output** goes to a file in the run folder's `outputs/` as the command runs, and stays there with the run
  folder, so any part of an earlier output can be read again without running the command again. A result over 100
  lines or 8,000 characters ends with a note naming that file and its lines (`[exit 0] [output kept whole in
  …/outputs/123-0007.txt: 66000 lines]`); a shorter one looks the same as before. The prompt says outputs are kept. What a command prints is kept as
  printed, secrets included (a `cat .env`), for as long as the run folder (30 days).
- **A job**, something a command left running when it returned (ended with `&`), is recorded in the run folder's
  `jobs.jsonl`, with the ids and start times of its processes. The meter names it once when it ends.

## Deny rules

Claude Code applies `Bash(...)` rules to its own Bash tool, not to `bash`, which is a tool of an MCP server. So `bash`
applies your deny rules itself ([`share/deny.py`](../share/deny.py)), before each command runs, to the command and to
what it runs indirectly:

- each simple command of a line (split at `;`, `&&`, `||`, `|`, `&`, `(`, `)` and new lines), a path such as `/bin/rm`
  read as its name, `FOO=1` before it left out;
- the command after a wrapper: `env`, `sudo`, `xargs`, `timeout N`, `nohup`, `nice`, `time`, `exec`, `command` and a
  few more;
- a shell's command string (`bash -c`, `sh -lc`, `zsh -c`), `eval`'s arguments, `$(…)` and backticks, and a heredoc fed
  to a shell, each read as commands again, six levels deep;
- an interpreter's inline code (`python3 -c`, `node -e`, `perl -e`, `ruby -e`, `php -r`, `osascript -e` and the like,
  or a heredoc fed to one): each string literal is read as a command, and each bracketed list of literals as one
  command's words (`subprocess.run(['rm', 'x'])`).

The rules are those of your settings, the `--settings` you pass, and `.claude/settings.json` and
`.claude/settings.local.json` from the session's folder up to its repository's root. They match as in Claude Code:
`Bash(git push:*)` a prefix at a word boundary, `Bash(npm run *)` a pattern, `Bash(ls)` the whole command. A refused
command does not run; its result begins `Permission for this action was denied. Reason: the deny rule Bash(rm:*)
matches …` and names the command matched and how it was run (`run inside python3 -c`). `commands.log` records it,
and `summary.json` counts it with Claude Code's refusals.

**Not covered**, since it is not in the command's text: a script in a file that the command runs (`python3 f.py`,
`bash x.sh`, `make`), code built at run time (a variable's value, text decoded or joined, `getattr`), programs that
run commands of their own, aliases and functions from a shell's startup files, and other tools than `bash` (an MCP
server's). A string literal in inline code that only looks like a denied command (`print('rm x')`) is refused too.
It is a guard against mistakes, not a sandbox.

## The meter

Each turn that runs commands, the model gets one line with a result ([`share/meter.py`](../share/meter.py)):

```
[meter] turn 7 · context 23.4K of 1M · $0.27 · 1m 52s, 31s in commands
```

| Part | Meaning |
|---|---|
| `turn 7` | Model calls so far |
| `context 23.4K of 1M` | The latest request and the window it fills. Nothing compacts it before it is full |
| `$0.27` | What the session's tokens cost at API prices, from a table in `meter.py`; for a model it does not list, the tokens instead (`session in 120.1K (83% cached) out 4.2K`). A subscription is not charged per token, but each turn reads the whole context again, so a large context costs on every turn |
| `1m 52s, 31s in commands` | Time since the session began, and how much of it at least one command was running; the rest went to the model's turns |
| `, 2h 5m of it with the computer asleep` | Shown once the computer has slept a minute or more since the run started (a closed lid, an idle sleep): its clock stops while the wall clock and the deadline go on. Counted from a clock that stops in sleep, taken at launch (`CLAUDE_FREEHAND_AWAKE_BASE`) |
| `load 6.2 on 10 cores` | The last minute's load average (processes running or waiting for a core) and the cores, so the number of workers and jobs can be weighed against the machine; also in meter.log |
| `18m left` | Time to the run's deadline, or `3m past the deadline`; to the second under ten minutes (`1m 50s left`); only with `--deadline` or `--max-minutes` |
| `workers 2 running, 1 ended, $1.10` · `worker ended: “Convert the readers of…”, $0.42` | Runs started from this one's commands, and what they and their own workers cost; only when there are. Each is named once when it ends, by the first words of its brief that set it apart: when the run's briefs start alike (written from one template), that shared start is left out (`“…wt-ledger and build…”`) |
| `command output 2.4M characters, 61.2K of them in the context` | Once this session's commands have produced 100K characters or more: all they wrote (counted by `bash`, in the run folder's `outputs/sizes.jsonl`) and the part that reached the context (the results in the transcript; an output over the cap is replaced there by a pointer to its file) |
| `1 job running` · ``job ended: `bash test-all.sh > all.log` `` | Jobs commands left running; each one named once when it ends |
| `another run (“Monthly statements…”, in /work/wt-report) changes ledger.py, changed here too` · `commit 1a2b3c4 in feature-x (“Store charges as sent”) changes rates.py, named in ledger.py, changed here` · `another run works in this folder: “Monthly statements…”` | In every run, every twenty seconds at most: what another claude-freehand run in this repository (its launcher alive, not this run's own workers or the run that started it) or a commit since this run started on another branch changes, but only where it meets this run's own changes: a file both changed, or a file whose name (four letters or more, not a generic one) a file this run changed holds as a word. Another run's changes are counted from where the two branches meet. Each told once, three at most in a line. A run in the same folder is named once, whatever it changes |

In an interactive session it also says when you have heard nothing for 5 replies or 60 seconds, at most three times
per message.

A command's output reaches the model only when the command returns, and the meter with it, so a command that sleeps
hears nothing until it ends. `claude-freehand --wait [seconds]`, run from a run's commands, returns as soon as one of
its workers or jobs ends and names it (the meter then does not name it again), or says what is still running when the
seconds pass (100 by default) or the run's deadline does.

## Undo

`claude-freehand undo` (or `! claude-freehand undo` inside a session) puts back what the last turn changed.

- Before and after each turn, a hook saves the folder's files to a private git repository under
  `~/.local/state/claude-freehand/snapshots/`, which keeps its own copy of each file, whatever its size. Your own
  repository, index and branches are never touched.
- A turn stopped with Esc ends where the next one begins.
- Undo restores edited and deleted files and removes new ones and the folders the turn made. It refuses when a file
  changed after the turn ended, and changes nothing when a file cannot be restored.
- Left out: what your repository ignores (its `.gitignore` files above the folder too, and `.git/info/exclude`),
  nested repositories, `node_modules/`, `.venv/` and the like.
- Off in your home folder and `/`. Two sessions in one folder share it: give each its own worktree.

## MCP servers and connectors

<p align="center"><img src="figures/mcp.svg" alt="claude-freehand mcp reaches your MCP servers directly, and claude.ai connectors through claude -p used as a relay that sends no model turn" width="100%"></p>

The prompt lists your MCP servers by name, with no tool schemas. The model reaches them from `bash`:

```bash
claude-freehand mcp list                       # servers and connectors, and whether each is signed in
claude-freehand mcp tools <server>             # tool names, when it wants them
claude-freehand mcp call <server> <tool> '{…}' # one call
```

- **Your servers** are started by this client. A stdio server runs once per folder, in that folder unless its
  config names a `cwd`, and keeps running between calls, which it takes one at a time. It stops after five idle
  minutes, or when the server itself stops, and the next call starts it again. A server that cannot start says why.
- **Variables**: `${VAR}` and `${VAR:-default}` in a server's `env`, `url` and `headers` come from your environment,
  the variables hidden from commands included.
- **claude.ai connectors** need your Claude sign-in, so they go through a `claude -p` that is sent control requests
  only (`mcp_status`, `mcp_call`). No turn reaches a model, so no tokens are spent.

## The run log

Each run writes what it did to `~/.local/state/claude-freehand/runs/<session id>/`, kept 30 days, for checking that
each piece works and for looking back at a run. The prompt tells the model where it is, and that the folders beside
it are the logs of earlier runs and of its own workers. What a run learned is then in files a later run or the run
that started it can search, rather than in a context someone has to inherit.

| File | Holds |
|---|---|
| `prompt.txt` | The whole system prompt |
| `settings.json` | The `--settings` the launcher passed, with the names of its `env` but not their values |
| `launch.json` | Folder, session id, the run's temp folders, defaults, your arguments and switches |
| `meter.log` | Each meter line, or its error |
| `commands.log` | Each command: its seconds, exit code, output size and first 500 characters |
| `handoffs.log` | Each handoff: the old and new session ids and the message |
| `transcript.jsonl` | A link to the conversation as Claude Code records it, set by the meter at the first command; after a handoff, the new session's (`summary.json` names all of them) |
| `problems.jsonl` | What the run reported with `claude-freehand --report` |
| `done.jsonl` | Each run of the `--done` check: the command, its exit and its seconds |
| `summary.json` | Written when the launcher ends: per session turns, tokens, context and minutes; the commands' totals (jobs left running among them); the exit; the deadline, the workers (brief, forked or not, log, still running or not, cost) and `cost_usd`, the whole run's (`cost_usd_workers` is the workers' part of it); `refused`, the reasons of the commands the permission check refused; `problems`; `done`, the check's exits, its minutes and whether it passed; `concurrency`, the most workers that ran at once, the mean, and the minutes with none running; `load`, the mean and peak load average the meter saw and the cores; `deadline_left_min`, the minutes left before the deadline when the run ended (below 0 once it had passed); `resumed_with_time_left_min`, the minutes that were left when the session was resumed for them. `command_output`, the characters every command wrote and those of them that reached the context (per session as `output_in_context_chars`). `asleep_min`, when the computer slept a minute or more between the start and the end. When the run ends, the launcher says on stderr how many were refused or reported, and whether the check still failed |

`launch.json` of a worker names its parent: its session, log and run folder. A fork (`--resume <session>
--fork-session`) is a session of its own under the run's id. Its transcript begins with a copy of the conversation it
was forked from, and that copy keeps its original times. The launcher sets `CLAUDE_FREEHAND_FORKED_AT`, and the meter
and `summary.json` count only what the fork records from then on, so the copied turns are not counted twice. The run folder (`$TMPDIR/claude-freehand.*`)
holds what the meter and the launcher read while the run goes on: `children.jsonl` (its workers, each with the id
and start time of its launcher), `spent/` (what each session has cost so far, for the run that started this one),
`jobs.jsonl`, `outputs/` (every command's output, whole), and `ended` once the launcher has exited.

## Stopping a run

A run stopped by a signal (Ctrl-C, `kill` to the launcher) stops its claude, which stops the commands still running,
then sends TERM to its workers and to the jobs its commands left running; each worker does the same for its own. A
headless run's claude runs in the background of the launcher, so the launcher acts on the signal at once; an
interactive one keeps the terminal, and the launcher acts once it has ended. A run that ends by itself leaves its
workers and jobs to finish, as a command's job goes on after the command. A process is known by its id and start
time, so one whose id another program has since taken is never stopped.

Each run also starts from its own read-only copy of `share/`, in a folder of `$TMPDIR` apart from the run's own, so
updating `claude-freehand` does not change the hooks of a session that is running, and the model is not told to
write where they are. Both folders stay 30 days, for reviewing the run, and `launch.json` names them.

## Checking it on your project

`python3 evals/project.py` compares `claude-freehand` with plain Claude Code on your own repository. The behaviours it
tests are in `evals/behaviours.py`.

<p align="center"><img src="figures/project-eval.svg" alt="The project eval: worktree, find the local setup, plan, run on claude-freehand and claude, validate, discard and report" width="100%"></p>

1. **Worktree.** Every agent works in its own temporary git worktree at the last commit, with the project's own
   worktree setup (its `post-checkout` hook, Claude Code's `worktree.symlinkDirectories`).
2. **Setup and plan.** A planner finds which test, lint and build commands run there offline, then writes one probe per
   behaviour: a task, a check a program runs afterwards, and a budget. A probe whose check passes before any work, or
   whose budget is over a quarter of the caps, is void.
3. **Run.** Each probe runs on every arm with the same model, capped at 8 minutes and 1.5M input tokens
   (`--cap-minutes`, `--cap-tokens`). No arm gets your own settings, `CLAUDE.md` or skills
   (`CLAUDE_FREEHAND_USER_SETTINGS=0`, `CLAUDE_FREEHAND_USER_SKILLS=0`). Tokens, cost and the caps count every session
   a run has: each one after a handoff, and those of any `claude-freehand -p` it starts. When a run ends or is stopped
   at a cap, what is still running in its folders is stopped too. `--plan <results>` reruns earlier probes.
4. **Validate.** A run passes when its check passes, nothing was installed or downloaded, nothing was written outside
   its folders (read from its commands and from the paths and pages Claude Code's own tools were given), and the caps
   held. A commit the agent made is undone first, its changes kept unstaged in the work tree.
5. **Discard.** The worktrees, temp folders (the launcher's own, its read-only copy of `share/` included) and the
   sessions' transcripts are removed, also on Ctrl-C. The repository must then be exactly as before: files, HEAD,
   status and every ref, or the run fails. `python3 evals/cleanup.py` finds what a killed run left, and leaves alone
   what a running eval owns.

## Compared with Freehand

| Freehand | `claude-freehand` |
|---|---|
| A short prompt that describes the runtime | Adapted from it, without what Claude Code cannot do |
| One `bash` tool, timeouts up to 24 hours | The same, served over MCP. Claude Code adds about 2,400 tokens of framing per request that no flag removes |
| One line per skill | The same |
| MCP servers reached from bash | `claude-freehand mcp`, Freehand's client, reading the servers set up for Claude Code |
| A meter with context, tokens, cost and time | The same, the cost at API prices |
| Images added to the transcript | `bash`'s `view` |
| No approval prompts, no sandbox | The same. `--permission-mode auto` or `manual` checks commands |
| Environment filtering, off by default | Secrets hidden, on by default |
| `/undo` | `claude-freehand undo`, the same per-turn snapshots |
| Its own web interface, sessions and providers | Claude Code's sessions, Claude only, Opus or stronger |
