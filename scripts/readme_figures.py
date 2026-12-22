"""Draws the README's figures into docs/assets/readme.

Each figure is written four times: light and dark, wide (desktop) and narrow
(phone). GitHub shows an SVG through <img>, where scripts and web fonts do not
load, so the figures use system fonts and no script.

One colour has one meaning in every figure: who produced the evidence.
Blue is the user, green the user's own check, orange the agent.

In the README, each <picture> lists the narrow dark file with the media text
`prefers-color-scheme:dark`, without a space. Keep it that way. For a reader who
picked GitHub's dark theme, GitHub's script rewrites every source that says
`prefers-color-scheme: dark` and drops its width condition, so the phone figure
would show on a desktop.

    uv run python scripts/readme_figures.py
"""

from __future__ import annotations

from html import escape
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "docs" / "assets" / "readme"

THEMES = {
    "light": {
        "bg": "#ffffff", "card": "#f6f7f9", "ink": "#191919", "ink2": "#5b5b5b", "line": "#8a8a8a", "hair": "#d9dce0",
        "user": "#257de0", "check": "#009e7f", "agent": "#e55f1d", "quiet": "#b4b8bd",
        "user_wash": "#e9f2fd", "check_wash": "#e3f7f2", "agent_wash": "#fef0e8",
    },
    "dark": {
        "bg": "#0d1117", "card": "#161b22", "ink": "#efefef", "ink2": "#a6a6a6", "line": "#7a7f87", "hair": "#30363d",
        "user": "#338ced", "check": "#00a888", "agent": "#e76624", "quiet": "#59606a",
        "user_wash": "#12263d", "check_wash": "#0c2b29", "agent_wash": "#33201a",
    },
}

SANS = "system-ui, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"
MONO = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"


class Svg:
    def __init__(self, w: int, h: int, t: dict[str, str], title: str, desc: str) -> None:
        self.w, self.h, self.t = w, h, t
        self.head = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" '
            f'aria-labelledby="title desc">\n<title id="title">{escape(title)}</title>\n<desc id="desc">{escape(desc)}</desc>\n'
        )
        self.style = f"text{{font-family:{SANS};fill:{t['ink']}}}.m{{font-family:{MONO}}}"
        self.body: list[str] = []
        self.colours: set[str] = set()

    def add(self, s: str) -> None:
        self.body.append(s)

    def text(self, x: float, y: float, s: str, size: float = 14, *, fill: str = "ink", weight: int = 400,
             anchor: str = "start", mono: bool = False) -> None:
        cls = ' class="m"' if mono else ""
        self.add(f'<text{cls} x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" text-anchor="{anchor}" '
                 f'style="fill:{self.t[fill]}">{escape(s)}</text>')

    def lines(self, x: float, y: float, rows: list[str], size: float = 14, lead: float = 1.4, **kw) -> None:
        for i, row in enumerate(rows):
            self.text(x, y + i * size * lead, row, size, **kw)

    def box(self, x: float, y: float, w: float, h: float, *, fill: str = "card", stroke: str | None = "hair",
            r: float = 8, width: float = 1) -> None:
        s = f' stroke="{self.t[stroke]}" stroke-width="{width}"' if stroke else ""
        self.add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{self.t[fill]}"{s}/>')

    def source(self, x: float, y: float, w: float, h: float, colour: str, title: str, rows: list[str], size: float = 13) -> None:
        """A card for one author of evidence, with that author's colour down its edge."""
        self.box(x, y, w, h, fill=f"{colour}_wash", stroke=None)
        self.add(f'<path d="M{x + 8} {y}a8 8 0 0 0 -8 8v{h - 16}a8 8 0 0 0 8 8z" fill="{self.t[colour]}"/>')
        self.text(x + 20, y + 25, title, 15, weight=600)
        self.lines(x + 20, y + 46, rows, size, fill="ink2")

    def pill(self, cx: float, cy: float, w: float, s: str, colour: str, size: float = 13.5, h: float = 32) -> None:
        self.add(f'<rect x="{cx - w / 2}" y="{cy - h / 2}" width="{w}" height="{h}" rx="{h / 2}" fill="{self.t[colour + "_wash"]}" '
                 f'stroke="{self.t[colour]}" stroke-width="1.5"/>')
        self.text(cx, cy + size * 0.35, s, size, anchor="middle")

    def arrow(self, d: str, colour: str = "line", *, dashed: bool = False, head: bool = True, width: float = 2) -> None:
        self.colours.add(colour)
        dash = ' stroke-dasharray="6 5"' if dashed else ""
        end = f' marker-end="url(#a-{colour})"' if head else ""
        self.add(f'<path d="{d}" fill="none" stroke="{self.t[colour]}" stroke-width="{width}" stroke-linecap="round" '
                 f'stroke-linejoin="round"{dash}{end}/>')

    def render(self) -> str:
        defs = "".join(
            f'<marker id="a-{c}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse">'
            f'<path d="M0 0L10 5L0 10z" fill="{self.t[c]}"/></marker>'
            for c in sorted(self.colours)
        )
        back = f'<rect width="{self.w}" height="{self.h}" rx="10" fill="{self.t["bg"]}"/>'
        return f"{self.head}<style>{self.style}</style>\n<defs>{defs}</defs>\n{back}\n" + "\n".join(self.body) + "\n</svg>\n"


