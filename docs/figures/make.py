#!/usr/bin/env python3
"""The README's figures, as SVG that follows the viewer's light or dark mode: python3 docs/figures/make.py
Drawn here, not exported from a drawing tool, so a change to the facts is a change to this file."""
import sys
from pathlib import Path
from xml.sax.saxutils import escape

OUT = Path(__file__).resolve().parent
LIGHT = {"text": "#1f2328", "muted": "#59636e", "box": "#f6f8fa", "line": "#d1d9e0", "accent": "#257de0",
         "accent-bg": "#e8f1fc", "s1": "#257de0", "s2": "#f47230", "s3": "#00b894", "term": "#0d1117",
         "term-text": "#e6edf3", "term-muted": "#8b949e", "good": "#3fb950"}
DARK = {"text": "#e6edf3", "muted": "#9198a1", "box": "#151b23", "line": "#3d444d", "accent": "#338ced",
        "accent-bg": "#0f2a4a", "s1": "#338ced", "s2": "#e76624", "s3": "#00a888", "term": "#010409",
        "term-text": "#e6edf3", "term-muted": "#8b949e", "good": "#3fb950"}
FORCE = sys.argv[1] if len(sys.argv) > 1 else None   # "dark" or "light": name-dark.svg, to preview one mode


def css():
    def block(c):
        return " ".join(f"--{k}:{v};" for k, v in c.items())
    base = DARK if FORCE == "dark" else LIGHT
    dark = "" if FORCE else f"@media (prefers-color-scheme: dark) {{ svg {{ {block(DARK)} }} }}"
    return f"""<style>
svg {{ {block(base)} }} {dark}
text {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif; fill: var(--text); }}
.mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }}
.muted {{ fill: var(--muted); }} .b {{ font-weight: 600; }} .acc {{ fill: var(--accent); }}
.box {{ fill: var(--box); stroke: var(--line); stroke-width: 1.2; }}
.key {{ fill: var(--accent-bg); stroke: var(--accent); stroke-width: 1.6; }}
.edge {{ stroke: var(--muted); stroke-width: 1.4; fill: none; marker-end: url(#arrow); }}
.edge.acc {{ stroke: var(--accent); stroke-width: 2; marker-end: url(#arrow-acc); }}
.dash {{ stroke-dasharray: 4 4; }}
</style>
<defs>
<marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" \
orient="auto-start-reverse">
<path d="M0,0 L10,5 L0,10 z" style="fill: var(--muted)"/></marker>
<marker id="arrow-acc" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" \
orient="auto-start-reverse">
<path d="M0,0 L10,5 L0,10 z" style="fill: var(--accent)"/></marker>
</defs>"""


def svg(name, w, h, body, title):
    doc = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" '
           f'aria-label="{escape(title)}"><title>{escape(title)}</title>{css()}{body}</svg>\n')
    suffix = f"-{FORCE}" if FORCE else ""
    (OUT / f"{name}{suffix}.svg").write_text(doc)


def box(x, y, w, h, lines, kind="box", r=10):
    """A rounded box with lines of (text, classes) centred in it."""
    out = [f'<rect class="{kind}" x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}"/>']
    n = len(lines)
    for i, (t, cls, size) in enumerate(lines):
        ty = y + h / 2 + (i - (n - 1) / 2) * (size + 6) + size * 0.35
        out.append(f'<text x="{x + w / 2}" y="{ty:.1f}" text-anchor="middle" class="{cls}" '
                   f'font-size="{size}">{escape(t)}</text>')
    return "".join(out)


def line(points, cls="edge"):
    d = "M" + " L".join(f"{x},{y}" for x, y in points)
    return f'<path class="{cls}" d="{d}"/>'


def label(x, y, t, cls="muted", size=12, anchor="middle"):
    return f'<text x="{x}" y="{y}" text-anchor="{anchor}" class="{cls}" font-size="{size}">{escape(t)}</text>'


