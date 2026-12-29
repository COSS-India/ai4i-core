"""Shared look of the documentation diagrams: colours, fonts and drawing helpers.

Colours mean the same in every diagram:
  blue = callers, navy = gateway, teal = AI Switch services, orange = Kafka and background work,
  indigo = model servers, grey = data stores, dashed grey = external systems.
"""

from html import escape

FONT = "-apple-system, 'Helvetica Neue', Helvetica, Arial, sans-serif"
MONO = "Menlo, 'SF Mono', Consolas, monospace"

NAVY, BLUE, INDIGO, INDIGO_D = "#1e3a5f", "#2563eb", "#4f46e5", "#312e81"
ORANGE, ORANGE_D, TEAL, TEAL_D, TEAL_M = "#c2410c", "#9a3412", "#0d9488", "#065f46", "#0f766e"
SLATE, SLATE_D, DARK, INK = "#64748b", "#334155", "#0f172a", "#1e293b"
ARROW_COLOURS = [NAVY, BLUE, INDIGO, ORANGE, TEAL, TEAL_M, SLATE, SLATE_D]
WHITE, PALE, GREEN, AMBER, MINT, SKY, GREY = (
    "#ffffff", "#f8fafc", "#ecfdf5", "#fffbeb", "#f0fdfa", "#eff6ff", "#f1f5f9")
PANEL_EDGE = "#cbd5e1"
MARGIN = 12

# kind: fill, border, title colour, text colour, dashed border
KINDS = {
    "caller": (SKY, BLUE, NAVY, SLATE_D, False),
    "gateway": (NAVY, "none", WHITE, "#cbd5e1", False),
    "service": (WHITE, TEAL, TEAL_D, SLATE_D, False),
    "async": (WHITE, ORANGE, ORANGE_D, SLATE_D, False),
    "model": (INDIGO_D, "none", WHITE, "#c7d2fe", False),
    "store": (GREY, SLATE, SLATE_D, SLATE_D, False),
    "external": (GREY, SLATE, SLATE_D, SLATE, True),
    "plain": (WHITE, "#94a3b8", INK, SLATE_D, False),
}


def svg(width, height, body, title):
    """The whole file. The white ground keeps the arrows visible in a dark theme."""
    markers = "".join(
        f'<marker id="a{c[1:]}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
        f'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{c}"/></marker>\n' for c in ARROW_COLOURS)
    w, h = width + 2 * MARGIN, height + 2 * MARGIN
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" '
            f'viewBox="{-MARGIN} {-MARGIN} {w} {h}" font-family="{FONT}">\n'
            f"<title>{escape(title)}</title>\n<defs>\n{markers}</defs>\n"
            f'<rect x="{-MARGIN}" y="{-MARGIN}" width="{w}" height="{h}" fill="{WHITE}"/>\n'
            + "\n".join(body) + "\n</svg>\n")


def rect(x, y, w, h, fill, stroke="none", sw=2, rx=8, dash=False):
    d = ' stroke-dasharray="8 6"' if dash else ""
    return (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" stroke="{stroke}" '
            f'stroke-width="{sw}"{d}/>')


def text(x, y, s, size=15, fill=INK, weight="normal", anchor="middle", mono=False):
    family = f' font-family="{MONO}"' if mono else ""
    return (f'<text x="{x}" y="{y}" font-size="{size}" fill="{fill}" font-weight="{weight}" '
            f'text-anchor="{anchor}"{family}>{escape(s)}</text>')


def ground(x, y, s, size, fill=WHITE):
    """A box behind a centred text, so a line behind it does not cut through the letters."""
    w = len(s) * size * 0.56 + 8
    return f'<rect x="{x - w / 2:.1f}" y="{y - size + 1}" width="{w:.1f}" height="{size + 5}" fill="{fill}"/>'


def label(x, y, s, size=15, fill=INK):
    """Bold text on its own ground."""
    return ground(x, y, s, size) + text(x, y, s, size, fill, "bold")