# ---------------------------------------------------------------- the problem and the idea

IDEA_TITLE = "Memory that approves itself, and memory that needs outside evidence"
IDEA_DESC = (
    "Left: a loop in which an agent writes a note, reads it in a later session, acts on it, and counts its own work as proof. "
    "Right: rka-memory. The agent's note stops at a gate. It reaches later sessions only when the user's words or the user's own "
    "check support it. Without that it is held back."
)


def _loop(s: Svg, x: float, y: float, w: float, h: float) -> None:
    """The self-approval loop on a rounded rectangle, one station on each side."""
    r = 34
    d = (f"M{x + r} {y}H{x + w - r}A{r} {r} 0 0 1 {x + w} {y + r}V{y + h - r}A{r} {r} 0 0 1 {x + w - r} {y + h}"
         f"H{x + r}A{r} {r} 0 0 1 {x} {y + h - r}V{y + r}A{r} {r} 0 0 1 {x + r} {y}Z")
    s.add(f'<path d="{d}" fill="none" stroke="{s.t["agent"]}" stroke-width="2"/>')
    for px, py, turn in ((x + w, y + h * 0.27, 90), (x + w * 0.80, y + h, 180), (x, y + h * 0.73, 270), (x + w * 0.20, y, 0)):
        s.add(f'<path d="M-5 -5L5 0L-5 5z" transform="translate({px} {py}) rotate({turn})" fill="{s.t["agent"]}"/>')
    # One claim going round. It only moves for readers who allow motion.
    s.style += (f".go{{offset-path:path('{d}');offset-rotate:0deg;display:none}}"
                "@media (prefers-reduced-motion:no-preference){.go{display:block;animation:go 9s linear infinite}}"
                "@keyframes go{to{offset-distance:100%}}")
    s.add(f'<circle class="go" r="5" fill="{s.t["agent"]}" stroke="{s.t["bg"]}" stroke-width="2"/>')
    s.pill(x + w / 2, y, 118, "writes a note", "agent")
    s.pill(x + w, y + h / 2, 104, "reads it later", "agent")
    s.pill(x + w / 2, y + h, 96, "acts on it", "agent")
    s.pill(x, y + h / 2, 104, "calls it proof", "agent")
    s.lines(x + w / 2, y + h / 2 - 5, ["No one else", "has a say"], 14, anchor="middle", fill="ink2")


def _gate(s: Svg, x: float, y: float) -> None:
    """The gate, 380 wide. The user's evidence comes from above; the agent's note waits below without it."""
    s.pill(x + 128, y, 112, "your words", "user")
    s.pill(x + 252, y, 112, "your check", "check")
    s.arrow(f"M{x + 128} {y + 17}V{y + 40}Q{x + 128} {y + 50} {x + 138} {y + 50}H{x + 178}V{y + 68}", "user")
    s.arrow(f"M{x + 252} {y + 17}V{y + 40}Q{x + 252} {y + 50} {x + 242} {y + 50}H{x + 202}V{y + 68}", "check")
    s.box(x + 150, y + 74, 80, 56, fill="card", stroke="ink", width=2)
    s.text(x + 190, y + 107, "gate", 15, weight=600, anchor="middle")
    s.pill(x + 52, y + 102, 104, "agent's note", "agent")
    s.arrow(f"M{x + 106} {y + 102}H{x + 143}", "agent")
    s.arrow(f"M{x + 232} {y + 102}H{x + 266}", "line")
    s.box(x + 272, y + 80, 108, 44, fill="card", stroke="hair")
    s.text(x + 326, y + 107, "later sessions", 13.5, anchor="middle")
    s.arrow(f"M{x + 190} {y + 132}V{y + 156}", "line", dashed=True)
    s.text(x + 190, y + 178, "no outside evidence: held back", 13.5, anchor="middle", fill="ink2")