# ---------------------------------------------------------------------------------------------- architecture
def architecture():
    b = []
    b.append(box(20, 120, 90, 50, [("You", "b", 15)], r=25))
    b.append(box(170, 108, 170, 74, [("launcher", "b", 15), ("bin/claude-freehand", "mono muted", 12)]))
    b.append(box(170, 232, 170, 92, [("a 190-word prompt", "b", 14), ("+ CLAUDE.md, AGENTS.md", "muted", 12),
                                     ("+ skills, MCP servers:", "muted", 12), ("one line each", "muted", 12)]))
    b.append(box(410, 100, 190, 90, [("claude", "b mono", 16), ("the real binary,", "muted", 12),
                                     ("your sign-in", "muted", 12)], kind="key"))
    b.append(box(660, 104, 110, 82, [("bash", "b mono", 15), ("one tool,", "muted", 11), ("images too", "muted", 11)],
                 kind="key"))
    targets = [(73, [("your shell", "b", 13), ("git · tests · rg · python", "mono muted", 11)]),
               (153, [("claude-freehand mcp", "b mono", 12), ("MCP servers, claude.ai connectors", "muted", 11)])]
    for y, lines in targets:
        b.append(box(830, y, 230, 64, lines))
        b.append(line([(770, 145), (798, 145), (798, y + 32), (826, y + 32)]))
    b.append(line([(110, 145), (166, 145)]))
    b.append(label(138, 136, "runs", size=11))
    b.append(line([(340, 145), (406, 145)], "edge acc"))
    b.append(label(373, 136, "starts", size=11))
    b.append(line([(255, 186), (255, 228)]))
    b.append(label(262, 211, "builds", size=11, anchor="start"))
    b.append(line([(340, 278), (505, 278), (505, 194)], "edge dash"))
    b.append(label(420, 270, "--system-prompt", "mono muted", 11))
    b.append(line([(600, 145), (656, 145)], "edge acc"))
    b.append(label(628, 136, "tools", size=11))
    b.append(label(540, 360, "The same terminal session as claude: sign-in, slash commands, transcripts, -p, -c.",
                   "muted", 13))
    svg("architecture", 1080, 380, "".join(b), "claude-freehand starts the real claude binary with a short prompt "
        "and one tool, bash, which reaches the shell and MCP servers, and shows images")


# --------------------------------------------------------------------------------------------------- meter
def meter():
    w, h = 900, 250
    b = [f'<rect x="0" y="0" width="{w}" height="{h}" rx="12" style="fill: var(--term)"/>']
    for i, c in enumerate(("#ff5f57", "#febc2e", "#28c840")):
        b.append(f'<circle cx="{22 + i * 20}" cy="20" r="6" fill="{c}"/>')
    b.append(f'<text x="{w / 2}" y="25" text-anchor="middle" font-size="12" style="fill: var(--term-muted)">'
             'what the model gets back from one command</text>')
    rows = [("$ pytest -q tests/test_cart.py", "term-text", False),
            ("............                                                   [100%]", "term-muted", False),
            ("12 passed in 0.41s", "good", False),
            ("", "term-text", False),
            ("[meter] turn 7 · context 41.2K of 1M · session in 380.0K (92% cached) out 9.1K · $0.50 · 2m 14s",
             "accent", True)]
    y = 70
    for t, color, hi in rows:
        if hi:
            b.append(f'<rect x="16" y="{y - 20}" width="{w - 32}" height="30" rx="6" '
                     f'style="fill: var(--accent); opacity: 0.18"/>')
        b.append(f'<text x="28" y="{y}" class="mono" font-size="14" style="fill: var(--{color})">{escape(t)}</text>')
        y += 28
    b.append(f'<text x="28" y="{h - 22}" font-size="12.5" style="fill: var(--term-muted)">'
             'Added by a hook after each turn that runs commands. Nothing is trimmed from the context automatically, '
             'so the model sees what it spends.</text>')
    svg("meter", w, h, "".join(b), "A command's output followed by the meter line the model sees")


