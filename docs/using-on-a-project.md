# Using claude-freehand on a project

Start it where you would start `claude`, and ask for the task as you would ask a colleague. Most projects need nothing
more.

```bash
cd ~/code/your-project
claude-freehand
```

| You want | Run |
|---|---|
| A session in this repository | `claude-freehand` |
| Continue it | `claude-freehand -c` |
| A task run to the end | `claude-freehand -p "<brief>"` |
| The same by a set time | `claude-freehand --deadline 11:00 -p "<brief>"` (or `--max-minutes 30`) |
| A wiki, mail or tracker lookup | `claude-freehand mcp call <connector> <tool> '<JSON>'` |
| A local MCP server reachable | `claude mcp add <name> -- <command>`, then `claude-freehand mcp list` |
| Claude Code's classifier on each command | `claude-freehand --permission-mode auto` |
| To be asked before each command | `claude-freehand --permission-mode manual` |
| To undo the last turn | `claude-freehand undo` |
| What a run was given and did | `ls -t ~/.local/state/claude-freehand/runs/` |

## What it picks up from your project

| | |
|---|---|
| ✅ The project's `CLAUDE.md` or `AGENTS.md`, and your `~/.claude/CLAUDE.md` | in the prompt, as Claude Code loads them |
| ✅ The project's `.claude/settings.json` and `.claude/settings.local.json` | apply as usual |
| ✅ Your permission rules, hooks and `env` from `~/.claude/settings.json` | apply, and your hooks on `Bash` see `bash` |
| ✅ Skills: the project's (`.claude/skills/`, `.agents/skills/`) and yours (`~/.claude/skills/`) | the project's one line each: name, description, path. Yours too when the project has none; when it has, yours by name only, since they are kept for every project (`CLAUDE_FREEHAND_USER_SKILLS=full` lists them in full). The model reads a skill when a task matches, so keep each `description` specific |
| ✅ MCP servers you set up for Claude Code, and claude.ai connectors | by name; [reached as commands](#wikis-mail-and-trackers) |
| ✅ Dev servers in `.claude/launch.json`, which the desktop app starts with a preview tool | started from `bash` by their command |
| ❌ Plugins, and the skills and MCP servers they bring | left out |

There is no plan mode or todo list. The model plans in its own words, runs commands, and reads the meter line after
each to see how its context and time are going.

## Instructions written for other tools

Nothing needs to change in a project written for Claude Code's other tools. A `CLAUDE.md` that says *"use the Skill
tool"*, *"start dev servers from `.claude/launch.json`"* or *"check it in the browser preview"* still works: skills
are files it reads, the prompt says that `launch.json` servers start from `bash`, and it checks pages with the
project's e2e or a browser MCP server.

## Checking the UI

The model takes screenshots with the project's own tools and looks at them through `bash`'s `view`. Each image stays
in the context, about 1,400 tokens for a 1280×800 screenshot, and the meter shows it.

## Wikis, mail and trackers

If you have connected Confluence, Notion, Gmail or the like to your Claude account, the model calls them by tool name,
without a model in between: a few seconds the first time, under a second after, no tokens
([how](how-it-works.md#mcp-servers-and-connectors)).

```bash
claude-freehand mcp list                    # the connectors and whether each is signed in
claude-freehand mcp tools atlassian         # tool names; a unique start of the name is enough
claude-freehand mcp call atlassian searchConfluence '{"cloudId": "…", "cql": "space = ENG and title ~ \"ADR\""}'
```

A wrong argument returns the server's validation error, which names the fields.

## MCP servers on your machine

The servers you set up for Claude Code are the ones it reaches: user and local scope, and a project's `.mcp.json`
servers once approved in Claude Code.

```bash
claude mcp add --scope user chrome-devtools -- npx -y chrome-devtools-mcp@latest
claude-freehand mcp tools chrome-devtools   # check that it answers
```

A stdio server keeps running between calls, so a browser server keeps its page. Each folder gets its own, started
there, so sessions in separate worktrees do not share one. A URL server that signs in through Claude Code (OAuth)
answers 401 here.

## Tasks run to the end

`claude-freehand -p` works until the task is done and prints the final answer. Give it its own worktree, so your
checkout stays clean. Several can run at once, one per worktree.

```bash
git worktree add ../your-project-fix-123 -b fix-123 && cd ../your-project-fix-123
claude-freehand --max-minutes 30 -p "$(cat ~/briefs/fix-123.md)" > ~/briefs/fix-123.result.md
git diff --stat && npm test
```

When the context gets large, the model can hand over to a fresh session that starts with only the message it wrote:

<p align="center"><img src="figures/handoff.svg" alt="Session 1 at 67.6K context writes a handoff; session 2 starts at 12.4K with only that message" width="85%"></p>

## Giving a run its task

The harness tells the model what is there and leaves the method to it. A brief works the same way: write what a
capable colleague would need to know, and nothing that makes their decisions for them. Methods that use more of the
model, more time and more compute keep getting better as models do; a procedure written for one model holds back the
next.

Give it:

- **The goal, and what done looks like**, with the command that proves it.
- **The limits.** What it must not touch: branches, pushes, files, services. Give the time as `--deadline 11:00` or
  `--max-minutes 30`, not as "about 30 minutes" in the brief: the meter then counts down in every session of the run
  and in its workers, and the model does not have to work the time out itself.
- **The facts it cannot see.** Which parts depend on which. What is slow: the suite takes two minutes.
- **How the result is judged.** Who reviews it, against what, and what a finding means: "a reviewer reads the change
  against the spec; a finding it marks blocking comes back to you". A run optimises what it can see. If
  its only judge is the test suite, it optimises for passing tests.
- **The history, as numbers.** What earlier runs did and what came of it: how long they took, what they cost,
  what was found wrong afterwards. These numbers are evidence the model can weigh; a rule drawn from them would decide for it.
- **What the project's context holds, and its size.** List the design, the conventions and the review notes, each
  with what it holds and how long it is, rather than as an order to read them. The model can then weigh their price,
  for itself and for its workers, against what they would have told it.

Check the facts for balance. Ask what a model that read only these facts would optimise. Facts only about speed
(cores, suite times, which parts are independent) steer the run toward speed as surely as a rule would.

Leave out:

- **The how.** "In this order", "one commit per step on this branch", "use three workers", "run the full suite after
  each step". Each one takes a decision away from the model before it has seen the work. Name an order only when it
  is a real dependency, and say that it is one.
- **Rules for the harness's own facts.** The meter shows time, cost and context; the prompt says how to start
  workers and hand over to a fresh context.

## Several at once

A run's commands can start more runs, its workers, with `claude-freehand -p "<brief>"`; the model decides whether, how
many, and for what. A worker:

- starts empty, with only its brief, or, given `--resume $CLAUDE_FREEHAND_SESSION --fork-session` before `-p`, from a
  copy of its parent's conversation as it stands, served from the prompt cache;
- has its parent's deadline, or its own if that is earlier;
- shows on its parent's meter: `workers 2 running, 1 ended, $1.10`;
- is in its parent's `summary.json` (`workers`: each one's brief, whether it was forked, its log, whether it was
  still running, its cost), and its own
  `launch.json` names its parent;
- is stopped when its parent is stopped by a signal (Ctrl-C, or `kill` to the launcher's process): the parent stops
  its claude, the commands still running, its workers and the jobs its commands left running, and each worker does
  the same for its own. A run that ends by itself leaves its workers and jobs to finish.

For a supervisor, stopping a run is `kill <launcher pid>`; `launch.json` holds it as `CLAUDE_FREEHAND_LAUNCHER_PID`.
A process is known by its id and start time, so nothing another program now holds under a reused id is stopped.

## When a run goes wrong

Look in its run log, `~/.local/state/claude-freehand/runs/<session id>/`: the exact prompt, the settings, a line per
command and the run's totals in `summary.json`, its workers' logs among them. Did the prompt hold the project's instructions and skills? Where did
the context grow? The model knows where the log and its transcript are, so a brief can ask it to check its own run.

## Model, effort and safety

- **Model:** the one in your Claude Code settings when it is Opus or stronger, otherwise Opus. Sonnet and Haiku are
  refused.
- **Effort:** `high`. Pass `--effort xhigh` for long or hard work, `--effort medium` for quick edits.
- **Keys:** variables such as `GH_TOKEN` are removed from the model's commands, so `gh` fails there and the model
  knows why. Everything else is within reach, as it is for you: see [Safety](../README.md#safety).