def idea(t: dict[str, str], narrow: bool) -> Svg:
    if not narrow:
        s = Svg(840, 296, t, IDEA_TITLE, IDEA_DESC)
        s.text(196, 34, "Memory the agent approves itself", 16, weight=600, anchor="middle")
        _loop(s, 76, 84, 240, 160)
        s.add(f'<path d="M412 20V276" stroke="{t["hair"]}" stroke-width="1"/>')
        s.text(632, 34, "rka-memory", 16, weight=600, anchor="middle")
        _gate(s, 442, 84)
        return s
    s = Svg(400, 566, t, IDEA_TITLE, IDEA_DESC)
    s.text(200, 32, "Memory the agent approves itself", 17, weight=600, anchor="middle")
    _loop(s, 80, 78, 240, 160)
    s.add(f'<path d="M20 284H380" stroke="{t["hair"]}" stroke-width="1"/>')
    s.text(200, 322, "rka-memory", 17, weight=600, anchor="middle")
    _gate(s, 10, 366)
    return s


# ---------------------------------------------------------------- how a lesson gets in

HOW_TITLE = "How a lesson reaches a later session"
HOW_DESC = (
    "Three sources of evidence. The user's own words, and a check the user owns, can validate a lesson: plain code at the gate lets it "
    "into later sessions with its source shown. What the agent produced, its notes, tool output and own test runs, only makes a "
    "hypothesis, which is held. A hypothesis can still pass through a randomized trial scored by the user's check. "
    "Every event is kept in an append-only log on the user's machine, tagged with who produced it."
)
YOU = ["“From now on, always …”", "rkm confirm <id>"]
CHECK = ["one of your own tests fails", "the same way in two sessions"]
AGENT = ["its notes, its tool output,", "its own test runs"]