# -------------------------------------------------------------------------------------------------- handoff
def handoff():
    b = []

    def session(x, title, k, frac, note):
        out = [box(x, 40, 250, 130, [], kind="box")]
        out.append(label(x + 20, 72, title, "b", 15, "start"))
        out.append(label(x + 20, 96, f"context {k}", "muted", 12, "start"))
        out.append(f'<rect x="{x + 20}" y="110" width="210" height="14" rx="4" class="box"/>')
        out.append(f'<rect x="{x + 20}" y="110" width="{210 * frac:.0f}" height="14" rx="4" '
                   f'style="fill: var(--accent)"/>')
        out.append(label(x + 20, 152, note, "muted", 12, "start"))
        return "".join(out)
    b.append(session(20, "session 1", "67.6K", 0.85, "a long log task"))
    b.append(box(350, 62, 200, 86, [("writes the message", "b", 13), ("to start from to", "muted", 12),
                                    ("the handoff file", "mono acc", 12)], kind="key"))
    b.append(session(650, "session 2", "12.4K", 0.16, "only that message"))
    b.append(line([(270, 105), (346, 105)], "edge acc"))
    b.append(line([(550, 105), (646, 105)], "edge acc"))
    b.append(label(598, 95, "new session,", size=11))
    b.append(label(598, 128, "same prompt", size=11))
    b.append(label(460, 210, "The prompt is the same, so session 2 starts from the cache. Session 1's transcript is "
                   "kept as it was.", "muted", 13))
    svg("handoff", 920, 230, "".join(b), "The model hands over to a new session holding only the message it wrote; "
        "context drops from 67.6K to 12.4K")


# ---------------------------------------------------------------------------------------------------- bench
def bench():
    arms = [("claude-freehand", "s1"), ("Claude Code", "s2"), ("Claude Code + plugins", "s3")]
    panels = [("Input tokens, eleven tasks", "lower is better", [1336, 3472, 11676], 11676, "{:,}K"),
              ("Wall time, eleven tasks", "lower is better", [1234, 1863, 2675], 2675, "{:,} s"),
              ("Solved, eight pass/fail tasks", "higher is better", [8, 8, 8], 8, "{} of 8"),
              ("Mean quality, three graded tasks", "higher is better", [0.90, 0.90, 0.56], 1, "{:.2f}")]
    w, h = 960, 470
    b = []
    for p, (title, sense, vals, top, fmt) in enumerate(panels):
        x0, y0 = 20 + p % 2 * 480, p // 2 * 215
        b.append(label(x0, y0 + 30, title, "b", 15, "start"))
        b.append(label(x0, y0 + 50, sense, "muted", 12, "start"))
        for i, ((arm, slot), v) in enumerate(zip(arms, vals)):
            y = y0 + 76 + i * 44
            bw = 205 * v / top
            b.append(label(x0, y + 14, arm, "", 13, "start"))
            b.append(f'<path d="M{x0 + 170},{y} h{bw - 4:.1f} a4,4 0 0 1 4,4 v16 a4,4 0 0 1 -4,4 '
                     f'h-{bw - 4:.1f} z" style="fill: var(--{slot})"><title>{escape(arm)}: {fmt.format(v)}</title>'
                     f'</path>')
            b.append(label(x0 + 176 + bw, y + 16, fmt.format(v), "b", 13, "start"))
        b.append(f'<line x1="{x0 + 170}" y1="{y0 + 68}" x2="{x0 + 170}" y2="{y0 + 76 + 3 * 44 - 12}" '
                 f'style="stroke: var(--line); stroke-width: 1"/>')
    b.append(label(20, h - 14, "Claude Opus 5.5, effort high, auto mode, one run per task. Quality 1 reaches the "
                   "task's target.", "muted", 12, "start"))
    svg("bench", w, h, "".join(b), "Over eleven tasks, input tokens: claude-freehand 1,336K, fresh Claude Code "
        "3,472K, Claude Code with plugins 11,676K. Wall time: 1,234 s, 1,863 s, 2,675 s. Pass/fail tasks solved: 8 of "
        "8 each. Mean quality on the graded tasks: 0.90, 0.90, 0.56")