def line(points, colour, sw=2.2, dash=False, head=True):
    """An arrow through the given points."""
    pts = " ".join(f"{x},{y}" for x, y in points)
    d = ' stroke-dasharray="7 5"' if dash else ""
    m = f' marker-end="url(#a{colour[1:]})"' if head else ""
    return f'<polyline points="{pts}" fill="none" stroke="{colour}" stroke-width="{sw}"{d}{m}/>'


def dot(x, y, n, colour):
    """The number of a step."""
    return f'<circle cx="{x}" cy="{y}" r="10.5" fill="{colour}"/>' + text(x, y + 4.5, str(n), 12, WHITE, "bold")


def box(x, y, w, h, title, subs=(), kind="service", size=15.5, sub=13, mono_first=False):
    """A component: a bold title, then one line for each entry of subs."""
    fill, stroke, title_colour, sub_colour, dash = KINDS[kind]
    out = [rect(x, y, w, h, fill, stroke, 1.8, 8, dash)]
    step = sub + 5
    base = y + (h - size - len(subs) * step) / 2 + size * 0.86
    out.append(text(x + w / 2, round(base, 1), title, size, title_colour, "bold"))
    out += [text(x + w / 2, round(base + (i + 1) * step, 1), s, sub, sub_colour, mono=mono_first and i == 0)
            for i, s in enumerate(subs)]
    return "".join(out)


class Sequence:
    """Numbered steps between vertical lanes, read from top to bottom."""

    def __init__(self, lanes, bottom):
        """lanes: key -> (x, width, kind, title, subtitle)."""
        self.x = {key: lane[0] for key, lane in lanes.items()}
        self.panels = []
        self.grounds = []
        self.steps = []
        self.lines = [f'<line x1="{x}" y1="70" x2="{x}" y2="{bottom}" stroke="#94a3b8" stroke-width="1.5" '
                      f'stroke-dasharray="6 5"/>' for x in self.x.values()]
        self.heads = [box(x - w / 2, 8, w, 62, title, [sub], kind, 15, 13)
                      for x, w, kind, title, sub in lanes.values()]
        self.count = 0

    def panel(self, top, bottom, name, fill=PALE, stroke=PANEL_EDGE, tag=NAVY):
        mid = (top + bottom) / 2
        self.panels.append(rect(4, top, 992, bottom - top, fill, stroke, 1.5, 12))
        self.steps += [rect(12, mid - 17, 92, 34, tag, rx=6), text(58, mid + 5, name, 15 if len(name) < 11 else 13, WHITE, "bold")]

    def step(self, y, start, end, colour, s, sub=None, bg=PALE, reply=False, mid=None):
        x1, x2 = self.x[start], self.x[end]
        d = 1 if x2 > x1 else -1
        self.count += 1
        dark = {BLUE: NAVY, TEAL: TEAL_D, TEAL_M: TEAL_D, INDIGO: INDIGO_D, ORANGE: ORANGE_D, SLATE_D: SLATE_D}[colour]
        mid = mid if mid is not None else (x1 + 27 * d + x2) / 2
        self.steps += [line([(x1, y), (x2 - 3 * d, y)], colour, dash=reply), dot(x1 + 16 * d, y, self.count, colour),
                       text(mid, y - 11, s, 14, dark, "bold")]
        self.grounds.append(ground(mid, y - 11, s, 14, bg))
        if sub:
            self.steps.append(text(mid, y + 18, sub, 12.5, DARK))
            self.grounds.append(ground(mid, y + 18, sub, 12.5, bg))

    def note(self, y, lane, s):
        """What a component does by itself."""
        w = len(s) * 7.0 + 24
        self.steps += [rect(self.x[lane] - w / 2, y, w, 30, GREEN, TEAL, 1.5, 6),
                       text(self.x[lane], y + 20, s, 13, TEAL_D, "bold")]

    def body(self):
        return self.panels + self.lines + self.grounds + self.heads + self.steps