def how(t: dict[str, str], narrow: bool) -> Svg:
    if not narrow:
        s = Svg(840, 412, t, HOW_TITLE, HOW_DESC)
        s.text(24, 32, "Who produced the evidence", 13.5, fill="ink2")
        s.text(462, 32, "What plain code decides", 13.5, fill="ink2", anchor="middle")
        s.text(604, 32, "What the agent sees", 13.5, fill="ink2")
        s.source(24, 48, 244, 88, "user", "You", YOU)
        s.source(24, 152, 244, 88, "check", "Your check", CHECK)
        s.source(24, 256, 244, 88, "agent", "The agent", AGENT)
        s.box(388, 48, 148, 192, fill="card", stroke="ink", width=2)
        s.text(462, 138, "Gate", 19, weight=600, anchor="middle")
        s.text(462, 162, "no model involved", 13, fill="ink2", anchor="middle")
        s.arrow("M270 92H381", "user")
        s.arrow("M270 196H381", "check")
        s.arrow("M270 300H381", "agent")
        s.box(388, 270, 148, 60, fill="agent_wash", stroke="agent", width=1.5)
        s.text(462, 296, "Hypothesis", 15, weight=600, anchor="middle")
        s.text(462, 316, "held, not trusted", 13, fill="ink2", anchor="middle")
        s.arrow("M538 300H566V214H543", "check", dashed=True)
        s.lines(580, 276, ["Randomized trial: half of the", "sessions see it, and your check", "scores the difference"], 13, fill="ink2")
        s.arrow("M538 124H596", "line")
        s.box(604, 48, 212, 152, fill="card", stroke="hair")
        s.text(620, 74, "Next session starts with", 13, fill="ink2")
        s.add(f'<rect x="620" y="88" width="3" height="58" rx="1.5" fill="{t["user"]}"/>')
        s.lines(632, 101, ["The user said: “always", "write a docstring for", "every function you add”"], 13.5, lead=1.45)
        s.text(620, 180, "Each note shows its source", 13, fill="ink2")
        s.add(f'<path d="M24 366H816" stroke="{t["hair"]}" stroke-width="1"/>')
        s.text(24, 391, "Underneath: an append-only log on your machine. Every event is tagged with who produced it.", 13.5, fill="ink2")
        return s
    s = Svg(400, 760, t, HOW_TITLE, HOW_DESC)
    s.source(16, 16, 176, 122, "user", "You", ["“From now on,", "always …”", "rkm confirm <id>"], 14)
    s.source(208, 16, 176, 122, "check", "Your check", ["one of your own", "tests fails the same", "way in two sessions"], 14)
    s.arrow("M104 140V183", "user")
    s.arrow("M296 140V183", "check")
    s.box(40, 190, 320, 72, fill="card", stroke="ink", width=2)
    s.text(200, 222, "Gate", 20, weight=600, anchor="middle")
    s.text(200, 246, "plain code, no model involved", 14.5, fill="ink2", anchor="middle")
    s.arrow("M200 264V297", "line")
    s.box(40, 304, 320, 138, fill="card", stroke="hair")
    s.text(58, 330, "Next session starts with", 14.5, fill="ink2")
    s.add(f'<rect x="58" y="344" width="3" height="46" rx="1.5" fill="{t["user"]}"/>')
    s.lines(70, 360, ["The user said: “always write a", "docstring for every function”"], 15, lead=1.45)
    s.text(58, 422, "Each note shows its source", 14.5, fill="ink2")
    s.source(16, 482, 176, 122, "agent", "The agent", ["its notes, its tool", "output, its own", "test runs"], 14)
    s.arrow("M194 543H221", "agent")
    s.box(228, 508, 146, 70, fill="agent_wash", stroke="agent", width=1.5)
    s.text(301, 538, "Hypothesis", 16, weight=600, anchor="middle")
    s.text(301, 560, "held, not trusted", 14, fill="ink2", anchor="middle")
    s.arrow("M376 530H386V226H367", "check", dashed=True)
    s.lines(16, 636, ["Dashed line: a randomized trial. Half of the", "sessions see it, and your check scores the", "difference."], 14.5, fill="ink2")
    s.add(f'<path d="M16 690H384" stroke="{t["hair"]}" stroke-width="1"/>')
    s.lines(16, 716, ["Underneath: an append-only log on your", "machine, tagged with who produced what."], 14.5, fill="ink2")
    return s


# ---------------------------------------------------------------- the result

RESULT_TITLE = "Second attempts solved after hidden tests failed, of 41"
RESULT_DESC = (
    "Without the test report: 21 of 41 with no note and 24 of 41 with a note a model wrote. With the test report: 39 of 41 when a model "
    "rewrote it as a note and 40 of 41 when the agent got the test runner's own words. Claude Opus 5.5, five tasks."
)
ROWS = [
    ("quiet", "Agent is told only that hidden tests failed",
     [("No note", 21), ("Note a model wrote", 24)]),
    ("check", "Agent is told which tests failed",
     [("Note a model wrote", 39), ("Test runner's own words", 40)]),
]


def result(t: dict[str, str], narrow: bool) -> Svg:
    w, left, plot, size = (400, 16, 300, 15.0) if narrow else (840, 230, 520, 14.0)
    s = Svg(w, 344 if narrow else 264, t, RESULT_TITLE, RESULT_DESC)
    if narrow:
        s.lines(16, 30, ["Second attempts solved, of 41,", "after hidden tests failed"], 17, weight=600)
        y = 86.0
    else:
        s.text(24, 34, "Second attempts solved, of 41, after hidden tests failed", 16, weight=600)
        y = 66.0
    for colour, heading, rows in ROWS:
        s.add(f'<rect x="{16 if narrow else 24}" y="{y - 10}" width="11" height="11" rx="2.5" fill="{t[colour]}"/>')
        s.text(34 if narrow else 42, y, heading, size, fill="ink2")
        y += 12
        for label, n in rows:
            length = plot * n / 41
            if narrow:
                s.text(left, y + 17, label, size)
                y += 23
            else:
                s.text(left - 14, y + 14.5, label, size, anchor="end")
            h = 18
            s.add(f'<rect x="{left}" y="{y}" width="{plot}" height="{h}" rx="4" fill="{t["card"]}"/>')
            s.add(f'<path d="M{left} {y}h{length - 4:.1f}a4 4 0 0 1 4 4v{h - 8}a4 4 0 0 1 -4 4h-{length - 4:.1f}z" fill="{t[colour]}"/>')
            s.text(left + plot + 14, y + 14.5, str(n), size + 1, weight=600)
            y += 22 if narrow else 28
        y += 26 if narrow else 28
    return s