# ----------------------------------------------------------------------------------------------------- turn
def turn():
    b = [box(14, 40, 130, 70, [("your message", "b", 14)], r=35),
         box(180, 40, 150, 70, [("undo point", "b", 14), ("files saved", "muted", 12)]),
         box(366, 40, 170, 70, [("the model", "b", 15)], kind="key"),
         box(720, 40, 130, 70, [("its reply", "b", 14)], r=35),
         box(886, 40, 150, 70, [("undo point", "b", 14), ("files saved", "muted", 12)])]
    chain = [(260, "your Bash rules", "permits.py"), (430, "secrets hidden", "shell.py"),
             (600, "the command", "bash, in your folder"), (770, "+ the meter line", "meter.py")]
    for i, (x, t, sub) in enumerate(chain):
        b.append(box(x, 190, 140, 70, [(t, "b", 13), (sub, "mono muted" if i != 2 else "muted", 11)],
                     kind="key" if i == 3 else "box"))
        if i:
            b.append(line([(x - 30, 225), (x - 4, 225)]))
    b.append(line([(144, 75), (176, 75)]))
    b.append(line([(330, 75), (362, 75)]))
    b.append(line([(536, 75), (716, 75)], "edge acc"))
    b.append(label(626, 66, "no command: the turn ends", size=11))
    b.append(line([(850, 75), (882, 75)]))
    b.append(line([(400, 110), (400, 150), (330, 150), (330, 186)], "edge acc"))
    b.append(label(366, 142, "bash", "mono acc", 12))
    b.append(line([(840, 186), (840, 150), (510, 150), (510, 114)], "edge acc"))
    b.append(label(675, 142, "output, exit code and the meter; repeats", size=11))
    b.append(label(525, 300, "A deny rule stops the command before it runs. A hook that fails never stops the session.",
                   "muted", 13))
    svg("turn", 1050, 320, "".join(b), "One turn: an undo point, then the model runs commands through your Bash rules "
        "and without your keys, each result coming back with the meter line, until it replies; then another undo point")


# ------------------------------------------------------------------------------------------------------ mcp
def mcp():
    b = [box(14, 80, 230, 80, [("claude-freehand mcp", "b mono", 13),
                               ("call <server> <tool> '{…}'", "mono muted", 11),
                               ("run by the model in bash", "muted", 11)], kind="key"),
         box(330, 20, 250, 80, [("your MCP servers", "b", 14), ("stdio kept running 5 idle minutes,", "muted", 11),
                                ("or http", "muted", 11)]),
         box(330, 140, 250, 80, [("claude -p, as a relay", "b", 14), ("holds your claude.ai sign-in;", "muted", 11),
                                 ("control requests only", "muted", 11)]),
         box(660, 140, 200, 80, [("claude.ai connectors", "b", 14), ("a wiki, mail, a tracker", "muted", 11)])]
    b.append(line([(244, 110), (286, 110), (286, 60), (326, 60)], "edge acc"))
    b.append(line([(244, 130), (286, 130), (286, 180), (326, 180)], "edge acc"))
    b.append(line([(580, 180), (656, 180)]))
    b.append(label(618, 170, "MCP", size=11))
    b.append(label(720, 60, "No model turn on either path: no tokens.", "b", 13, "start"))
    b.append(label(720, 82, "A Confluence read: 2.9 s cold, 0.4 s warm.", "muted", 12, "start"))
    svg("mcp", 1000, 240, "".join(b), "claude-freehand mcp reaches your MCP servers directly, and claude.ai connectors "
        "through claude -p used as a relay that sends no model turn")


# ------------------------------------------------------------------------------------------- project eval
def project_eval():
    steps = [("worktree", "git worktree at HEAD,", "one per agent"),
             ("setup", "what runs there,", "offline, as it is"),
             ("plan", "a probe per behaviour:", "task, check, budget"),
             ("run", "claude-freehand and", "claude, same model"),
             ("validate", "check · local ·", "under the caps"),
             ("discard", "then compare and", "report side by side")]
    b = []
    x = 14
    for i, (t, a, c) in enumerate(steps):
        b.append(box(x, 40, 154, 92, [(t, "b", 15), (a, "muted", 12), (c, "muted", 12)],
                     kind="key" if t in ("setup", "validate") else "box"))
        if i:
            b.append(line([(x - 18, 86), (x - 2, 86)]))
        x += 172
    b.append(label(520, 172, "Killed at the time or token cap and recorded as failed. Installs, downloads and writes "
                   "outside its folders fail the run.", "muted", 13))
    b.append(label(520, 196, "Afterwards the repository must be unchanged: its files, HEAD, status and every ref.",
                   "muted", 13))
    svg("project-eval", 1040, 220, "".join(b), "The project eval: worktree, find the local setup, plan, run on "
        "claude-freehand and claude, validate, discard and report")


for make in (architecture, meter, handoff, bench, project_eval, turn, mcp):
    make()
