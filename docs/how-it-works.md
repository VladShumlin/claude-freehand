# How it works

`claude-freehand` starts the real `claude` with a different prompt, one tool and a few hooks. Nothing in Claude Code is
patched: sign-in, slash commands, transcripts, `-p`, `-c` and `--resume` work as they always do.

<p align="center"><img src="figures/architecture.svg" alt="claude-freehand starts the real claude binary with a short prompt and one tool, bash, which reaches the shell and MCP servers, and shows images" width="100%"></p>

## What changes

| | Claude Code | `claude-freehand` |
|---|---|---|
| **Prompt** | Its long default, plus what plugins, skills and memory add | [`share/prompt.md`](../share/prompt.md), about 230 words that describe the runtime, plus one line per skill and MCP server |
| **Tools** | Its own, each with rules in its description | One: `bash(command, timeout_s, view)`, about 150 tokens ([`share/shell.py`](../share/shell.py)) |
| **Plugins, your MCP servers** | Loaded as tools | Not loaded; MCP servers are [reachable as commands](#mcp-servers-and-connectors) |
| **Compaction** | At a fixed threshold | Never on its own; `/compact` when you ask |
| **Memory, built-in skills, telemetry** | On | Off |
| **Permissions** | Asks, or the mode you chose | Auto mode, plus your `Bash(...)` rules applied to `bash` |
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
| `--system-prompt` | `share/prompt.md`, the date and platform, and what `share/context.py` finds: your `~/.claude/CLAUDE.md`, `AGENTS.md` files, skills, the project's `.claude/launch.json` servers, MCP servers |
| `--tools ""`, `--mcp-config`, `--strict-mcp-config` | No tool but `bash`. A `--tools` you pass is refused |
| `--setting-sources project,local` | Leaves out your user settings, which carry plugins |
| `--settings` | One file: your own permissions, hooks and `env`, the `--settings` you pass merged in, plus the meter, permits, handoff and undo hooks. A hook of yours on `Bash` also sees `bash` |
| `--model`, `--effort high`, `--permission-mode auto` | Yours replace them when you pass them |
| `--session-id` | So the prompt can name the session's transcript. A session you resume keeps its id, and the prompt stays the same |
| `DISABLE_AUTO_COMPACT=1` | The context is the model's to manage |
| `MCP_TOOL_TIMEOUT` (25 hours) | A command may run as long as the model allows, up to 24 hours |
| `CLAUDE_CODE_DISABLE_AUTO_MEMORY`, `..._BUNDLED_SKILLS`, `..._NONESSENTIAL_TRAFFIC` | No memory, built-in skills, telemetry or update checks (2.5–3 s saved at start) |

Your own switches:

| Variable | Default | Effect |
|---|---|---|
| `CLAUDE_FREEHAND_HIDE_ENV` | `*KEY*:*SECRET*:*TOKEN*` | Variables hidden from commands; empty turns it off. Claude Code's own sign-in variables stay |
| `CLAUDE_FREEHAND_PROGRESS` | `1` interactive, `0` headless | Tells the model what you see, and adds silence reminders to the meter |
| `CLAUDE_FREEHAND_USER_SKILLS` | `1` | `0` leaves your own skills out of the prompt |
| `CLAUDE_FREEHAND_USER_SETTINGS` | `1` | `0` leaves out your `~/.claude/settings.json` and `~/.claude/CLAUDE.md` |
| `CLAUDE_FREEHAND_WINDOW` | 1M | The context window the meter reports |
| `CLAUDE_FREEHAND_UNDO` | `1` | `0` turns undo off |
| `CLAUDE_FREEHAND_LOG` | `1` | `0` turns the run log off |
</details>

## One turn

<p align="center"><img src="figures/turn.svg" alt="One turn: an undo point, then the model runs commands through your Bash rules and without your keys, each result coming back with the meter line, until it replies; then another undo point" width="100%"></p>

- **Your `Bash(...)` ask and allow rules** ([`share/permits.py`](../share/permits.py)) are applied to `bash` as Claude
  Code applies them to its own Bash. A command is split at `;`, `&`, `&&`, `||`, `|`. A deny rule does not block a
  command, since the same command can be written many ways; it only keeps your allow rules from letting it through.
  Auto mode's classifier, or `--permission-mode manual`, is what stops a command.
- **Secrets hidden** ([`share/shell.py`](../share/shell.py)) runs each command without the matching variables, and
  keeps them in a private file for `claude-freehand mcp`. It is not a sandbox: a `.env` file stays readable.
- **The command** runs with bash in the session's folder, for `timeout_s` seconds (120 when left out). `view` attaches
  image files to the result, which is how the model sees a screenshot.

## The meter

Each turn that runs commands, the model gets one line with a result ([`share/meter.py`](../share/meter.py)):

```
[meter] turn 7 · context 23.4K of 1M · session in 120.1K (83% cached) out 4.2K · $0.27 · 1m 52s
```

| Part | Meaning |
|---|---|
| `turn 7` | Model calls so far |
| `context 23.4K of 1M` | The latest request and the window it fills. Nothing compacts it before it is full |
| `session in … out …` | Tokens over the session, with the share read from the cache |
| `$0.27` | What those tokens cost at API prices, from a table in `meter.py`; left out for a model it does not list. A subscription is not charged per token, but each turn reads the whole context again, so a large context costs on every turn |
| `1m 52s` | Time since the session began |

In an interactive session it also says when you have heard nothing for 5 replies or 60 seconds, at most three times
per message.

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
each piece works and for looking back at a run. The prompt tells the model where it is.

| File | Holds |
|---|---|
| `prompt.txt` | The whole system prompt |
| `settings.json` | The `--settings` the launcher passed, with the names of its `env` but not their values |
| `launch.json` | Folder, session id, the run's temp folders, defaults, your arguments and switches |
| `meter.log` | Each meter line, or its error |
| `commands.log` | Each command: its seconds, exit code, output size and first 500 characters |
| `handoffs.log` | Each handoff: the old and new session ids and the message |
| `summary.json` | Written when the launcher ends: per session turns, tokens, context and minutes; the commands' totals; the exit |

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
| No approval prompts, no sandbox | Auto mode: a classifier stops destructive commands. No sandbox |
| Environment filtering, off by default | Secrets hidden, on by default |
| `/undo` | `claude-freehand undo`, the same per-turn snapshots |
| Its own web interface, sessions and providers | Claude Code's sessions, Claude only, Opus or stronger |