# ---------------------------------------------------------------- the route

ROUTE_TITLE = "Roadmap: built, to finish and verify, to compare and scale"
ROUTE: list[tuple[str, str, list[list[str]]]] = [
    ("Built", "in this repository", [
        ["Event log, lesson proposals", "and the gate"],
        ["Rule: only your words, your", "check or a trial validate"],
        ["Plugins for Claude Code and", "Codex, memory over MCP"],
        ["Test report after a failed", "check (needs setup)"],
    ]),
    ("Next: finish and verify", "not yet proven in real use", [
        ["Confirming a proposed lesson", "with a real agent and user"],
        ["Test report on a second model"],
        ["Codex in a live session"],
        ["To build: learning the right", "test command in Codex and", "DeepSeek Harness"],
    ]),
    ("Then: compare and scale", "open research", [
        ["Published memory systems", "as baselines"],
        ["A second public benchmark"],
        ["Many trials at once"],
        ["A real CI suite as the check"],
        ["An agent that tries to tamper"],
    ]),
]
ROUTE_DESC = " ".join(f"{h} ({sub}): " + "; ".join(" ".join(i) for i in items) + "." for h, sub, items in ROUTE)


def _route_column(s: Svg, x: float, y: float, k: int, size: float) -> float:
    head, sub, items = ROUTE[k]
    s.text(x, y, head, size + 2.5, weight=600)
    s.text(x, y + 20, sub, size - 0.5, fill="ink2")
    y += 48
    for item in items:
        if k == 0:
            s.add(f'<path d="M{x + 1} {y - 4.5}l3.6 3.8l7 -8" fill="none" stroke="{s.t["check"]}" stroke-width="2.4" '
                  'stroke-linecap="round" stroke-linejoin="round"/>')
        else:
            s.add(f'<circle cx="{x + 6}" cy="{y - 5}" r="4" fill="none" stroke="{s.t["ink2"]}" stroke-width="1.8"'
                  + (' stroke-dasharray="2.4 2.2"' if k == 2 else "") + "/>")
        s.lines(x + 22, y, item, size, lead=1.35)
        y += size * 1.35 * len(item) + 9
    return y


def route(t: dict[str, str], narrow: bool) -> Svg:
    if not narrow:
        s = Svg(840, 296, t, ROUTE_TITLE, ROUTE_DESC)
        xs = (24, 300, 576)
        s.add(f'<path d="M24 34H{xs[1] - 24}" stroke="{t["check"]}" stroke-width="4" stroke-linecap="round"/>')
        s.add(f'<path d="M{xs[1]} 34H{xs[2] - 24}" stroke="{t["ink2"]}" stroke-width="2.5" stroke-linecap="round"/>')
        s.add(f'<path d="M{xs[2]} 34H816" stroke="{t["line"]}" stroke-width="2.5" stroke-linecap="round" stroke-dasharray="2 8"/>')
        for k, x in enumerate(xs):
            _route_column(s, x, 68, k, 13.5)
        return s
    s = Svg(400, 640, t, ROUTE_TITLE, ROUTE_DESC)
    y = 34.0
    for k in range(3):
        y = _route_column(s, 16, y, k, 15) + 22
        if k < 2:
            s.add(f'<path d="M16 {y - 20:.0f}H384" stroke="{t["hair"]}" stroke-width="1"/>')
            y += 10
    s.h = int(y)
    s.head = s.head.replace('viewBox="0 0 400 640" width="400" height="640"', f'viewBox="0 0 400 {s.h}" width="400" height="{s.h}"')
    return s


FIGURES = {"idea": idea, "how-it-works": how, "result": result, "roadmap": route}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, draw in FIGURES.items():
        for theme, tokens in THEMES.items():
            for narrow in (False, True):
                path = OUT / f"{name}-{theme}{'-narrow' if narrow else ''}.svg"
                path.write_text(draw(tokens, narrow).render(), encoding="utf-8")
                print(path.relative_to(OUT.parent.parent.parent))


if __name__ == "__main__":
    main()
