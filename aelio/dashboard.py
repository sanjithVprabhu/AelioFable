"""The Aelio console: insight, preview, apply, verify — as one static file.

Seven screens over one analysis run, built around the action model rather than
around charts: every insight terminates in a CTA, and every Class A/B CTA
opens a preview that dry-runs the change against the historical case set
before anything is applied.

The console is a file, not a service, so it never pretends to write your repo.
Applying is `aelio apply`, which the preview drawer hands over verbatim; the
ledger it writes is what the next render reads back as `Applied 4 d ago`.
"""
from __future__ import annotations

import json
import re
import statistics
import time
from dataclasses import dataclass, field
from html import escape

from . import insights as ins
from . import ledger as ldg
from . import preview as pv
from .console_css import CSS
from .console_js import JS
from .constraints import dump_spec
from .divergence import DivergenceReport
from .events import LOOP_MARK, Case, Quality
from . import policy as pol
from . import processmap as pmap
from . import sessiondetail as sd
from .processmap_js import PM_JS
from . import severity as sev
from .metrics import (TIMING_ABSENT, TIMING_FULL, Overview, Unknown, delta_tone,
                      dead_air_max_ms, duration_ms, is_known, is_resolved,
                      terminal_activity, tile_state, timed_cases, timing_note,
                      timing_quality, wait_split_ms, wasted_spend)
from .variants import VariantRow

#: A two-option switch, both states visible, the active one filled. Clicking
#: an option selects it rather than blind-toggling, so the control says what
#: it will do before you press it.
THEME_SW = (
    '<div class="themesw" role="group" aria-label="Colour theme" id="themesw">'
    '<button type="button" data-set-theme="light" aria-pressed="false" '
    'aria-label="Light theme" title="Light theme">'
    '<svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="3.1"/>'
    '<path d="M8 1v1.7M8 13.3V15M1 8h1.7M13.3 8H15M3.05 3.05l1.2 1.2'
    'M11.75 11.75l1.2 1.2M12.95 3.05l-1.2 1.2M4.25 11.75l-1.2 1.2"/></svg>'
    '</button>'
    '<button type="button" data-set-theme="dark" aria-pressed="false" '
    'aria-label="Dark theme" title="Dark theme">'
    '<svg viewBox="0 0 16 16" aria-hidden="true">'
    '<path d="M13.4 9.7A5.8 5.8 0 0 1 6.3 2.6 5.8 5.8 0 1 0 13.4 9.7z"/></svg>'
    '</button></div>')


#: Applied before first paint so a light-theme visitor never sees a dark flash.
BOOT = (
    "(function(){var r=document.documentElement,t=null;"
    "try{t=localStorage.getItem('aelio-theme');}catch(e){}"
    "if(!t){try{t=matchMedia('(prefers-color-scheme: light)').matches?'light':'dark';}"
    "catch(e){t='dark';}}"
    "r.setAttribute('data-theme',t);})();")

NAV = [("overview", "Overview"), ("cost", "Cost"), ("reliability", "Reliability"),
       ("behaviour", "Behaviour"), ("policy", "Policy"), ("sessions", "Sessions"),
       ("actions", "Actions")]

#: Lucide, 24x24. Inner markup only — the wrapper in `_ico` supplies the
#: stroke, which is what lets them ink from the surrounding text colour.
ICONS = {
    # layout-dashboard
    "overview": '<rect width="7" height="9" x="3" y="3" rx="1"/>'
                '<rect width="7" height="5" x="14" y="3" rx="1"/>'
                '<rect width="7" height="9" x="14" y="12" rx="1"/>'
                '<rect width="7" height="5" x="3" y="16" rx="1"/>',
    # hand-coins
    "cost": '<path d="M11 15h2a2 2 0 1 0 0-4h-3c-.6 0-1.1.2-1.4.6L3 17"/>'
            '<path d="m7 21 1.6-1.4c.3-.4.8-.6 1.4-.6h4c1.1 0 2.1-.4 2.8-1.2l4.6-4.4'
            'a2 2 0 0 0-2.75-2.91l-4.2 3.9"/>'
            '<path d="m2 16 6 6"/><circle cx="16" cy="9" r="2.9"/>'
            '<circle cx="6" cy="5" r="3"/>',
    # shield-plus
    "reliability": '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18'
                   ' 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0'
                   'C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/>'
                   '<path d="M9 12h6"/><path d="M12 9v6"/>',
    # mirror-round
    "behaviour": '<path d="M10 6.6 8.6 8"/><path d="M12 18v4"/><path d="M15 7.5 9.5 13"/>'
                 '<path d="M7 22h10"/><circle cx="12" cy="10" r="8"/>',
    # file-text
    "policy": '<path d="M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706'
              'l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z"/>'
              '<path d="M14 2v5a1 1 0 0 0 1 1h5"/><path d="M10 9H8"/>'
              '<path d="M16 13H8"/><path d="M16 17H8"/>',
    # hat-glasses
    "sessions": '<path d="M14 18a2 2 0 0 0-4 0"/>'
                '<path d="m19 11-2.11-6.657a2 2 0 0 0-2.752-1.148l-1.276.61A2 2 0 0 1 12 4'
                'H8.5a2 2 0 0 0-1.925 1.456L5 11"/>'
                '<path d="M2 11h20"/><circle cx="17" cy="18" r="3"/>'
                '<circle cx="7" cy="18" r="3"/>',
    # share-2
    "actions": '<circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/>'
               '<circle cx="18" cy="19" r="3"/>'
               '<line x1="8.59" x2="15.42" y1="13.51" y2="17.49"/>'
               '<line x1="15.41" x2="8.59" y1="6.51" y2="10.49"/>',
}


def _ico(k: str) -> str:
    return (f'<svg width="16" height="16" viewBox="0 0 24 24" fill="none" '
            f'aria-hidden="true" stroke="currentColor" stroke-width="2" '
            f'stroke-linecap="round" stroke-linejoin="round">{ICONS[k]}</svg>')


# ------------------------------------------------------------- formatting

#: U+202F narrow no-break space. A grouped number that wraps mid-digit
#: is a different number to a reader; a plain thin space allows that.
THIN = " "


def tok(n) -> str:
    """Tokens with thin-space grouping. Never abbreviated where it fits."""
    if isinstance(n, Unknown) or n is None:
        return unk(n)
    return f"{int(n):,}".replace(",", THIN)


def usd(v, known: bool = True, approx: bool = False) -> str:
    """`$0.0823` under a dollar, `$13.09` above. `~` whenever inputs are partial."""
    if isinstance(v, Unknown):
        return unk(v)
    if v is None or not known:
        return unk(Unknown("some steps had no price", "gen_ai.usage.*"))
    pre = '<span class="approx" title="computed from a partial set of spans">~</span>' \
        if approx else ""
    return pre + (f"${v:,.4f}" if abs(v) < 1 else f"${v:,.2f}")


def micros(us: float | None) -> str:
    """Sub-millisecond latency is real; rounding it to `0.0ms` reads as a zero."""
    if us is None:
        return unk(Unknown("this gate build did not record its own latency",
                           "aelio.gate.latency_us"))
    if us < 1:
        return f"{us * 1000:.0f}ns"
    if us < 1000:
        return f"{us:.0f}&micro;s"
    return f"{us / 1000:.1f}ms"


def rate(num: int, den: int, digits: int = 1) -> str:
    """A rate, or raw counts when *its own* denominator is below the floor.

    The denominator is per row, not per screen: a rule with 8 applicable cases
    is in cold start while one with 40 in the same table is not.
    """
    if not den:
        return unk(Unknown("no applicable case for this rule"))
    if den < sev.MIN_N_FOR_RATES:
        return f"{num} of {den}"
    return f"{num / den * 100:.{digits}f}%"


def pct(v, digits: int = 1) -> str:
    if isinstance(v, Unknown) or v is None:
        return unk(v)
    return f"{v * 100:.{digits}f}%"


def dur(ms) -> str:
    if isinstance(ms, Unknown) or ms is None:
        return unk(ms)
    # A real sub-millisecond span rounded to "0ms" reads as a fabricated zero.
    if ms < 0.1:
        return "&lt;0.1ms"
    if ms < 10:
        return f"{ms:.1f}ms"
    if ms < 1000:
        return f"{ms:.0f}ms"
    if ms < 60_000:
        return f"{ms / 1000:.1f}s"
    return f"{ms / 60_000:.1f}m"


def rel_time(ns: float | None) -> str:
    """A relative offset that never collapses to a useless `+0.0s`."""
    if ns is None:
        return unk(Unknown("this trace source has no usable clock", "ts_end"))
    ms = ns / 1e6
    if ms < 1:
        return f"+{ms * 1000:.0f}&micro;s"
    if ms < 1000:
        return f"+{ms:.1f}ms"
    if ms < 60_000:
        return f"+{ms / 1000:.2f}s"
    return f"+{ms // 60000:.0f}m{(ms % 60000) / 1000:.0f}s"


def unk(u=None) -> str:
    """Design law #3: unknown is `unknown`, never 0 and never a dash."""
    reason = getattr(u, "reason", "not available in this log")
    attr = getattr(u, "attribute", None)
    title = f"{reason}" + (f" · missing attribute: {attr}" if attr else "")
    return f'<span class="unk" title="{escape(title)}">unknown</span>'


def tag(hue: str, text: str, pip: bool = False) -> str:
    """The brand tag: 1px border at 45%, text at full hue, no fill."""
    return f'<span class="tag {hue}">{"<i></i>" if pip else ""}{escape(text)}</span>'


def _id(*parts) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "-", "-".join(str(p) for p in parts)).strip("-")


#: §4.4 — beyond this a path is a wall, and the middle is the least
#: informative part of it. The collapsed chip expands in place.
PATH_CAP = 6


def path_chips(path, vid: str = "", repeats: dict | None = None) -> str:
    """A path as chips. Every chip is a control that lands in Sessions.

    The chip carries its own filter rather than a row-level one, so arriving
    at Sessions you see the variant *and* the step you clicked.
    """
    if not path:
        return '<span class="chip">(no tool calls)</span>'
    repeats = repeats or {}
    hide = (slice(PATH_CAP - 2, len(path) - 1) if len(path) > PATH_CAP
            else slice(0, 0))
    hidden = list(range(len(path)))[hide]
    out = []
    for i, a in enumerate(path):
        act = a.removesuffix(LOOP_MARK)
        if i:
            # The arrow into the first folded chip stays: it separates the
            # visible path from the `…` that stands in for the rest.
            fold = " folded" if (i in hidden and i != hidden[0]) else ""
            out.append(f'<span class="arrow{fold}" aria-hidden="true">'
                       f'&rarr;</span>')
        if i == (hidden[0] if hidden else -1):
            out.append(f'<button class="chip more" data-expand="1" '
                       f'aria-label="show {len(hidden)} more activities">'
                       f'&hellip;&nbsp;{len(hidden)}</button>')
        n = repeats.get(act, 0)
        rep = f'<i class="rep">&#8635;{n}</i>' if a.endswith(LOOP_MARK) and n > 1 \
            else ('<i class="rep">&#8635;</i>' if a.endswith(LOOP_MARK) else "")
        cls = "chip step" + (" folded" if i in hidden else "")
        aria = (f"{act}, step {i + 1} of {len(path)}"
                + (f", repeated {n} times" if n > 1 else ""))
        filt = f"variant:{vid}" if vid else f"tool:{act}"
        out.append(f'<button class="{cls}" data-goto="sessions" '
                   f'data-filter="{escape(filt)}" data-step="{escape(act)}" '
                   f'aria-label="{escape(aria)}">{escape(act)}{rep}</button>')
    return "".join(out)


# ----------------------------------------------------------------- charts

def spark(values: list[float], w: int = 108, h: int = 26, focal: bool = False) -> str:
    vals = [v for v in values if v is not None]
    if len(vals) < 2:
        return ""
    lo, hi = min(vals), max(vals)
    rng = (hi - lo) or 1.0
    step = w / (len(vals) - 1)
    pts = " ".join(f"{i * step:.1f},{h - 2 - (v - lo) / rng * (h - 4):.1f}"
                   for i, v in enumerate(vals))
    stroke = "var(--cream)" if focal else "var(--ink-45)"
    return (f'<svg class="spark" width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
            f'aria-hidden="true"><polyline points="{pts}" fill="none" stroke="{stroke}" '
            f'stroke-width="1.2"/></svg>')


def _cases(r) -> str:
    """Observed rows, and the population estimate when sampling makes them
    differ — showing only one of the two would be a lie either way.

    `.muted` came from the dashboard this rebuild replaced; the same role is
    `.dimr` here, and an unstyled span would read as a second real figure.
    """
    if abs(r.weight - r.n) < 0.5:
        return f"{r.n:,}"
    return (f'{r.n:,}<span class="dimr" style="font-size:11px"> of ~'
            f'{r.weight:,.0f}</span>')


def stacked_area(series_a: list[float], series_b: list[float], labels: list[str],
                 w: int = 560, h: int = 150, aria: str = "") -> str:
    """Two stacked series. Marks are white-scale; cream carries the focal one."""
    n = max(len(series_a), len(series_b))
    if n < 2:
        return ""
    a = (series_a + [0] * n)[:n]
    b = (series_b + [0] * n)[:n]
    top = max((x + y) for x, y in zip(a, b)) or 1.0
    pad_l, pad_b = 34, 16
    iw, ih = w - pad_l - 6, h - pad_b - 8
    step = iw / (n - 1)

    def y(v):
        return 8 + ih - (v / top) * ih

    bars = []
    bw = max(2.0, step * 0.62)
    for i, (x, yv) in enumerate(zip(a, b)):
        cx = pad_l + i * step - bw / 2
        h1 = (x / top) * ih
        h2 = (yv / top) * ih
        if h1 > 0:
            bars.append(f'<rect class="ser-a" x="{cx:.1f}" y="{8 + ih - h1:.1f}" '
                        f'width="{bw:.1f}" height="{h1:.1f}"/>')
        if h2 > 0:
            bars.append(f'<rect class="ser-b" x="{cx:.1f}" y="{8 + ih - h1 - h2:.1f}" '
                        f'width="{bw:.1f}" height="{h2:.1f}"/>')
    grid = "".join(
        f'<line class="grid" x1="{pad_l}" x2="{w - 6}" y1="{y(top * f):.1f}" '
        f'y2="{y(top * f):.1f}"/>' for f in (0.5, 1.0))
    ax = (f'<line class="axis" x1="{pad_l}" x2="{w - 6}" y1="{8 + ih}" y2="{8 + ih}"/>')
    ticks = (f'<text class="lbl" x="2" y="{y(top):.1f}" dy="3.5">{top:.2f}</text>'
             f'<text class="lbl" x="2" y="{8 + ih}" dy="3.5">0</text>')
    lab = ""
    if labels:
        lab = (f'<text class="lbl" x="{pad_l}" y="{h - 3}">{escape(labels[0])}</text>'
               f'<text class="lbl" x="{w - 6}" y="{h - 3}" text-anchor="end">'
               f'{escape(labels[-1])}</text>')
    return (f'<svg class="chart" viewBox="0 0 {w} {h}" role="img" '
            f'aria-label="{escape(aria)}">{grid}{"".join(bars)}{ax}{ticks}{lab}</svg>')


def line_chart(values: list[float], w: int = 560, h: int = 150, band: list[float] | None = None,
               threshold: float | None = None, labels: list[str] | None = None,
               aria: str = "") -> str:
    vals = [v for v in values if v is not None]
    if len(vals) < 2:
        return ""
    pad_l, pad_b = 34, 16
    iw, ih = w - pad_l - 6, h - pad_b - 8
    step = iw / (len(vals) - 1)
    top = max(1.0, max(vals))

    def pt(i, v):
        return f"{pad_l + i * step:.1f},{8 + ih - (v / top) * ih:.1f}"

    line = " ".join(pt(i, v) for i, v in enumerate(vals))
    band_el = ""
    if band:
        b = (band + [0] * len(vals))[:len(vals)]
        pts = " ".join(pt(i, v) for i, v in enumerate(b))
        band_el = (f'<polygon class="band" points="{pad_l},{8 + ih} {pts} '
                   f'{pad_l + iw:.1f},{8 + ih}"/>')
    th = ""
    if threshold is not None:
        ty = 8 + ih - (threshold / top) * ih
        th = (f'<line class="thresh" x1="{pad_l}" x2="{w - 6}" y1="{ty:.1f}" y2="{ty:.1f}"/>'
              f'<text class="lbl" x="{w - 6}" y="{ty - 4:.1f}" text-anchor="end">'
              f'{threshold * 100:.0f}%</text>')
    grid = (f'<line class="grid" x1="{pad_l}" x2="{w - 6}" y1="{8:.1f}" y2="{8:.1f}"/>')
    ticks = (f'<text class="lbl" x="2" y="8" dy="3.5">{top * 100:.0f}%</text>'
             f'<text class="lbl" x="2" y="{8 + ih}" dy="3.5">0</text>')
    lab = ""
    if labels:
        lab = (f'<text class="lbl" x="{pad_l}" y="{h - 3}">{escape(labels[0])}</text>'
               f'<text class="lbl" x="{w - 6}" y="{h - 3}" text-anchor="end">'
               f'{escape(labels[-1])}</text>')
    return (f'<svg class="chart" viewBox="0 0 {w} {h}" role="img" aria-label="{escape(aria)}">'
            f'{grid}{band_el}{th}<polyline class="line" points="{line}"/>'
            f'<line class="axis" x1="{pad_l}" x2="{w - 6}" y1="{8 + ih}" y2="{8 + ih}"/>'
            f'{ticks}{lab}</svg>')


def series_table(tid: str, header: tuple, rows: list[tuple]) -> str:
    """The `view as table` companion every chart and grid needs (§10)."""
    def cells(vals, tagname):
        out = []
        for n, v in enumerate(vals):
            r = "" if n == 0 else ' class="r"'
            out.append(f"<{tagname}{r}>{escape(str(v))}</{tagname}>")
        return "".join(out)
    body = "".join(f"<tr>{cells(row, 'td')}</tr>" for row in rows)
    return (f'<div class="astable" id="{tid}"><div class="scroll"><table>'
            f'<thead><tr>{cells(header, "th")}</tr></thead>'
            f'<tbody>{body}</tbody></table></div></div>')


def _join_ids(names: list[str]) -> str:
    return ins._join(list(names))


# --------------------------------------------------------- code rendering

_JSON_TOK = re.compile(
    r'("(?:[^"\\]|\\.)*")\s*:|("(?:[^"\\]|\\.)*")|(true|false|null)|(-?\d+(?:\.\d+)?)'
    r'|([{}\[\],:])')


def code_json(obj, comment: str = "", highlight: str = "") -> str:
    def paint(m):
        key, string, kw, num, punct = m.groups()
        if key is not None:
            return f"{escape(key)}<span class='pn'>:</span>"
        if string is not None:
            return f"<span class='st'>{escape(string)}</span>"
        if kw is not None:
            return f"<span class='kw'>{kw}</span>"
        if num is not None:
            return f"<span class='nu'>{num}</span>"
        return f"<span class='pn'>{escape(punct)}</span>"

    out = f"<span class='cm'>// {escape(comment)}</span>\n" if comment else ""
    for line in json.dumps(obj, indent=2, ensure_ascii=False).split("\n"):
        painted = _JSON_TOK.sub(paint, line)
        if highlight and f'"{highlight}"' in line:
            out = out.rstrip("\n") + f"<span class='hl'>{painted}</span>"
        else:
            out += painted + "\n"
    return f"<div class='codeblk'>{out.rstrip(chr(10))}</div>"


# --------------------------------------------------------- <InsightCard/>

#: Severity is computed (§2.5); the tag pattern carries the hue in a hairline.
SEV_HUE = {"HIGH": "bad", "MEDIUM": "warn", "LOW": "plain", "INFO": "plain"}


@dataclass
class Ctx:
    """Everything a card needs to know about the world around it."""
    cases: list[Case]
    entries: list[ldg.Entry]
    window_days: object
    spend_known: bool = True
    role: str = "owner"
    ledger_path: str = "actions.jsonl"
    spec_path: str = "constraints.yaml"
    actor: str = "you"
    targets: dict = field(default_factory=dict)
    cold: bool = False


def _impact_chip(i: ins.Insight, ctx: Ctx) -> str:
    """Money or a count of the bad thing, plus its share. Never a bare %."""
    s = i.scored
    # §8: below the cold-start floor a share is a percentage, so it is suppressed.
    share = (f' · {s.impact_share:.1%} of spend'
             if s.impact_share is not None and not s.cold else "")
    if i.impact_usd is not None:
        return (f'<div class="impact">{usd(i.impact_usd, approx=not ctx.spend_known)}'
                f'{share}</div>')
    if i.impact_tokens:
        tshare = (f' · {s.impact_share:.1%} of tokens'
                  if s.impact_share is not None and not s.cold else "")
        return f'<div class="impact">{tok(i.impact_tokens)} tokens{tshare}</div>'
    if i.impact_count is not None:
        return f'<div class="impact">{i.impact_count:,} {escape(i.impact_unit)}</div>'
    return ""


def _triage_cmd(vid: str, state: str, ctx: Ctx) -> str:
    """§3 — a verdict is a ledger line, not a browser toggle.

    The console is one static file; it cannot write your ledger. It hands you
    the exact command instead, reason placeholder included, so the decision and
    the reason land together or not at all.
    """
    return (f'aelio triage {vid} {state} --reason "why" '
            f'--ledger {ctx.ledger_path or "actions.jsonl"}')


def _cta_button(i: ins.Insight, c: ins.CTA, ctx: Ctx, key: str) -> str:
    cls = "btn primary" if c.primary else "btn"
    attrs = f'data-cls="{c.cls}"'
    if ctx.role != "owner" and c.needs_preview:
        return (f'<button class="{cls}" disabled title="Ask an owner to apply" '
                f'{attrs}>{escape(c.label)}</button>')
    if c.needs_preview:
        return (f'<button class="{cls}" data-preview="{key}" {attrs} '
                f'aria-haspopup="dialog">{escape(c.label)}</button>')
    if c.kind == "nav":
        screen = "sessions" if (":" in c.target or c.target in
                                ("has-loop", "outcome:abandoned")) else (c.target or "sessions")
        filt = c.target if screen == "sessions" else ""
        src = ""
        if filt:
            src = f' data-from="{escape(i.title)}"'
            if i.impact_count is not None:
                src += f' data-count="{i.impact_count}"'
        return (f'<button class="{cls}" data-goto="{screen}" data-filter="{escape(filt)}"'
                f'{src} {attrs}>{escape(c.label)}</button>')
    if c.kind in ("copy", "ticket"):
        why = f' title="{escape(c.note)}"' if c.note else ""
        return (f'<button class="{cls}" data-copy="{escape(c.payload or i.recommendation)}" '
                f'{attrs}{why}>{escape(c.label)}</button>')
    if c.kind == "triage":
        vid, _, state = c.target.partition(":")
        return (f'<button class="{cls}" '
                f'data-copy="{escape(_triage_cmd(vid, state, ctx))}" {attrs} '
                f'title="Copies the command that records this verdict in the '
                f'action ledger, with your reason.">{escape(c.label)}</button>')
    if c.kind == "subscribe":
        return (f'<button class="{cls}" data-copy="aelio alert --when {escape(c.target)}" '
                f'{attrs}>{escape(c.label)}</button>')
    if c.kind == "export":
        return (f'<button class="{cls}" data-copy="aelio analyze . --export '
                f'{escape(c.target)}.csv" {attrs}>{escape(c.label)}</button>')
    return f'<button class="{cls}" {attrs}>{escape(c.label)}</button>'


def _dismiss_menu(i: ins.Insight, ctx: Ctx) -> str:
    base = f"aelio dismiss --insight {i.finding_id} --ledger {ctx.ledger_path} --reason"
    items = "".join(
        f'<li><button data-copy="{escape(base)} {r}">{escape(label)}</button></li>'
        for label, r in (("Not a problem", "not-a-problem"),
                         ("Expected behaviour", "expected"),
                         ("Snooze 30 days", "snooze-30d")))
    return ('<div class="menu"><button class="btn ghost" aria-haspopup="menu" '
            'aria-expanded="false">Dismiss &#9662;</button>'
            f'<ul role="menu">{items}</ul></div>')


def insight_card(i: ins.Insight, ctx: Ctx, previews: dict) -> str:
    s = i.scored
    applied = ldg.applied_for(ctx.entries, i.finding_id)
    ev = "".join(f'<span><b>{escape(e.value)}</b> {escape(e.label)}</span>'
                 for e in i.evidence)
    cnt = f' data-count="{i.impact_count}"' if i.impact_count is not None else ""
    drill = (f'<button class="drill" data-goto="sessions" '
             f'data-filter="{escape(i.drill)}" data-from="{escape(i.title)}"{cnt}>'
             f'&rarr; view sessions</button>' if i.drill else "")
    claim = escape(i.claim) + (f" {unk(i.unknown)}" if i.unknown is not None else "")

    if applied:
        age = max(0, (time.time() - applied.applied_at) / 86400)
        actions = (f'<span class="applied-note">Applied <b>{age:.0f} d ago</b> · '
                   f'<b>{escape(applied.mode)}</b> · by {escape(applied.actor)}</span>'
                   f'<button class="btn ghost" data-goto="actions">view impact</button>')
    else:
        btns = []
        for n, c in enumerate(i.ctas):
            key = _id(i.finding_id, n)
            if c.needs_preview:
                previews[key] = (i, c)
            btns.append(_cta_button(i, c, ctx, key))
        btns.append('<span class="mobile-lock">Apply changes on desktop</span>')
        btns.append(_dismiss_menu(i, ctx))
        actions = "".join(btns)

    conf = (f'<span class="conf c-{s.confidence_label}">confidence: '
            f'{s.confidence_label} (n={s.n})</span>')
    rec = f'<div class="rec">{escape(i.recommendation)}</div>' if i.recommendation else ""
    return (
        f'<article class="insight{" applied" if applied else ""}" id="ins-{_id(i.finding_id)}">'
        f'<div class="ihead">{tag(SEV_HUE[s.severity], s.severity, s.severity == "HIGH")}'
        f'<h3>{escape(i.title)}</h3>{_impact_chip(i, ctx)}</div>'
        f'<p class="claim">{claim}</p>'
        f'<div class="ev">{ev}{drill}</div>{rec}'
        f'<div class="actions">{actions}<span class="grow"></span>{conf}</div></article>')


def _config_preview(i: ins.Insight, c: ins.CTA) -> str:
    """Class B: a config change Aelio owns, described exactly."""
    what = c.target or i.recommendation
    if what.startswith("prune:"):
        tools = what.split(":", 1)[1].split(",")
        rows = "".join(f'<div><span class="cid">{escape(t)}</span>'
                       f'{tag("plain", "never fired")}</div>' for t in tools)
        return (f'<div class="sect"><h4>Tools removed from the offered surface</h4>'
                f'<div class="blocklist">{rows}</div></div>'
                f'<div class="sect"><h4>Token reduction</h4><div class="arith">'
                f'schema tokens per call are not in this trace stream\n'
                f'<span class="tot">= {unk(Unknown("tool schema size is not instrumented", "tool.schema_tokens"))} '
                f'per request</span></div></div>')
    return (f'<div class="sect"><h4>What changes</h4><div class="arith">'
            f'{escape(what)}</div></div>')


def preview_drawer(key: str, i: ins.Insight, c: ins.CTA, ctx: Ctx) -> str:
    can_block = ldg.can_block(ctx.entries, c.rule.id if c.rule else (c.target or i.id))
    body_parts: list[str] = []
    predicted = ""

    enforceable = True
    if c.rule is not None:
        p = pv.build(c.rule, ctx.cases)
        enforceable = p.enforceable
        valid = tag("ok", "valid", True) if p.valid else tag("bad", "invalid", True)
        body_parts.append(
            f'<div class="sect"><h4>Rule <span class="dim">— editable</span> {valid}</h4>'
            f'<textarea class="yaml" id="y-{key}" spellcheck="false" '
            f'aria-label="rule YAML">{escape(p.yaml)}</textarea></div>')

        if not p.enforceable:
            body_parts.append(
                f'<div class="gatenote show" style="margin:0 0 14px">'
                f'<b>Detection only.</b> A <span class="mono">{escape(p.rule.type)}</span> '
                f'rule is a whole-case shape — it cannot be decided at dispatch, because '
                f'what it requires has not happened yet when the call is made. Aelio will '
                f'flag these sessions; it will not block them.</div>')

        fp_rate = p.fp_rate
        risk_cls = "fig risk" if p.false_positives else "fig"
        second = (f'<div class="fig"><div class="k">Would have flagged</div>'
                  f'<div class="v">{len(p.flagged)}</div><div class="s">sessions</div></div>'
                  if not p.enforceable else
                  f'<div class="fig"><div class="k">Would have blocked</div>'
                  f'<div class="v">{len(p.blocks)}</div><div class="s">calls</div></div>')
        fp_note = ("blocks in sessions that succeeded anyway" if p.false_positives
                   else "no blocks hit a healthy session")
        saved_unit = (tok(p.saving.tokens) + " tokens" if p.saving.kind == "tokens"
                      else "sessions flagged" if p.saving.kind == "detection"
                      else "calls prevented")
        risk = ('<div class="fig"><div class="k">False-positive risk</div>'
                '<div class="v">n/a</div><div class="s">nothing is blocked, so nothing '
                'can be blocked wrongly</div></div>'
                if not p.enforceable else
                f'<div class="{risk_cls}"><div class="k">False-positive risk</div>'
                f'<div class="v">{p.false_positives}</div>'
                f'<div class="s">{fp_note}'
                f'{f" · {fp_rate:.0%} of blocks" if fp_rate else ""}</div></div>')
        saved = (f'<div class="fig"><div class="k">Would have saved</div>'
                 f'<div class="v">{usd(p.saving.usd) if p.saving.kind == "tokens" else p.saving.prevented_calls}</div>'
                 f'<div class="s">{saved_unit}</div></div>')
        body_parts.append(
            f'<div class="sect"><div class="figs">'
            f'<div class="fig"><div class="k">Cases affected</div>'
            f'<div class="v">{p.cases_affected}</div>'
            f'<div class="s">of {p.cases_total}</div></div>'
            f'{second}{risk}{saved}</div></div>')

        arith = "\n".join(escape(line) for line in p.saving.lines[:-1])
        last = escape(p.saving.lines[-1]) if p.saving.lines else ""
        bound = ("\nupper bound: assumes the session stops at the limit"
                 if p.saving.upper_bound else "")
        body_parts.append(
            f'<div class="sect"><h4>Arithmetic</h4><div class="arith">{arith}'
            f'<span class="tot">{last}{escape(bound)}</span></div></div>')

        if p.blocks:
            rows = "".join(
                f'<div><span class="cid">{escape(b.case_id[:26])}</span>'
                f'<span class="dim">{escape(b.tool)}</span>'
                f'{tag("bad", "would block") if not b.in_resolved_case else tag("warn", "in a healthy session")}'
                f'</div>' for b in p.blocks[:40])
            more = (f'<div><span class="cid dim">+ {len(p.blocks) - 40} more</span></div>'
                    if len(p.blocks) > 40 else "")
            body_parts.append(
                f'<div class="sect"><h4>Calls it would have blocked</h4>'
                f'<div class="blocklist">{rows}{more}</div></div>')
        predicted = f"{p.saving.usd:.6f}" if p.saving.usd else "0"
    else:
        body_parts.append(_config_preview(i, c))

    target = c.rule.id if c.rule else (c.target or i.id)
    metric = ("tool_repeats_per_case" if c.rule and "max_tool_repeats" in c.rule.params
              else "spend_per_case" if c.rule and "per_case_tokens" in c.rule.params
              else "abandoned_share")
    cmd = (f"aelio apply --insight {i.id} --target {target} --mode __MODE__ "
           f"--spec {ctx.spec_path} --ledger {ctx.ledger_path} "
           f"--metric {metric} --predicted {predicted or '0'}")

    gate_detect = ('<div class="gatenote show">Warn and block are unavailable: this rule '
                   'is evaluated over a whole case, not at the moment of a call.</div>')
    block_attr = "1" if can_block else "0"
    gate = ("" if can_block else
            '<div class="gatenote"><b>Block needs an observe run first.</b> '
            'Nothing in the ledger shows this rule running in observe mode, so its '
            'false-positive rate has never been measured on live traffic. '
            '<label><input type="checkbox"> I understand, enable block anyway</label></div>')

    return (
        f'<aside class="drawer" id="dr-{key}" role="dialog" aria-modal="true" '
        f'aria-hidden="true" aria-label="Preview: {escape(c.label)}">'
        f'<header><h2>{escape(c.label)}</h2>'
        f'<button class="btn ghost" data-close aria-label="Close preview">&times;</button>'
        f'</header>'
        f'<div class="scrollbody">'
        f'<p class="caption">{escape(i.claim)}</p>'
        f'{"".join(body_parts)}'
        f'<div class="sect"><h4>Enforcement mode</h4>'
        f'<div class="modes" data-mode="observe" data-can-block="{block_attr}" '
        f'role="group" aria-label="Enforcement mode">'
        f'<button class="on" data-mode="observe">Observe</button>'
        f'<button data-mode="warn"{" disabled" if not enforceable else ""}>Warn</button>'
        f'<button data-mode="block"{" disabled" if not enforceable else ""}>Block</button>'
        f'</div>{gate_detect if not enforceable else gate}</div>'
        f'<div class="sect"><h4>Apply</h4>'
        f'<div class="codeblk" data-applycmd="{escape(cmd)}">{escape(cmd.replace("__MODE__", "observe"))}</div>'
        f'</div></div>'
        f'<footer>'
        f'<button class="btn primary" data-copy-from="#dr-{key} [data-applycmd]" '
        f'data-copy="">Copy apply command</button>'
        + (f'<button class="btn" data-copy-from="#y-{key}" data-copy="">Copy rule YAML</button>'
           if c.rule is not None else "")
        + '<button class="btn ghost" data-close>Cancel</button>'
        '<p class="applynote">Aelio applies this from the CLI. The console is a static '
        'file and will not edit your repo behind your back — running the command writes '
        'the rule and the ledger entry that this card reads back.</p>'
        '</footer></aside>')


# ------------------------------------------------------------------ shell

def version_health(cases) -> dict:
    """Which change-attribution attributes actually arrive on these spans.

    `aelio.prompt_version` is the one field in the data contract that cannot be
    backfilled: every day it is missing is a day of history permanently
    unavailable for comparison. That earns a place on the trust line rather
    than a paragraph at the bottom of one screen (§6.2).
    """
    svc = sorted({e.version for c in cases for e in c.events if e.version})
    pv = sorted({e.prompt_version for c in cases for e in c.events
                 if e.prompt_version})
    return {"service": svc, "prompt": pv,
            "attributes_present": bool(svc or pv),
            "distinct": svc or pv}


def trust_line(q: Quality | None, o: Overview, env: str | None,
               vh: dict | None = None) -> str:
    """The product's credibility, sticky under the top bar on every screen."""
    if q is None:
        return ('<div class="trust t-warn"><b class="head">no quality record</b>'
                '<span class="sep">·</span>this render did not carry one</div>')
    ratio = q.usage_complete_ratio
    if ratio is None:
        cls, head = "t-warn", "no LLM spans"
    elif ratio >= 0.98:
        cls, head = "t-ok", f"{ratio:.0%} priced"
    elif ratio >= 0.90:
        cls, head = "t-warn", f"{ratio:.0%} priced"
    else:
        cls, head = "t-bad", f"{ratio:.0%} priced"
    missing = q.llm_spans - q.llm_spans_with_usage
    bits = [f'<b>{tok(q.spans_total)}</b> spans',
            f'<b class="head">{head}</b>' +
            (f' <span class="dim">({tok(missing)} spans missing usage)</span>'
             if missing else ""),
            f'<b>{tok(q.unmapped_spans)}</b> unmapped',
            f'<b>{tok(q.orphan_spans)}</b> orphan']

    # `100% sample` used to be a literal here, which is exactly the fabricated
    # number this trust line exists to prevent. Ask the log instead.
    samp = getattr(q, "sampling", None)
    if samp is None or not samp.spans:
        bits.append('<b>100%</b> sample')
    elif samp.is_sampled:
        cls = "t-warn" if cls == "t-ok" else cls
        rate = samp.effective_rate
        bits.append(f'<b class="miss" title="{escape(samp.describe())}">'
                    f'sampled &middot; ~{rate:.0%} of traffic retained</b>')
    elif samp.spans_with_weight == 0:
        bits.append(f'<b title="{escape(samp.describe())}">'
                    f'<span class="dim">sampling</span> unreported</b>')
    else:
        bits.append('<b>100%</b> sample')

    if getattr(q, "truncated_spans", 0):
        cls = "t-warn" if cls == "t-ok" else cls
        bits.append(f'<b class="miss" title="SDK span limits drop data silently; '
                    f'anything concluded from these spans is suspect.">'
                    f'{tok(q.truncated_spans)} truncated</b> '
                    f'<span class="dim">({tok(q.dropped_fields)} fields)</span>')
    if vh is not None and not vh["prompt"]:
        cls = "t-warn" if cls == "t-ok" else cls
        bits.append('<b class="miss" title="aelio.prompt_version cannot be '
                    'backfilled. Until it arrives, no deploy can be compared '
                    'to another.">&#9888; no prompt_version</b>')
    if env:
        bits.append(f'<b>{escape(env)}</b>')
    sep = '<span class="sep">·</span>'
    return (f'<div class="trust {cls}" role="status">' + sep.join(bits) +
            f'{sep}<button class="btn ghost" data-goto="actions">data quality</button></div>')


def top_bar(title: str, subtitle: str, o: Overview, entries: list[ldg.Entry],
            env: str | None, versions: list[str]) -> str:
    unverified = sum(1 for e in entries
                     if e.status == "active" and not e.is_dismissal)
    ver = ""
    if versions:
        opts = "".join(f"<option>{escape(v)}</option>" for v in versions[:8])
        ver = (f'<select class="pill sel" aria-label="Version to compare">{opts}</select>'
               if len(versions) > 1 else f'<span class="pill">{escape(versions[0])}</span>')
    return (
        f'<div class="topbar">'
        f'<strong style="font:700 15px/1 var(--sans);letter-spacing:-.02em;color:var(--ink)">'
        f'{escape(subtitle or "service")}</strong>'
        + (f'<span class="pill">{escape(env)}</span>' if env else "")
        + f'<span class="pill">{escape(_window_label(o))}</span>'
        + ver
        + f'<span class="grow"></span>'
        f'<span class="pill"><span class="dot live"></span>ingest</span>'
        f'<button class="pill sel" data-goto="actions">ledger '
        f'<b style="color:var(--ink)">{unverified}</b></button>'
        f'{THEME_SW}'
        f'</div>')


def _window_label(o: Overview) -> str:
    if not is_known(o.window_days):
        return "all time"
    secs = o.window_days * 86400
    if secs < 90:
        return f"{secs:.0f}s window"
    if secs < 5400:
        return f"{secs / 60:.0f}m window"
    if o.window_days < 1:
        return f"{o.window_days * 24:.1f}h window"
    return f"{o.window_days:.0f}d window"


# ---------------------------------------------------------------- screens

def context_bar(o: Overview, q: Quality | None, subtitle: str) -> str:
    """The counts that failed the tile contract (§3): orientation, not decisions."""
    bits = [f"{o.case_count:,} cases", f"{o.variant_count} variants"]
    if q:
        bits.append(f"{tok(q.spans_total)} spans")
    bits.append(f"{tok(o.tokens_in + o.tokens_out)} tokens")
    bits.append(usd(o.spend_total, o.spend_known))
    if subtitle:
        bits.append(escape(subtitle))
    return ('<div class="ctxbar">' + '<span class="sep">·</span>'.join(
        f"<span>{b}</span>" for b in bits) + '</div>')


def _tile(*, label: str, value: str, basis: str, metric: str, o: Overview,
          targets: dict, ok_cta: tuple[str, str], fix_cta: str = "",
          spark_key: str = "", raw=None, note: str = "") -> str:
    """Five parts, always: label · value · basis · comparison · CTA (§3)."""
    target = targets.get(metric)
    state = tile_state(metric, raw if raw is not None else 0, target)
    d = o.deltas.get(metric)
    if d is None or not is_known(d):
        why = getattr(d, "reason", "no previous period to compare against")
        delta = f'<span class="delta flat" title="{escape(why)}">no baseline</span>'
    else:
        tone = delta_tone(metric, d)
        arrow = "&uarr;" if d > 0 else "&darr;" if d < 0 else "&ndash;"
        delta = f'<span class="delta {tone}">{arrow} {abs(d) * 100:.1f}%</span>'
    if target is None:
        comparison = ('<span class="notarget">no target set '
                      f'<button class="lnk" data-copy="aelio target --set {metric}=…">'
                      'set target</button></span>')
    else:
        if o.cold_start and metric in ("silent_failure_rate", "adherence",
                                       "wasted_share", "completion_rate"):
            fmt = f"{target:g}"          # no percentages below the cold-start floor
        else:
            fmt = (pct(target) if metric in ("silent_failure_rate", "adherence",
                                             "wasted_share")
                   else dur(target) if metric.startswith("t_")
                   else usd(target))
        comparison = f'<span class="tgt">target {fmt}</span>'
    cta = (f'<button class="cta fix" data-preview="{fix_cta}">{escape(ok_cta[0])}</button>'
           if fix_cta and state in ("warn", "bad")
           else f'<button class="cta" data-goto="{ok_cta[1]}">{escape(ok_cta[0])} &rarr;</button>')
    sp = spark(o.sparks.get(spark_key, []), focal=(state == "bad")) if spark_key else ""
    foot = (f'<div class="tnote" title="{escape(note)}">{escape(note)}</div>'
            if note else "")
    # The comparison and the verb are grouped so they can sit on the floor of
    # the tile: the grid stretches all five to the tallest, and a tile with an
    # extra note would otherwise put its target line where its neighbour puts
    # its basis. Reading across the row is the whole point of a KPI row.
    return (f'<div class="kpi s-{state}"><div class="k">{escape(label)}</div>'
            f'<div class="row"><div class="v">{value}</div>{sp}</div>'
            f'<div class="basis">{basis}</div>{foot}'
            f'<div class="kfoot"><div class="row">{comparison}{delta}</div>'
            f'{cta}</div></div>')


def screen_overview(o: Overview, waste, insight_list, ctx: Ctx, previews,
                    rows, quality, subtitle: str) -> str:
    h = ['<section class="screen on" id="s-overview">']
    h.append(context_bar(o, quality, subtitle))
    if o.cold_start:
        h.append(f'<div class="banner"><b>{o.case_count} cases is not enough to rank '
                 f'variants or trust rates.</b> Percentages are suppressed below '
                 f'{sev.MIN_N_FOR_RATES} cases and confidence reads low throughout; '
                 f'numbers stabilise around 100.</div>')

    approx = not o.spend_known
    cold = o.cold_start
    t = ctx.targets

    # --- the five tiles that pass the contract --------------------------
    waste_key = _stacked_key(previews)
    h.append('<div class="kpis">')
    h.append(_tile(
        label="Cost per resolved session",
        value=usd(o.cost_per_resolved, approx=approx),
        basis=f'{usd(o.spend_total, o.spend_known, approx)} over {o.n_resolved:,} resolved',
        metric="cost_per_resolved", o=o, targets=t, raw=o.cost_per_resolved,
        ok_cta=("Break down", "cost"), spark_key="spend"))
    h.append(_tile(
        label="Wasted spend",
        value=usd(waste.total, approx=bool(waste.excluded)),
        basis=(f'of {usd(o.spend_total, o.spend_known)} total' if cold else
               f'{waste.total / o.spend_total:.1%} of '
               f'{usd(o.spend_total, o.spend_known)}' if o.spend_known and o.spend_total
               else 'share unknown'),
        metric="wasted_share", o=o, targets=t,
        raw=(waste.total / o.spend_total) if o.spend_known and o.spend_total else None,
        ok_cta=("Recover this", "cost"), fix_cta=waste_key,
        note=waste.footnote))
    h.append(_tile(
        label="Silent failure rate",
        value=(f"{o.n_abandoned:,} of {o.case_count:,}" if cold
               else pct(o.silent_failure_rate)),
        basis=(f'{o.n_abandoned:,} of {o.case_count:,}, no terminal activity'
               if not cold else 'rate suppressed below 30 cases'),
        metric="silent_failure_rate", o=o, targets=t, raw=o.silent_failure_rate,
        ok_cta=("View funnel", "reliability"), spark_key="silent"))
    h.append(_tile(
        label="Policy adherence",
        value=pct(o.adherence) if not cold else escape(o.adherence_detail or "unknown"),
        basis=escape(o.adherence_detail or "no spec supplied"),
        metric="adherence", o=o, targets=t, raw=o.adherence,
        ok_cta=("View rules", "policy")))
    timed_note = (f'{o.n_timed:,} of {o.case_count:,} cases timed'
                  if o.n_timed != o.case_count else f'{o.case_count:,} cases')
    h.append(_tile(
        label="P95 time to resolution",
        value=dur(o.t_resolution_p95),
        basis=f'p50 {dur(o.t_resolution_p50)} · {timed_note}',
        metric="t_resolution_p95", o=o, targets=t, raw=o.t_resolution_p95,
        ok_cta=("Where time goes", "reliability"), spark_key="duration"))
    h.append('</div>')

    # --- ledger ribbon: the only good news on the page -------------------
    live = [e for e in ctx.entries if not e.is_dismissal]
    active = [e for e in live if e.status == "active"]
    observed_yr, measuring = 0.0, 0
    for e in live:
        obs = ldg.observed_impact(e, ctx.cases)
        if obs.measuring:
            measuring += 1
        elif obs.value:
            observed_yr += obs.value
    reverted = sum(1 for e in live if e.status == "reverted")
    h.append(
        f'<div class="ribbon"><span class="saved">SAVED TO DATE '
        f'<b>{usd(observed_yr)}</b></span>'
        f'<span class="sep">·</span><span>{len(active)} actions active</span>'
        f'<span class="sep">·</span><span>{reverted} reverted</span>'
        f'<span class="sep">·</span><span>{measuring} measuring</span>'
        f'<button class="btn ghost grow" data-goto="actions">Action ledger &rarr;</button>'
        f'</div>')

    # --- findings, ranked ------------------------------------------------
    shown = [i for i in insight_list if not i.suppressed]
    hidden = [i for i in insight_list if i.suppressed]
    h.append('<div class="card"><header><h2>Findings</h2>'
             '<span class="sub">ranked by impact · severity computed</span></header>'
             '<div class="body">')
    if not shown:
        dismissed = sum(1 for e in ctx.entries if e.is_dismissal)
        applied_n = len(active)
        h.append(f'<div class="empty"><b>Nothing above threshold this period.</b>'
                 f'{dismissed} dismissed, {applied_n} applied. '
                 f'<button class="btn ghost" data-goto="actions">view ledger</button></div>')
    for i in shown[:5]:
        h.append(insight_card(i, ctx, previews))
    if len(shown) > 5:
        h.append(f'<div class="more">{len(shown) - 5} more findings '
                 f'<button class="lnk" data-goto="cost">on the Cost screen</button></div>')
    if hidden:
        h.append(f'<div class="more">{len(hidden)} findings below the materiality '
                 f'threshold <button class="lnk" data-table="supp">show</button>'
                 f'<div class="astable" id="supp">'
                 + "".join(f'<div class="suppline">{escape(i.title)} · '
                           f'{usd(i.impact_usd) if i.impact_usd is not None else "—"} · '
                           f'{i.scored.severity}</div>' for i in hidden)
                 + '</div></div>')
    h.append('</div></div>')

    # --- two trends ------------------------------------------------------
    labels = ["start", "now"]
    res = o.sparks.get("spend", [])
    aban = [max(0.0, s * r) for s, r in zip(res, o.sparks.get("silent", []))]
    resolved_only = [max(0.0, s - a) for s, a in zip(res, aban)] if aban else res
    h.append('<div class="grid2">')
    h.append(
        '<div class="card"><header><h2>Cost per outcome</h2>'
        '<button class="btn ghost grow" data-table="t-cost">View as table</button>'
        '</header><div class="body">'
        f'<p class="caption"><b>{usd(o.spend_abandoned, o.spend_known, approx)}</b> of '
        f'spend resolved nothing this period.</p>'
        + stacked_area(resolved_only, aban, labels,
                       aria=f"spend on resolved versus abandoned sessions; "
                            f"{usd(o.spend_abandoned, o.spend_known)} resolved nothing")
        + series_table("t-cost", ("Bucket", "Spend"),
                       [(f"{n + 1}", usd(v)) for n, v in enumerate(res)])
        + '</div></div>')
    comp = o.sparks.get("completion", [])
    worst = ""
    if comp:
        wi = min(range(len(comp)), key=lambda k: comp[k])
        worst = f"Worst bucket ran at {comp[wi]:.0%} completion."
    h.append(
        '<div class="card"><header><h2>Reliability</h2>'
        '<button class="btn ghost grow" data-table="t-rel">View as table</button>'
        '</header><div class="body">'
        f'<p class="caption">{escape(worst) or "Not enough buckets to trend."}</p>'
        + line_chart(comp, band=o.sparks.get("silent", []),
                     threshold=t.get("completion_rate", 0.85), labels=labels,
                     aria=f"completion rate with the silent-failure band. {worst}")
        + series_table("t-rel", ("Bucket", "Completion"),
                       [(f"{n + 1}", pct(v)) for n, v in enumerate(comp)])
        + '<div class="actions"><button class="btn ghost" '
          'data-copy="aelio alert --when completion_rate&lt;0.85">Alert me below 85%'
          '</button></div></div></div>')
    h.append('</div>')

    saving = sum(i.impact_usd or 0 for i in shown)
    h.append(
        f'<div class="footstrip">Projected monthly '
        f'<b>{usd(o.projected_monthly, approx=True) if is_known(o.projected_monthly) else unk(o.projected_monthly)}'
        f'</b> at current run rate<span class="sep">·</span>'
        f'<b>{usd(saving, approx=True)}</b> if all open findings applied'
        f'<button class="btn ghost grow" data-copy="aelio digest --weekly --email">'
        f'Email me this weekly</button></div>')
    h.append('</section>')
    return "".join(h)


def _stacked_key(previews) -> str:
    for key, (i, c) in previews.items():
        if c.needs_preview:
            return key
    return ""


def _spend_dim(cases: list[Case], rows: list[VariantRow], key: str) -> list[tuple]:
    """(name, spend, cases, known) for one attribution dimension."""
    acc: dict[str, list] = {}

    def add(name, cost, n=1):
        e = acc.setdefault(str(name), [0.0, 0, True])
        if cost is None:
            e[2] = False
        else:
            e[0] += cost
        e[1] += n

    if key == "variant":
        for r in rows:
            acc[r.variant_id] = [r.spend, r.n, r.spend_known]
    elif key == "outcome":
        for c in cases:
            add(c.outcome or ("resolved" if is_resolved(c, terminal_activity(c))
                              else "abandoned"), c.cost)
    elif key == "model":
        for c in cases:
            models = {e.model for e in c.events if e.kind == "call_llm" and e.model}
            for m in (models or {"unknown"}):
                add(m, (c.cost or 0) / max(len(models), 1) if c.cost is not None else None)
    elif key == "tool":
        for c in cases:
            tools = [e.activity for e in c.events if e.kind == "execute_tool"]
            for t in set(tools):
                share = tools.count(t) / len(tools) if tools else 0
                add(t, (c.cost * share) if c.cost is not None else None)
    return sorted(((k, v[0], v[1], v[2]) for k, v in acc.items()),
                  key=lambda x: -x[1])[:10]


def screen_cost(cases, rows, o: Overview, insight_list, ctx: Ctx, previews) -> str:
    h = ['<section class="screen" id="s-cost"><h1>Cost</h1>'
         '<p class="lede">Where the spend is, and which lever removes it.</p>']
    approx = not o.spend_known

    # 2.1 spend attribution
    dims = [("variant", "by variant"), ("tool", "by tool"), ("model", "by model"),
            ("outcome", "by outcome")]
    switch = "".join(
        f'<button class="btn ghost{" on" if n == 0 else ""}" data-dim="{k}">{escape(lab)}</button>'
        for n, (k, lab) in enumerate(dims))
    h.append(f'<div class="card"><header><h2>Spend attribution</h2>'
             f'<div data-dimgroup style="display:flex;gap:2px">{switch}</div>'
             f'<button class="btn ghost grow" data-copy="aelio analyze . --export spend.csv">'
             f'Export CSV</button></header><div class="body">')
    for n, (k, _lab) in enumerate(dims):
        data = _spend_dim(cases, rows, k)
        top = max((d[1] for d in data), default=1) or 1
        body = "".join(
            f'<tr><td class="s"><b>{escape(str(name))}</b></td>'
            f'<td style="width:34%"><span class="bar" style="display:block">'
            f'<i class="{"focal" if n2 == 0 else ""}" style="width:{spend / top * 100:.0f}%"></i>'
            f'</span></td>'
            f'<td class="r">{usd(spend, known, approx)}</td>'
            f'<td class="r">{spend / max(sum(d[1] for d in data), 1e-9):.1%}</td>'
            f'<td class="r">{n_cases:,}</td>'
            f'<td class="r">{usd(spend / n_cases if n_cases else None, known, approx)}</td>'
            f'<td class="r"><button class="btn ghost rowcta" data-goto="sessions" '
            f'data-filter="{escape(k)}:{escape(str(name))}">Inspect &rarr;</button></td></tr>'
            for n2, (name, spend, n_cases, known) in enumerate(data))
        h.append(f'<div data-dimpanel="{k}"{"" if n == 0 else " style=display:none"}>'
                 f'<div class="scroll"><table><thead><tr><th>Name</th><th></th>'
                 f'<th class="r">Spend</th><th class="r">Share</th><th class="r">Cases</th>'
                 f'<th class="r">Cost/case</th><th></th></tr></thead>'
                 f'<tbody>{body}</tbody></table></div></div>')
    h.append('</div></div>')

    # 2.2 token composition
    cache_known = is_known(o.cached)
    h.append('<div class="card"><header><h2>Token composition</h2></header><div class="body">')
    if cache_known:
        ratio = o.cached / max(o.tokens_in, 1)
        h.append(f'<p class="caption">Cache hit ratio <b>{ratio:.1%}</b> of input tokens.</p>')
    else:
        h.append(f'<p class="caption">Cache tokens are {unk(o.cached)} for this log. '
                 f'Four attribute spellings are supported; see setup.</p>')
    h.append(f'<div class="scroll"><table><thead><tr><th>Component</th>'
             f'<th class="r">Tokens</th><th class="r">Share</th></tr></thead><tbody>'
             f'<tr><td>input</td><td class="r">{tok(o.tokens_in)}</td>'
             f'<td class="r">{o.tokens_in / max(o.tokens_in + o.tokens_out, 1):.1%}</td></tr>'
             f'<tr><td>output</td><td class="r">{tok(o.tokens_out)}</td>'
             f'<td class="r">{o.tokens_out / max(o.tokens_in + o.tokens_out, 1):.1%}</td></tr>'
             f'<tr><td>cache read</td><td class="r">{tok(o.cached)}</td>'
             f'<td class="r">{pct(o.cached / max(o.tokens_in, 1)) if cache_known else unk(o.cached)}'
             f'</td></tr></tbody></table></div></div></div>')

    # 2.3 tool surface
    h.append('<div class="card"><header><h2>Tool surface cost</h2></header>'
             '<div class="body"><div class="scroll"><table><thead><tr><th>Tool</th>'
             '<th class="r">Calls</th><th class="r">Cases</th><th class="r">p95 latency</th>'
             '<th class="r">Schema tokens</th></tr></thead><tbody>')
    calls: dict[str, int] = {}
    seen: dict[str, set] = {}
    lat: dict[str, list[float]] = {}
    for c in cases:
        for e in c.events:
            if e.kind != "execute_tool":
                continue
            calls[e.activity] = calls.get(e.activity, 0) + 1
            seen.setdefault(e.activity, set()).add(c.case_id)
            d = e.duration_ms
            if d is not None:
                lat.setdefault(e.activity, []).append(d)
    for t, n in sorted(calls.items(), key=lambda kv: -kv[1]):
        ls = sorted(lat.get(t, []))
        p95 = dur(ls[min(len(ls) - 1, int(0.95 * (len(ls) - 1)))]) if ls else unk(
            Unknown("tool spans carry no end time", "ts_end"))
        h.append(f'<tr><td><b>{escape(t)}</b></td><td class="r">{n:,}</td>'
                 f'<td class="r">{len(seen[t]):,}</td><td class="r">{p95}</td>'
                 f'<td class="r">{unk(Unknown("tool schema size is not instrumented", "tool.schema_tokens"))}</td></tr>')
    h.append('</tbody></table></div></div></div>')

    for i in insight_list:
        if i.finding_id in ("loop-tax", "context-growth", "expensive-tail",
                            "unused-tools", "cache-destruction"):
            h.append(insight_card(i, ctx, previews))
    h.append('</section>')
    return "".join(h)


def screen_reliability(cases, o: Overview, insight_list, ctx: Ctx, previews) -> str:
    h = ['<section class="screen" id="s-reliability"><h1>Reliability</h1>'
         '<p class="lede">The failures that raise no exception.</p>']
    total = len(cases) or 1
    started = len(cases)
    first_tool = sum(1 for c in cases if c.path)
    reached = sum(1 for c in cases if is_resolved(c, terminal_activity(c)))
    steps = [("started", started, ""), ("first tool call", first_tool, "outcome:abandoned"),
             (f"reached {o.terminal or 'terminal'}", reached, "outcome:abandoned")]
    h.append('<div class="card"><header><h2>Outcome funnel</h2></header>'
             '<div class="body"><div class="funnel">')
    prev = started
    for name, n, filt in steps:
        drop = prev - n
        lost = sum(c.cost or 0 for c in cases
                   if not is_resolved(c, terminal_activity(c))) if drop and name.startswith("reached") else 0
        h.append(
            f'<button class="fstep" data-goto="sessions" data-filter="{escape(filt)}">'
            f'<span class="fname">{escape(name)}</span>'
            f'<span class="fbar"><i style="width:{n / total * 100:.1f}%"></i></span>'
            f'<span class="fnum">{n:,} · {n / total:.1%}'
            + (f' <span class="drop">−{drop:,}</span>' if drop else "")
            + (f' <span class="drop">{usd(lost, o.spend_known)}</span>' if lost else "")
            + '</span></button>')
        prev = n
    h.append('</div></div></div>')

    waits = wait_split_ms(cases)
    deads = [d for d in (dead_air_max_ms(c) for c in timed_cases(cases)) if is_known(d)]
    note = timing_note(cases)
    h.append('<div class="card"><header><h2>Latency</h2>'
             '<span class="sub">where the wall-clock goes'
             + (f' &middot; {escape(note)}' if note else '') + '</span></header>'
             '<div class="body">'
             '<div class="scroll"><table><thead><tr><th>Component</th>'
             '<th class="r">Total</th><th class="r">Share</th></tr></thead><tbody>')
    known_total = sum(v for v in waits.values() if is_known(v)) or 1
    for label, key in (("LLM wait", "llm_ms"), ("Tool wait", "tool_ms"),
                       ("Orchestration overhead", "overhead_ms")):
        v = waits[key]
        h.append(f'<tr><td>{label}</td><td class="r">{dur(v)}</td>'
                 f'<td class="r">{pct(v / known_total) if is_known(v) else unk(v)}</td></tr>')
    h.append(f'<tr><td>Longest dead air (p95)</td><td class="r">'
             f'{dur(sorted(deads)[int(0.95 * (len(deads) - 1))]) if deads else unk(Unknown("spans carry no end time", "ts_end"))}'
             f'</td><td class="r"></td></tr>')
    h.append('</tbody></table></div></div></div>')

    fired = False
    for i in insight_list:
        if i.finding_id in ("no-terminal-activity", "latency-tail",
                            "repeat-contact", "escalation-spike"):
            h.append(insight_card(i, ctx, previews))
            fired = True
    if not fired:
        h.append('<div class="card"><div class="empty"><b>No reliability insight fired.</b>'
                 'Every session in this window reached a terminal activity, or the log is '
                 'too small to judge.</div></div>')
    h.append('</section>')
    return "".join(h)


# ------------------------------------------------- variant table (§4)

#: §4.5 — (key, control label, the disclosure the header must then read).
VARIANT_SORTS = (
    ("spend", "spend", "ranked by attributed spend"),
    ("cpc", "cost per case", "ranked by cost per case"),
    ("cases", "cases", "ranked by case count"),
    ("fail", "outcome failures", "ranked by cases that did not resolve"),
    ("signals", "signals", "ranked by how many findings touch the variant"),
)

#: §4.3. A composition is honest at any n because its denominator is the whole
#: corpus. A rate borrows the variant's own case count and is noise at n=1.
#: The distinction lives on the metric, not at the call site.
METRIC_KIND = {
    "share": ("composition", "corpus"),
    "spend_share": ("composition", "corpus"),
    "outcome_mix": ("rate", "variant"),
    "failure_rate": ("rate", "variant"),
    "cost_per_case": ("rate", "variant"),
}

#: The tag a finding wears when it lands on a variant row.
SIGNAL_LABEL = {
    "variant-never-terminates": "no close",
    "expensive-variant": "cost/case",
    "new-variant": "new",
}

OUTCOME_HUE = {"resolved": "ok", "escalated": "warn",
               "abandoned": "bad", "blocked": "bad"}

TRIAGE_HUE = {"expected": "ok", "forbidden": "bad",
              "watching": "warn", "unreviewed": "plain"}


def metric_is_rate(name: str) -> bool:
    return METRIC_KIND.get(name, ("composition", "corpus"))[0] == "rate"


def _variant_signals(rows, band, divergence) -> dict:
    """Every finding and rule violation touching each variant, as tags.

    Derived from the rendered findings rather than recomputed, so a row can
    never carry a signal the band does not explain -- or miss one it does.
    """
    sig: dict[str, list] = {r.variant_id: [] for r in rows}
    by_case = {cid: r.variant_id for r in rows for cid in r.case_ids}

    for i in band or []:
        hue = {"HIGH": "bad", "MEDIUM": "warn"}.get(i.scored.severity, "plain")
        if i.finding_id == "variant-violates-policy":
            continue                    # the rule id below is the better tag
        label = SIGNAL_LABEL.get(i.finding_id, i.finding_id)
        for vid in ins._subjects(i):
            if vid in sig:
                sig[vid].append((hue, label, i.title))

    for rr in (divergence.declared if divergence else []):
        hit: dict[str, int] = {}
        for cid in rr.violations:
            v = by_case.get(cid)
            if v:
                hit[v] = hit.get(v, 0) + 1
        for vid, n in hit.items():
            sig[vid].append(("bad", rr.rule.id,
                             f"{rr.rule.id} broken in {n} of this variant's cases: "
                             f"{rr.rule.describe()}"))

    for r in rows:
        runs = [(a.removesuffix(LOOP_MARK), r.repeat_runs.get(a.removesuffix(LOOP_MARK), 2))
                for a in r.path if a.endswith(LOOP_MARK)]
        for act, n in runs:
            sig[r.variant_id].append(
                ("warn", f"loop \u00d7{n}", f"{act} repeats up to {n} times in a row"))
    return sig


def _signal_cell(tags) -> str:
    if not tags:
        return '<span class="dimr" title="no finding touches this variant">&mdash;</span>'
    return "".join(f'<span class="tag {hue}" title="{escape(why)}">'
                   f'<i></i>{escape(label)}</span>' for hue, label, why in tags)


def _outcome_cell(r) -> str:
    """A 4px stacked bar plus the counts. Never colour alone (§10)."""
    mix = r.outcome_mix or {}
    if not mix:
        return '<span class="dimr">&mdash;</span>'
    total = sum(mix.values()) or 1
    label = " \u00b7 ".join(f"{n} {k}" for k, n in mix.items())
    bar = "".join(f'<i class="{OUTCOME_HUE.get(k, "plain")}" '
                  f'style="width:{n / total * 100:.1f}%"></i>' for k, n in mix.items())
    return (f'<span class="obar" role="img" aria-label="outcome mix: {escape(label)}">'
            f'{bar}</span><span class="omix">{escape(label)}</span>')


def _p95_cell(r) -> str:
    """§4.2 — a p95 from three samples is the maximum wearing a percentile's name."""
    if r.p95_is_real:
        return f'<span class="num">{tok(r.p95_tokens)}</span>'
    return (f'<span class="num" title="{r.n} cases is too few for a percentile; '
            f'this is the largest case">'
            f'<span class="dimr">max</span>&nbsp;{tok(r.max_tokens)}</span>')


def _cost_cell(r, med, approx: bool) -> str:
    if r.cost_per_case is None:
        return unk(Unknown("some steps in this variant had no price",
                           "gen_ai.usage.*"))
    d = ""
    if med:
        rel = r.cost_per_case / med - 1
        if abs(rel) >= 0.05:
            d = (f'<span class="delta {"up" if rel > 0 else "down"}" '
                 f'title="against the {usd(med)} median across variants">'
                 f'{rel:+.0%}</span>')
    return f'<span class="num">{usd(r.cost_per_case, approx=approx)}</span>{d}'


def _row_ctas(r, triage, ctx: Ctx) -> str:
    """§4.1 / AC4 — no row in this table is action-free.

    `Inspect` stays on the row because it is the one a reader wants every time;
    the two verdicts sit in a row menu, which keeps ten rows readable without
    hiding anything behind a hover a keyboard user cannot reach.
    """
    st = triage.get(r.variant_id)
    state = st.state if st else "unreviewed"
    bless = ("watching" if state == "expected" else "expected")
    verdicts = [
        (f'Mark {"watching" if state == "expected" else "expected"}', bless),
        ("Forbid this path", "forbidden"),
        ("Reset to unreviewed", "unreviewed"),
    ]
    items = "".join(
        f'<li><button role="menuitem" '
        f'data-copy="{escape(_triage_cmd(r.variant_id, v, ctx))}">{escape(lbl)}'
        f'</button></li>' for lbl, v in verdicts
        if not (v == "unreviewed" and state == "unreviewed"))
    return (
        f'<div class="rowacts">'
        f'<button class="btn ghost" data-goto="sessions" '
        f'data-filter="variant:{r.variant_id}" data-from="{r.variant_id}" '
        f'data-count="{r.n}">Inspect</button>'
        f'<div class="menu rowmenu"><button class="btn ghost" aria-haspopup="menu" '
        f'aria-expanded="false" aria-label="Verdict on {r.variant_id}">'
        f'Verdict &#9662;</button><ul role="menu">{items}</ul></div></div>')


def screen_behaviour(cases, rows, o: Overview, ctx: Ctx, previews,
                     versions: list[str], divergence=None,
                     insight_list=None, band=None, triage=None,
                     vh=None) -> str:
    triage = triage or {}
    vh = vh or {}
    h = ['<section class="screen" id="s-behaviour"><h1>Behaviour</h1>'
         '<p class="lede">What the agent actually does, and what changed.</p>']

    # §2 — the findings band. Eight variants is not a fact, it is a question;
    # this is where the screen answers it.
    band = list(band or [])
    h.append('<div class="band">')
    if band:
        for i in band:
            h.append(insight_card(i, ctx, previews))
    else:
        h.append('<div class="card"><div class="empty"><b>No variant carries a '
                 'finding.</b> Every path reaches a terminal activity, breaks no '
                 'declared rule, and costs what the others cost. Triage below is '
                 'still worth doing — nothing here says the paths are '
                 '<i>intended</i>.</div></div>')
    h.append('</div>')

    if len(rows) > len(cases):
        # Not a state to render around: every case walks exactly one path, so
        # more variants than cases means the grouping key is wrong.
        h.append(f'<div class="card"><div class="empty"><b>Data integrity error: '
                 f'{len(rows)} variants across {len(cases)} cases.</b>'
                 f'Every case follows exactly one path, so this cannot happen. '
                 f'The variant table is withheld rather than shown wrong.'
                 f'<div class="actions"><button class="btn" data-goto="actions">'
                 f'Data quality</button></div></div></div></section>')
        return "".join(h)
    if len(rows) == 1 and cases:
        h.append('<div class="card"><div class="empty"><b>Every case followed the '
                 'same path.</b>That is unusual for an agent, and it is worth '
                 'confirming your traces carry distinct case ids &mdash; one id '
                 'reused across sessions collapses them into a single variant.'
                 '<div class="actions"><button class="btn ghost" '
                 'data-goto="actions">Check data quality</button></div></div></div>')

    signals = _variant_signals(rows, band, divergence)
    priced = [r.cost_per_case for r in rows if r.cost_per_case is not None]
    med_cpc = statistics.median(priced) if priced else None
    unpriced = [r.variant_id for r in rows if r.cost_per_case is None]
    reviewed = sum(1 for r in rows
                   if (triage.get(r.variant_id).state if triage.get(r.variant_id)
                       else "unreviewed") != "unreviewed")

    # `watching` pins to the top whatever the sort, because it is the list a
    # returning user came back for.
    def _pin(r):
        st = triage.get(r.variant_id)
        return 0 if (st and st.state == "watching") else 1
    ordered = sorted(rows, key=_pin)

    if rows and reviewed == len(rows):
        by_state: dict[str, int] = {}
        for r in rows:
            st_ = triage[r.variant_id]
            by_state[st_.state] = by_state.get(st_.state, 0) + 1
        detail = ", ".join(f"{n} {k}" for k, n in
                           sorted(by_state.items(), key=lambda kv: -kv[1]))
        prog = (f'{len(rows)} of {len(rows)} variants reviewed. {detail}. '
                f'<button class="lnk" data-goto="actions">view the log</button>')
    else:
        prog = f'{reviewed} of {len(rows)} variants reviewed'

    disclosures = {k: d for k, _l, d in VARIANT_SORTS}
    sorter = "".join(
        f'<option value="{k}"{" selected" if k == "spend" else ""}>{label}</option>'
        for k, label, _ in VARIANT_SORTS)
    h.append('<div class="card" id="vcard"><header><h2>Variant table</h2>'
             '<span class="sub vdisc">ranked by attributed spend</span>'
             f'<span class="sub prog">{prog}</span>'
             '<label class="vsort">sort'
             f'<select aria-label="Sort the variant table">{sorter}</select></label>'
             '<button class="btn ghost" data-table="t-variants">View as data'
             '</button>'
             f'<script type="application/json" class="vsort-data">'
             f'{pmap.script_json(disclosures)}</script></header>'
             '<div class="body"><div class="scroll"><table class="vtable">'
             '<thead><tr>'
             '<th>Variant</th><th>Signals</th><th>Path</th><th class="r">Cases</th>'
             '<th class="r">Share</th><th>Outcome</th><th class="r">Med tok</th>'
             '<th class="r">P95 / max</th><th class="r">Cost/case</th>'
             '<th class="r">Spend</th><th class="r">% spend</th>'
             '<th class="r">Actions</th></tr></thead><tbody>')
    for r in ordered:
        st = triage.get(r.variant_id)
        state = st.state if st else "unreviewed"
        tri = ("" if state == "unreviewed" else
               f'<div class="tri">{tag(TRIAGE_HUE[state], state)}</div>')
        fails = sum(n for k, n in (r.outcome_mix or {}).items() if k != "resolved")
        h.append(f'<tr class="vrow t-{state}" data-variant="{r.variant_id}" '
                 f'data-pin="{0 if state == "watching" else 1}" '
                 f'data-k-spend="{r.spend:.6f}" '
                 f'data-k-cpc="{r.cost_per_case if r.cost_per_case is not None else -1:.6f}" '
                 f'data-k-cases="{r.n}" data-k-fail="{fails}" '
                 f'data-k-signals="{len(signals.get(r.variant_id) or [])}">'
                 f'<td><b>{r.variant_id}</b>{tri}</td>'
                 f'<td class="sigs">{_signal_cell(signals.get(r.variant_id))}</td>'
                 f'<td class="pathcell">'
                 f'{path_chips(r.path, r.variant_id, r.repeat_runs)}</td>'
                 f'<td class="r num">{_cases(r)}</td>'
                 f'<td class="r num">{r.share:.1%}</td>'
                 f'<td class="oc">{_outcome_cell(r)}</td>'
                 f'<td class="r num">{tok(r.med_tokens)}</td>'
                 f'<td class="r">{_p95_cell(r)}</td>'
                 f'<td class="r">{_cost_cell(r, med_cpc, not o.spend_known)}</td>'
                 f'<td class="r num">{usd(r.spend, r.spend_known, not o.spend_known)}</td>'
                 f'<td class="r num">{r.spend_share:.1%}</td>'
                 f'<td class="r">{_row_ctas(r, triage, ctx)}</td></tr>')
    h.append('</tbody></table></div>')
    foot = ['<span>Share and % spend are compositions of the whole corpus and are '
            'exact at any n. Outcome counts are this variant\u2019s own, so they '
            f'render as counts below {sev.MIN_N_FOR_RATES} cases.</span>']
    if unpriced:
        foot.append(f'<span>{_join_ids(unpriced)} excluded from cost-per-case '
                    f'ranking: some steps had no price.</span>')
    h.append('<p class="tfoot">' + " ".join(foot) + '</p>')
    h.append(series_table(
        "t-variants",
        ("Variant", "Cases", "Share", "Med tok", "P95/max", "Cost/case", "Spend"),
        [(r.variant_id, f"{r.n}", f"{r.share:.1%}", f"{int(r.med_tokens)}",
          (f"{int(r.p95_tokens)}" if r.p95_is_real else f"max {int(r.max_tokens)}"),
          (f"{r.cost_per_case:.4f}" if r.cost_per_case is not None else "unknown"),
          (f"{r.spend:.4f}" if r.spend_known else "unknown")) for r in ordered]))
    h.append('</div></div>')

    # The map is drawn against the findings the band actually rendered, so a
    # node pinned into view is one the reader can see a reason for.
    drop_cta = None
    for i in band:
        if i.finding_id == "variant-never-terminates":
            for n, c in enumerate(i.ctas):
                if c.needs_preview:
                    drop_cta = (c.label, _id(i.finding_id, n))
                    break
    h.append(pmap.render_panel(cases, rows, divergence,
                               (insight_list or []) + band, drop_cta=drop_cta))

    h.append('<div class="card"><header><h2>Version diff</h2></header>')
    if len(versions) >= 2:
        h.append(f'<div class="empty">Comparing <b>{escape(versions[0])}</b> against '
                 f'<b>{escape(versions[1])}</b>. Select a version in the top bar.</div>')
    elif vh.get("attributes_present"):
        seen = " · ".join(filter(None, [
            f'svc {escape(vh["service"][0])}' if vh["service"] else "",
            f'prompt {escape(vh["prompt"][0])}' if vh["prompt"] else ""]))
        h.append(f'<div class="empty"><b>One version in this window: {seen}.</b>'
                 f'A deploy diff needs two. Widen the window, or come back after '
                 f'your next deploy.'
                 f'<div class="actions"><button class="btn" '
                 f'data-copy="aelio analyze ./spool --since 30d">Widen to 30d'
                 f'</button></div></div>')
    else:
        # Not the same situation at all: this log can never be diffed, and no
        # amount of waiting fixes the days already recorded without it.
        h.append('<div class="empty"><b>Aelio is not receiving '
                 '<span class="mono">service.version</span> or '
                 '<span class="mono">aelio.prompt_version</span> on your spans.'
                 '</b>Without them no deploy can be compared to another, and '
                 'this cannot be backfilled.'
                 '<div class="actions"><button class="btn" '
                 'data-copy="OTEL_RESOURCE_ATTRIBUTES=service.version=$GIT_SHA,'
                 'aelio.prompt_version=$PROMPT_VERSION">Set up version tracking'
                 '</button>'
                 '<button class="btn ghost" data-goto="actions">Why this matters'
                 '</button></div></div>')
    h.append('</div></section>')
    return "".join(h)


def _spark_line(vals: list[float], w: int = 60, h: int = 16) -> str:
    """A held-ratio trend, with the direction spoken for a screen reader."""
    if len(vals) < 2:
        return '<span class="dimr">—</span>'
    lo, hi = min(vals), max(vals)
    rng = (hi - lo) or 1.0
    step = w / (len(vals) - 1)
    pts = " ".join(f"{i * step:.1f},{h - 2 - (v - lo) / rng * (h - 4):.1f}"
                   for i, v in enumerate(vals))
    delta = vals[-1] - vals[0]
    word = "steady" if abs(delta) < 0.02 else ("rising" if delta > 0 else "falling")
    stroke = "var(--bad)" if delta < -0.05 else "var(--ink-45)"
    return (f'<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" '
            f'aria-label="adherence {word}, {delta * 100:+.1f} points">'
            f'<polyline points="{pts}" fill="none" stroke="{stroke}" '
            f'stroke-width="1.2"/></svg>')


def _mode_control(st, ctx: Ctx, previews: dict, key_for) -> str:
    """A live three-state control. Clicking opens preview; it never applies."""
    out = []
    for m in ("observe", "warn", "block"):
        on = " on" if st.mode == m else ""
        blockers = st.promotion_blockers if m == "block" else []
        viewer = ctx.role != "owner"
        if viewer:
            out.append(f'<button class="mseg{on}" disabled '
                       f'title="Ask an owner to change enforcement">{m}</button>')
        elif m == "block" and blockers and st.mode != "block":
            why = "; ".join(blockers)
            out.append(f'<button class="mseg{on}" disabled title="Block needs an '
                       f'observe run first. {escape(why)}.">{m}</button>')
        else:
            k = key_for(st, m)
            out.append(f'<button class="mseg{on}" data-preview="{k}" '
                       f'aria-label="Set {escape(st.rule_id)} to {m}">{m}</button>'
                       if k else
                       f'<button class="mseg{on}" disabled>{m}</button>')
    return (f'<span class="modes3" role="group" '
            f'aria-label="{escape(st.rule_id)} enforcement mode">'
            + "".join(out) + '</span>')


def screen_policy(cases, divergence, insight_list, ctx: Ctx, previews,
                  rule_states, economics, o: Overview) -> str:
    ec = economics
    h = ['<section class="screen" id="s-policy"><h1>Policy</h1>'
         '<p class="lede">What you declared, what the agent did, and what the gate '
         'stopped.</p>']

    if divergence is None and not ec.total:
        h.append('<div class="card"><div class="empty"><b>No constraint spec supplied.'
                 '</b>Pass <span class="mono">--spec constraints.yaml</span> to compare '
                 'the rules you declared against what the log shows.</div></div>')
        h.append('</section>')
        return "".join(h)

    # ---- 1. policy health band -----------------------------------------
    appl = sum(st.applicable for st in rule_states)
    held = sum(st.held for st in rule_states)
    observing = sum(1 for st in rule_states if st.mode == "observe")
    blocking = sum(1 for st in rule_states if st.mode == "block")
    ready = sum(1 for st in rule_states if st.promotion_eligible)
    lost = [c for c in cases
            if any(e.kind == "gate_decision" and e.verdict == "block" for e in c.events)
            and not is_resolved(c, terminal_activity(c))]
    d = o.deltas.get("adherence")
    if d is not None and is_known(d) and appl:
        arrow = "&uarr;" if d > 0 else "&darr;" if d < 0 else "&ndash;"
        adh_delta = (f'<span class="delta {delta_tone("adherence", d)}">{arrow} '
                     f'{abs(d) * 100:.1f}pp vs prior</span>')
    else:
        adh_delta = '<span class="delta flat">no prior window</span>'
    gate_tone = ("bad" if ec.block and (ec.recovery_rate or 0) < 0.5 else "")
    h.append(
        '<div class="healthband">'
        f'<div class="hb"><div class="k">Policy adherence</div>'
        f'<div class="v">{rate(held, appl) if appl else unk(Unknown("no rule applied"))}'
        f'</div><div class="s">{held} held of {appl} applicable</div>{adh_delta}</div>'
        f'<div class="hb {gate_tone}"><div class="k">Gate health</div>'
        f'<div class="v">{rate(ec.recovered, ec.block) if ec.block else "no blocks"}'
        f'{" recovered" if ec.block else ""}</div>'
        f'<div class="s">{len(lost)} sessions ended at a block</div>'
        + ('<span class="delta bad">needs attention</span>' if gate_tone else
           '<span class="delta flat">nothing blocked yet</span>') + '</div>'
        f'<div class="hb"><div class="k">Enforcement surface</div>'
        f'<div class="v">{len(rule_states)} rules</div>'
        f'<div class="s">{observing} observing &middot; {blocking} blocking</div>'
        f'<span class="delta {"good" if ready else "flat"}">{ready} ready to promote'
        f'</span><button class="lnk" data-scroll="pol-findings">review</button></div>'
        '</div>')

    # ---- 2. findings ----------------------------------------------------
    mine = [i for i in insight_list
            if i.finding_id in ("rule-ready-to-promote", "rule-blocking-healthy",
                                "rule-degrading")
            or i.finding_id.endswith("-violation")]
    h.append('<div class="card" id="pol-findings"><header><h2>Findings</h2>'
             '<span class="sub">what to change, and what to leave alone</span>'
             '</header><div class="body">')
    if not mine:
        h.append('<div class="empty"><b>Nothing to change right now.</b>'
                 'No rule is failing, and none has enough evidence to promote yet.</div>')
    for i in mine:
        h.append(insight_card(i, ctx, previews))
    h.append('</div></div>')

    # ---- 3. rule table --------------------------------------------------
    if rule_states:
        cold_rows = [st for st in rule_states if st.cold]
        if cold_rows:
            h.append('<div class="banner">Some rules have fewer than '
                     f'{sev.MIN_N_FOR_RATES} applicable cases. Those show counts, not '
                     'rates. Rates stabilise around 100 cases.</div>')
        h.append('<div class="card"><header><h2>Rule table</h2>'
                 '<span class="grow"></span>'
                 '<button class="btn ghost" data-copy="aelio rule add --interactive">'
                 '+ Add rule</button>'
                 '<button class="btn ghost" data-table="pol-yaml">constraints.yaml'
                 '</button>'
                 '<button class="btn ghost" data-goto="actions">History</button>'
                 '</header><div class="body"><div class="scroll"><table><thead><tr>'
                 '<th>Rule</th><th>Type</th><th>Statement</th>'
                 '<th class="r">Applicable</th><th class="r">Held</th><th>Trend</th>'
                 '<th class="r">Violations</th><th class="r">Impact</th>'
                 '<th>Mode</th><th>Changed</th></tr></thead><tbody>')

        def key_for(st, mode):
            for k, (ins_, cta) in previews.items():
                if cta.target == f"mode:{st.rule_id}:{mode}":
                    return k
                if (cta.rule is not None and getattr(cta.rule, "id", None) == st.rule_id
                        and mode == "observe"):
                    return k
            return ""

        for st in rule_states:
            v = ('<span class="dimr">0</span>' if not st.violations
                 else tag("bad", f"{st.violations:,}", True))
            bar_cls = "bar cold" if st.cold else "bar"
            ratio = st.held_ratio or 0
            changed = (f'{escape(st.last_changed_by or "—")} &middot; '
                       f'{(time.time() - st.last_changed_at) / 86400:.0f}d ago'
                       if st.last_changed_at else '<span class="dimr">never</span>')
            h.append(
                f'<tr><td><b>{escape(st.rule_id)}</b></td>'
                f'<td>{tag("plain", st.type)}</td>'
                f'<td>{escape(st.statement)}</td>'
                f'<td class="r">{st.applicable:,}</td>'
                f'<td class="r">{rate(st.held, st.applicable)}'
                f'<span class="{bar_cls}" title="{st.held} of {st.applicable}">'
                f'<i style="width:{ratio * 100:.0f}%"></i></span></td>'
                f'<td>{_spark_line(st.held_history)}</td>'
                f'<td class="r">{v}</td>'
                f'<td class="r">{usd(st.impact_usd) if st.impact_known else unk()}</td>'
                f'<td>{_mode_control(st, ctx, previews, key_for)}</td>'
                f'<td class="dimr">{changed}</td></tr>')
        h.append('</tbody></table></div>')
        yaml_src = dump_spec([st_.rule for st_ in divergence.declared]) if divergence else ""
        h.append(f'<div class="astable" id="pol-yaml">'
                 f'<div class="codeblk">{escape(yaml_src)}</div>'
                 f'<div class="anacts"><button class="btn" '
                 f'data-copy="{escape(yaml_src)}">Copy constraints.yaml</button></div>'
                 f'</div>')
        h.append('</div></div>')

    if not ec.total:
        h.append('<div class="card"><div class="empty"><b>The gate has not run on this '
                 'window.</b>Rules are evaluated against the log, but nothing was '
                 'applied at dispatch. Run your agent behind '
                 '<span class="mono">aelio-gate</span> to enforce them.</div></div>')
        h.append('</section>')
        return "".join(h)

    # ---- 4. what a block returns ---------------------------------------
    blocks = [(c, e) for c in cases for e in c.events
              if e.kind == "gate_decision" and e.verdict == "block"]
    if blocks:
        h.append('<div class="card"><header><h2>What a block returns to the model</h2>'
                 '<span class="sub">select a row in the gate log to inspect it</span>'
                 '</header><div class="body" id="blockpanel">')
        for n, (c, e) in enumerate(blocks):
            idx = c.events.index(e)
            after = [x for x in c.events[idx + 1:] if x.kind == "execute_tool"]
            recovered = any(x.activity == e.activity for x in after)
            nxt = after[0].activity if after else None
            outcome = ("resolved" if is_resolved(c, terminal_activity(c))
                       else "ended without a terminal activity")
            h.append(
                f'<div class="blockcase{" on" if n == 0 else ""}" id="bp-{n}">'
                + code_json({"error": "constraint_violation", "rule": e.rule,
                             "message": e.message, "recoverable": True,
                             "suggestion": "…"},
                            comment="the harness gets this back; the model reads it",
                            highlight="rule")
                + f'<div class="whatnext"><div class="micro">What the agent did next</div>'
                f'<div class="wn {"ok" if recovered else "bad"}">'
                f'{"&check;" if recovered else "&cross;"} '
                f'{"recovered" if recovered else "did not recover"}'
                + (f' &middot; called <b>{escape(nxt)}</b>' if nxt
                   else ' &middot; made no further call')
                + f' &middot; session {escape(outcome)}</div>'
                f'<button class="btn ghost" data-goto="sessions" '
                f'data-filter="has-block" data-from="Gate block {escape(e.rule or "")}">'
                f'open session {escape(c.case_id[:6])}</button></div></div>')
        h.append('</div></div>')

    # ---- 5. gate economics ----------------------------------------------
    net = ec.loss_prevented_net
    foot = (f'excludes {escape(", ".join(ec.excluded_types))}'
            if ec.excluded_types else "")
    p50, p95, p99 = ec.overhead(0.5), ec.overhead(0.95), ec.overhead(0.99)
    over_txt = (f'{micros(p50)} &middot; {micros(p95)} &middot; {micros(p99)}'
                if p99 is not None
                else unk(Unknown("this gate build did not record its own latency",
                                 "aelio.gate.latency_us")))
    over_state = ""
    if p99 is not None:
        over_state = ("s-ok" if p99 < 5000 else "s-warn" if p99 < 20000 else "s-bad")
    h.append('<div class="kpis" style="grid-template-columns:repeat(4,1fr)">')
    h.append(f'<div class="kpi"><div class="k">Loss prevented</div>'
             f'<div class="v">{usd(net) if net is not None else unk()}</div>'
             f'<div class="basis">{ec.block} blocks &middot; {ec.recovered} recovered '
             f'&middot; {ec.block - ec.recovered} sessions lost</div>'
             + (f'<div class="tnote">{foot}</div>' if foot else "")
             + '<div class="s">net of unrecovered sessions</div></div>')
    h.append(f'<div class="kpi"><div class="k">Blocks this period</div>'
             f'<div class="v">{ec.block:,}</div>'
             f'<div class="basis">of {ec.total:,} decisions</div>'
             f'<div class="s">structured, recoverable</div></div>')
    h.append(f'<div class="kpi"><div class="k">Recovery rate</div>'
             f'<div class="v">{rate(ec.recovered, ec.block) if ec.block else "n/a"}</div>'
             f'<div class="basis">{ec.recovered} of {ec.block} blocks recovered</div>'
             f'<div class="s">the agent carried on</div></div>')
    h.append(f'<div class="kpi {over_state}"><div class="k">Gate overhead</div>'
             f'<div class="v" style="font-size:19px">{over_txt}</div>'
             f'<div class="basis">p50 &middot; p95 &middot; p99 across {ec.total:,} '
             f'decisions</div><div class="s">added to agent wall-clock</div></div>')
    h.append('</div>')

    recon = (f'{ec.total:,} decisions = {ec.allow:,} allow &middot; {ec.warn:,} warn '
             f'&middot; {ec.block:,} block')
    if not ec.reconciles:
        recon += f' {tag("warn", "unbalanced", True)}'
    h.append(f'<div class="reconcile">{recon}</div>')

    # ---- 6. gate log ----------------------------------------------------
    signal = [(c, e) for c in cases for e in c.events
              if e.kind == "gate_decision" and e.verdict in ("block", "warn")]
    hidden = ec.total - len(signal)
    h.append('<div class="card"><header><h2>Gate log</h2>'
             f'<span class="sub">{ec.total:,} decisions &middot; {ec.block} blocked '
             f'&middot; {ec.warn} warned &middot; {ec.allow} allowed</span>'
             '<span class="grow"></span>'
             f'<button class="btn ghost" data-showall="gatelog">show all '
             f'({hidden} allowed hidden)</button></header>'
             '<div class="body"><div class="scroll"><table><thead><tr>'
             '<th>Session</th><th>Tool</th><th>Decision</th><th>Rule</th>'
             '<th class="r">Latency</th><th>Recovered</th><th>Reason</th>'
             '</tr></thead><tbody id="gatelog">')
    ordered = signal + [(c, e) for c in cases for e in c.events
                        if e.kind == "gate_decision" and e.verdict == "allow"]
    for n, (c, e) in enumerate(ordered[:160]):
        blocked = e.verdict == "block"
        idx = c.events.index(e)
        rec = None
        if blocked:
            rec = any(x.kind == "execute_tool" and x.activity == e.activity
                      for x in c.events[idx + 1:])
        recell = ('<span class="dimr">—</span>' if rec is None
                  else '<span class="ok">&check;</span>' if rec
                  else '<span class="bad">&cross;</span>')
        lat = micros(e.latency_us)
        bi = next((k for k, (cc, ee) in enumerate(blocks) if ee is e), None)
        h.append(
            f'<tr class="glrow{"" if e.verdict in ("block", "warn") else " allowrow"}"'
            + (f' data-block="{bi}"' if bi is not None else "")
            + f'><td>{escape(c.case_id[:6])}</td><td>{escape(e.activity)}</td>'
            f'<td>{tag("bad" if blocked else "warn" if e.verdict == "warn" else "plain", e.verdict or "", blocked)}</td>'
            f'<td>{escape(e.rule or "—")}</td>'
            f'<td class="r">{lat}</td><td>{recell}</td>'
            f'<td class="s">{escape(e.message or "")}</td></tr>')
    h.append('</tbody></table></div></div></div>')

    # ---- 7. mined suggestions -------------------------------------------
    sugg = pol.rank_suggestions(divergence, rule_states)
    if sugg:
        live = [s for s in sugg if not s.is_trivial]
        trivial = [s for s in sugg if s.is_trivial]
        h.append('<div class="card"><header><h2>Mined suggestions</h2>'
                 '<span class="sub">near-misses first. A rule that always holds '
                 'prevents nothing.</span><span class="grow"></span>'
                 '<button class="btn ghost" data-table="mined">show</button>'
                 '</header><div class="astable" id="mined"><div class="body">'
                 '<p class="caption">Rules below the confidence floor are not proposed, '
                 'and the miner will miss the rule you most need. Read these as '
                 'candidates, not findings.</p>')
        if live:
            h.append('<div class="scroll"><table><thead><tr><th>Candidate</th>'
                     '<th>Type</th><th class="r">Exceptions</th>'
                     '<th class="r">Held</th><th></th></tr></thead><tbody>')
            for s in live[:20]:
                stmts = "<br>".join(f'&rsaquo; {escape(x)}' for x in s.statements)
                h.append(f'<tr><td>{stmts}</td>'
                         f'<td>{" ".join(tag("plain", t) for t in s.types)}</td>'
                         f'<td class="r">{s.exceptions}</td>'
                         f'<td class="r">{rate(s.held, s.applicable)}</td>'
                         f'<td class="r"><button class="btn ghost rowcta" '
                         f'data-copy="aelio apply --rule &quot;{escape(s.statements[0])}&quot; '
                         f'--mode observe">Add rule</button>'
                         f'<button class="btn ghost rowcta" '
                         f'data-copy="aelio dismiss --insight mined --reason not-a-problem">'
                         f'Reject</button></td></tr>')
            h.append('</tbody></table></div>')
        if trivial:
            h.append(f'<div class="more">{len(trivial)} candidates held in every '
                     f'applicable case. They would never fire.'
                     f'<button class="lnk" data-table="mined-trivial">show</button>'
                     f'<div class="astable" id="mined-trivial">'
                     + "".join(f'<div class="suppline">{escape(s.statements[0])}'
                               f' &middot; {s.applicable} applicable</div>'
                               for s in trivial[:40])
                     + '</div></div>')
        h.append('</div></div></div>')

    h.append('</section>')
    return "".join(h)


#: Facet dimensions, in bar order. Each is (key, label). A dimension with
#: fewer than two observed values is not offered — a filter that cannot change
#: anything is noise.
FILTER_DIMS = [("outcome", "Outcome"), ("variant", "Variant"), ("rule", "Rule violated"),
               ("tool", "Tool used"), ("flag", "Signal"), ("tenant", "Tenant"),
               ("user", "User"), ("channel", "Channel"), ("version", "Version")]

#: Numeric filters, as (key, label, unit, step). These are real comparisons,
#: not bands: a product owner asking "everything over $0.50" means $0.50.
FILTER_RANGES = [("cost", "Cost", "$", "0.0001"),
                 ("tokens", "Tokens", "", "1000"),
                 ("ms", "Duration", "ms", "1")]


def _case_tags(c: Case, o: Overview, viol: dict, variant_of: dict) -> list[str]:
    """Every facet token this case carries, as `dimension:value`."""
    t: list[str] = []
    t.append("outcome:" + (c.outcome if c.outcome in
                           ("resolved", "abandoned", "escalated", "blocked", "error")
                           else ("resolved" if is_resolved(c, terminal_activity(c))
                                 else "abandoned")))
    if variant_of.get(c.case_id):
        t.append(f"variant:{variant_of[c.case_id]}")
    if c.case_id in viol:
        t.append(f"rule:{viol[c.case_id]}")
    acts = [a.removesuffix(LOOP_MARK) for a in c.raw_path]
    for a in dict.fromkeys(acts):
        t.append(f"tool:{a}")
        t.append(f"activity:{a}")          # the process map links in by activity
    for a, b in zip(acts, acts[1:]):
        t.append(f"edge:{a}~{b}")          # and by transition
    for key in ("tenant", "user", "channel", "version"):
        v = next((getattr(e, key) for e in c.events if getattr(e, key, None)), None)
        if v:
            t.append(f"{key}:{v}")
    if c.repeats:
        t += ["flag:loop", "has-loop"]     # both spellings: links use the bare one
    if any(e.kind == "gate_decision" and e.verdict == "block" for e in c.events):
        t += ["flag:blocked", "has-block"]
    if c.case_id in viol:
        t.append("flag:violation")
    return t


def _search_blob(c: Case, tokens: list[str]) -> str:
    """What the find box matches against: identity and the path, never content."""
    bits = [c.case_id]
    tid = next((e.trace_id for e in c.events if e.trace_id), None)
    if tid:
        bits.append(tid)
    for tok in tokens:
        dim, _, val = tok.partition(":")
        if dim in ("tenant", "user", "channel", "version", "variant", "tool", "rule"):
            bits.append(val)
    return " ".join(bits).lower()


def _filter_bar(tags_by_case: dict, numbers: dict) -> str:
    """Facets as multi-select popovers, plus real numeric ranges and search."""
    vocab: dict[str, dict] = {}
    for toks in tags_by_case.values():
        for tok in toks:
            dim, _, val = tok.partition(":")
            if not val:
                continue
            vocab.setdefault(dim, {})
            vocab[dim][val] = vocab[dim].get(val, 0) + 1

    facets = []
    for key, label in FILTER_DIMS:
        vals = vocab.get(key, {})
        if len(vals) < 2:
            continue
        rows = "".join(
            f'<label class="fopt"><input type="checkbox" data-dim="{key}" '
            f'value="{key}:{escape(v)}"><span>{escape(v)}</span>'
            f'<b>{n}</b></label>'
            for v, n in sorted(vals.items(), key=lambda kv: (-kv[1], kv[0])))
        facets.append(
            f'<div class="facet" data-facet="{key}">'
            f'<button type="button" class="fbtn" aria-expanded="false" '
            f'aria-haspopup="true">{escape(label)}'
            f'<span class="fn" hidden></span><i aria-hidden="true">&#9662;</i></button>'
            f'<div class="fpop" role="group" aria-label="{escape(label)} values" hidden>'
            f'<div class="fpop-head"><button type="button" class="lnk" '
            f'data-all="{key}">all</button>'
            f'<button type="button" class="lnk" data-none="{key}">none</button></div>'
            f'{rows}</div></div>')

    ranges = []
    for key, label, unit, step in FILTER_RANGES:
        vals = [v for v in numbers.get(key, []) if v is not None]
        if len(vals) < 4 or min(vals) == max(vals):
            continue
        lo, hi = min(vals), max(vals)
        fmt = (lambda x: f"{x:.4f}") if key == "cost" else (lambda x: f"{x:.0f}")
        ranges.append(
            f'<div class="frange" data-range="{key}">'
            f'<span class="flab">{escape(label)}</span>'
            f'<input type="number" data-bound="min" data-key="{key}" step="{step}" '
            f'placeholder="{escape(unit)}{fmt(lo)}" aria-label="Minimum {escape(label.lower())}">'
            f'<span class="fdash">to</span>'
            f'<input type="number" data-bound="max" data-key="{key}" step="{step}" '
            f'placeholder="{escape(unit)}{fmt(hi)}" aria-label="Maximum {escape(label.lower())}">'
            f'</div>')

    if not facets and not ranges:
        return ""
    return (
        '<div class="filterbar" role="group" aria-label="Filter sessions">'
        + "".join(facets) + "".join(ranges)
        + '<div class="fsearch"><input type="search" id="fsearch" '
          'placeholder="session, trace, tenant, user…" '
          'aria-label="Find by session, trace, tenant or user id"></div>'
          '<button class="btn ghost" id="fclear" hidden>Clear all</button></div>')


OUTCOME_HUE = {"resolved": "plain", "escalated": "warn", "abandoned": "bad",
               "error": "bad", "blocked": "bad", "unknown": "plain"}
SEV_HUE_A = {"HIGH": "bad", "MEDIUM": "warn", "LOW": "plain", "INFO": "plain"}


#: 13px glyphs for the session toolbar, stroked from currentColor.
_ACT_ICONS = {
    "copy": '<rect x="6" y="6" width="10" height="12" rx="1.6"/>'
            '<path d="M12 6V4.6A1.6 1.6 0 0 0 10.4 3H4.6A1.6 1.6 0 0 0 3 4.6v5.8'
            'A1.6 1.6 0 0 0 4.6 12H6"/>',
    "trace": '<circle cx="5" cy="5" r="2"/><circle cx="17" cy="12" r="2"/>'
             '<circle cx="5" cy="19" r="2"/><path d="M7 6.1l8 4.8M7 17.9l8-4.8"/>',
    "ticket": '<path d="M4 6.5h16v3a2.5 2.5 0 0 0 0 5v3H4v-3a2.5 2.5 0 0 0 0-5z"/>'
              '<path d="M12 8.5v7"/>',
}


def _ico_act(k: str) -> str:
    return (f'<svg class="actico" viewBox="0 0 24 24" fill="none" aria-hidden="true" '
            f'stroke="currentColor" stroke-width="1.7" stroke-linecap="round" '
            f'stroke-linejoin="round">{_ACT_ICONS[k]}</svg>')


def _outcome_of(c: Case) -> str:
    if c.outcome in ("resolved", "abandoned", "escalated", "blocked", "error"):
        return c.outcome
    return "resolved" if is_resolved(c, terminal_activity(c)) else "abandoned"


def _sparkbar(cum: int, total: int) -> str:
    """A 24px cumulative-token trace, so context growth reads as shape."""
    pct = 0 if not total else min(100, round(cum / total * 100))
    return (f'<span class="cumbar" aria-hidden="true">'
            f'<i style="width:{pct}%"></i></span>')


def _annotation_block(a, ctx: Ctx, previews: dict, key: str) -> str:
    corpus = (f'Appears in {a.corpus_sessions} of {a.corpus_total} sessions'
              if a.corpus_total else "")
    impact = (f'{tok(a.tokens)} tokens' if a.tokens else "")
    if a.known and a.usd:
        impact += f' &middot; {usd(a.usd)}'
    cta = ""
    if key:
        cta = (f'<button class="btn" data-preview="{key}" data-cls="{a.cta_class}" '
               f'aria-haspopup="dialog">{escape(a.cta_label)}</button>')
    elif a.fix_expression:
        cta = (f'<button class="btn" data-copy="{escape(a.fix_expression)}">'
               f'Copy fix</button>')
    fix = (f'<div class="anfix">{escape(a.fix_expression)}</div>'
           if a.fix_expression else "")
    return (
        f'<div class="anno sev-{SEV_HUE_A[a.severity]}" id="{escape(a.id)}">'
        f'<button class="anhead" aria-expanded="false">'
        f'{tag(SEV_HUE_A[a.severity], a.severity, a.severity == "HIGH")}'
        f'<b>{escape(a.title)}</b>'
        f'<span class="anim">{impact}</span>'
        f'<i aria-hidden="true">&#9662;</i></button>'
        f'<div class="anbody" hidden>'
        f'<p>{escape(a.claim)}</p>'
        f'<p class="andim">{escape(corpus)}</p>{fix}'
        f'<div class="anacts">{cta}</div></div></div>')


def screen_sessions(cases, rows, o: Overview, divergence, ctx: Ctx,
                    max_sessions: int, previews: dict) -> str:
    viol: dict[str, str] = {}
    if divergence:
        for rr in divergence.declared:
            for cid in rr.violations:
                viol[cid] = rr.rule.id
    variant_of = {}
    for r in rows:
        for c in cases:
            if c.path == r.path:
                variant_of[c.case_id] = r.variant_id

    def interest(c: Case):
        return (0 if c.case_id in viol else 1,
                0 if any(e.verdict == "block" for e in c.events) else 1,
                -c.repeats, -(c.cost or 0))

    picked = sorted(cases, key=interest)[:max_sessions]
    cohort = sd.build_cohort(picked)
    steps_by = {c.case_id: sd.fold_steps(c) for c in picked}
    corpus = sd.corpus_counts(picked, steps_by, viol)
    annos_by = {c.case_id: sd.annotate(c, steps_by[c.case_id], o, viol, corpus,
                                       len(picked)) for c in picked}

    tags_by_case = {c.case_id: _case_tags(c, o, viol, variant_of) for c in picked}
    numbers = {"cost": [c.cost for c in picked],
               "tokens": [c.tokens for c in picked],
               "ms": [duration_ms(c) if is_known(duration_ms(c)) else None
                      for c in picked]}

    h = ['<section class="screen" id="s-sessions"><h1>Sessions</h1>'
         '<p class="lede">Every number in Aelio ends here.</p>']
    h.append('<div class="fromchip" id="fromchip" hidden></div>')
    h.append(_filter_bar(tags_by_case, numbers))
    h.append('<div class="fchips" id="fchips" hidden></div>')

    # ---- sort control ---------------------------------------------------
    h.append('<div class="sortbar"><span class="micro">Sort</span>'
             '<select id="ssort" aria-label="Sort sessions">'
             '<option value="cost">cost, high first</option>'
             '<option value="tokens">tokens, high first</option>'
             '<option value="duration">duration, slow first</option>'
             '<option value="signals">signal count</option>'
             '<option value="recency">most recent</option></select></div>')

    h.append('<div class="sess"><div class="slist">')
    for n, c in enumerate(picked):
        oc = _outcome_of(c)
        vid = variant_of.get(c.case_id, "—")
        pct = cohort.token_pctile(c.tokens)
        mult = cohort.cost_multiple(c.cost)
        dms = duration_ms(c)
        signals = []
        if c.case_id in viol:
            signals.append(tag("bad", f"{viol[c.case_id]} violation", True))
        blocks = sum(1 for e in c.events
                     if e.kind == "gate_decision" and e.verdict == "block")
        if blocks:
            signals.append(tag("bad", f"blocked \u00d7{blocks}", True))
        if c.repeats:
            signals.append(tag("warn", f"loop \u00d7{c.repeats}", True))
        h.append(
            f'<button class="sbtn{" on" if n == 0 else ""}" data-s="{n}" '
            f'data-id="{escape(c.case_id)}" data-tags="{escape(" ".join(tags_by_case[c.case_id]))}" '
            f'data-search="{escape(_search_blob(c, tags_by_case[c.case_id]))}" '
            f'data-cost="{"" if c.cost is None else f"{c.cost:.6f}"}" '
            f'data-tokens="{c.tokens}" '
            f'data-ms="{f"{dms:.1f}" if is_known(dms) else ""}" '
            f'data-signals="{len(signals)}">'
            f'<span class="srow1">{tag(OUTCOME_HUE[oc], oc)}'
            f'<span class="sid">{escape(c.case_id[:6])}</span>'
            f'<span class="svar">{escape(vid)}</span></span>'
            f'<span class="srow2">{tok(c.tokens)} tok'
            + (f' <span class="dimr">(p{pct})</span>' if pct is not None else "")
            + f' &middot; {usd(c.cost)}'
            + (f' <span class="dimr">({mult:.1f}&times; median)</span>'
               if mult is not None else "")
            + '</span>'
            + (f'<span class="srow3">{"".join(signals)}</span>' if signals else "")
            + '</button>')
    h.append('<div class="empty" id="fempty" hidden><b>No sessions match.</b>'
             'Remove a filter above, or clear them all.</div>')
    h.append('</div><div>')

    # ---- detail panes ---------------------------------------------------
    for n, c in enumerate(picked):
        steps = steps_by[c.case_id]
        annos = annos_by[c.case_id]
        tq = timing_quality(c)
        oc = _outcome_of(c)
        vid = variant_of.get(c.case_id, "—")
        pct = cohort.token_pctile(c.tokens)
        mult = cohort.cost_multiple(c.cost)
        ver = next((e.version for e in c.events if e.version), None)
        pver = next((e.prompt_version for e in c.events if e.prompt_version), None)
        tenant = next((e.tenant for e in c.events if e.tenant), None)
        trace = next((e.trace_id for e in c.events if e.trace_id), None)

        # Actions sit in their own toolbar above the session box. Inside the
        # card header they read as metadata rather than as things you can do.
        h.append(f'<div class="spane{" on" if n == 0 else ""}" id="sp-{n}">')
        h.append(
            '<div class="paneactions" role="group" aria-label="Session actions">'
            f'<span class="pa-ctx">{escape(c.case_id[:6])}'
            f'&hellip;{escape(c.case_id[-4:])}</span><span class="grow"></span>'
            f'<button class="btn" data-copy="{escape(c.case_id)}">'
            f'{_ico_act("copy")}Copy session id</button>'
            + (f'<button class="btn" data-copy="{escape(trace)}">'
               f'{_ico_act("trace")}Copy trace id</button>' if trace else "")
            + f'<button class="btn primary" data-ticket="{n}">'
              f'{_ico_act("ticket")}Create ticket</button>'
            + '</div>')
        h.append('<div class="card">')
        h.append(
            f'<header class="shead"><div class="sh1">{tag(OUTCOME_HUE[oc], oc, True)}'
            f'<span class="shid" title="{escape(c.case_id)}">{escape(c.case_id[:6])}'
            f'&hellip;{escape(c.case_id[-4:])}</span>'
            f'</div>'
            f'<div class="sh2">{escape(vid)} &middot; {len(steps)} steps &middot; '
            f'{tok(c.tokens)} tokens'
            + (f' <span class="dimr">(p{pct})</span>' if pct is not None else "")
            + f' &middot; {usd(c.cost)}'
            + (f' <span class="dimr">({mult:.1f}&times; median)</span>'
               if mult is not None else "")
            + f' &middot; {dur(duration_ms(c)) if tq == TIMING_FULL else unk(Unknown("this trace source has no usable clock", "ts_end"))}'
            f'</div>'
            f'<div class="sh3">'
            + " &middot; ".join(filter(None, [
                f'svc {escape(ver)}' if ver else "",
                f'prompt {escape(pver)}' if pver else "",
                f'tenant {escape(tenant)}' if tenant else ""])) or
            '<span class="dimr">no version or tenant recorded</span>'
            + '</div></header>')

        if tq != TIMING_FULL:
            h.append('<div class="tqwarn">&#9888; Timestamps unavailable for this '
                     'trace source. Ordering is preserved; durations are not.'
                     '<button class="lnk" data-goto="actions">why</button></div>')

        if annos:
            chips = "".join(
                f'<button class="fsum" data-jump="{escape(a.id)}">'
                f'{tag(SEV_HUE_A[a.severity], a.severity)}'
                f'<span>{escape(a.title)}</span></button>' for a in annos)
            h.append(f'<div class="fsummary"><span class="micro">Findings</span>'
                     f'{chips}</div>')

        h.append(f'<div class="pathstrip">{path_chips(c.path)}</div>')

        # --- the log ------------------------------------------------------
        anno_at: dict[int, list] = {}
        for a in annos:
            anno_at.setdefault(a.step_from, []).append(a)
        spans = [(a.step_from, a.step_to, SEV_HUE_A[a.severity]) for a in annos]
        total_tok = c.tokens or 1

        h.append('<div class="logwrap"><div class="loghead">'
                 '<span class="lg"></span>'
                 + ('<span class="lt">time</span>' if tq != TIMING_ABSENT else "")
                 + '<span class="lk">kind</span><span class="lc">content</span>'
                 '<span class="ln">tokens</span><span class="lu">cost</span>'
                 '<span class="ld">&Delta;t</span></div>')

        for st in steps:
            for a in anno_at.get(st.idx, []):
                key = next((k for k, (i2, c2) in previews.items()
                            if i2.finding_id == a.finding_id), "")
                h.append(_annotation_block(a, ctx, previews, key))

            depth = "".join(
                f'<i class="br br-{hue}"></i>' for (fr, to, hue) in spans
                if fr <= st.idx <= to)
            g = st.gate or {}
            pip = ""
            if g:
                d = g.get("decision", "allow")
                pip = f'<i class="pip pip-{d}" title="{escape(d)}"></i>'
            blocked = g.get("decision") == "block"

            if st.kind == "llm":
                kind = tag("plain", "llm")
                model = escape(st.model_resolved or st.model_requested or "?")
                if (st.model_resolved and st.model_requested
                        and st.model_resolved != st.model_requested):
                    model = (f'{escape(st.model_requested)} &rarr; '
                             f'{escape(st.model_resolved)} '
                             f'{tag("warn", "downgraded", True)}')
                content = (f'{model} &middot; in '
                           f'{tok(st.tokens_in) if st.tokens_in is not None else unk()}'
                           f' / out '
                           f'{tok(st.tokens_out) if st.tokens_out is not None else unk()}')
            elif st.kind == "tool":
                kind = tag("plain", "tool")
                args = escape((st.tool_arguments or "")[:120])
                content = f'<b>{escape(st.tool_name or "?")}</b>({args})'
                if st.tool_args_diverged:
                    content += (f'<div class="argdiff">executed: '
                                f'{escape((st.tool_arguments_executed or "")[:120])} '
                                f'{tag("warn", "diverged", True)}</div>')
            elif st.kind in ("agent_start", "agent_end"):
                kind = tag("plain", st.kind.replace("_", " "))
                content = escape(st.outcome or st.kind)
            else:
                kind = tag("bad", "error", True)
                content = escape(st.outcome or "error")

            if blocked:
                rec = g.get("recovered")
                tail = ("agent recovered &check;" if rec else
                        "agent did not recover &cross;" if rec is False else "")
                content += (f'<div class="blockline">blocked by '
                            f'{escape(g.get("rule_id") or "?")} &middot; '
                            f'{escape(g.get("reason") or "")} {tail}</div>')

            h.append(
                f'<div class="lrow{" blocked" if blocked else ""}" tabindex="0" '
                f'aria-label="{escape(st.kind)}: {escape(st.tool_name or st.model_resolved or st.kind)}">'
                f'<span class="lg">{depth}{pip}</span>'
                + (f'<span class="lt">{rel_time(st.ts_rel_ns)}</span>'
                   if tq != TIMING_ABSENT else "")
                + f'<span class="lk">{kind}</span>'
                f'<span class="lc">{_sparkbar(st.tokens_cumulative, total_tok)}{content}</span>'
                f'<span class="ln">{tok(st.tokens) if st.tokens is not None else "&middot;"}</span>'
                f'<span class="lu">{usd(st.cost_usd) if st.cost_usd else "&middot;"}</span>'
                f'<span class="ld">{dur(st.duration_ms) if st.duration_ms is not None else unk()}</span>'
                f'</div>')

        h.append(
            '<div class="logfoot"><span class="lg"></span>'
            + ('<span class="lt"></span>' if tq != TIMING_ABSENT else "")
            + f'<span class="lk"></span><span class="lc">{len(steps)} steps</span>'
            f'<span class="ln">{tok(c.tokens)}</span>'
            f'<span class="lu">{usd(c.cost)}</span>'
            f'<span class="ld">'
            f'{dur(duration_ms(c)) if tq == TIMING_FULL else unk()}</span></div>')
        h.append('</div></div></div>')
    h.append('</div></div></section>')
    return "".join(h)


def screen_actions(cases, ctx: Ctx, insight_list) -> str:
    h = ['<section class="screen" id="s-actions"><h1>Actions</h1>'
         '<p class="lede">What we changed, and whether it worked.</p>']
    live = [e for e in ctx.entries if not e.is_dismissal]
    if not live:
        h.append(
            '<div class="card"><div class="empty"><b>Nothing applied yet.</b>'
            'Every Class A/B action you apply from a preview drawer lands here with its '
            'predicted impact, and gains an observed impact once enough traffic has run '
            'past it. Until then the CTAs on the other screens are promises, not results.'
            f'<div class="codeblk" style="margin-top:12px">aelio apply --insight loop-tax '
            f'--target C-LOOP --mode observe --ledger {escape(ctx.ledger_path)}</div>'
            '</div></div></section>')
        return "".join(h)

    predicted_total = sum(e.predicted_impact_usd or 0 for e in live if e.status == "active")
    obs_total, reverted = 0.0, 0
    rowhtml = []
    for e in sorted(live, key=lambda e: -e.applied_at):
        o = ldg.observed_impact(e, cases)
        if e.status == "reverted":
            reverted += 1
        if o.value:
            obs_total += o.value
        if o.measuring:
            observed = f'<span class="dim">{escape(o.note)}</span>'
        elif o.value is None:
            observed = unk(Unknown(o.note or "not computable"))
        else:
            observed = usd(o.value, approx=True)
        miss = (f' {tag("warn", "missed", True)}'
                if ldg.prediction_missed(e, o) else "")
        age = (time.time() - e.applied_at) / 86400
        rowhtml.append(
            f'<tr><td>{age:.0f} d ago</td><td>{escape(e.actor)}</td>'
            f'<td>{escape(e.action_type)}</td><td><b>{escape(e.target)}</b></td>'
            f'<td>{tag("plain", e.mode)}</td>'
            f'<td class="r">{usd(e.predicted_impact_usd)}</td>'
            f'<td class="r">{observed}{miss}</td>'
            f'<td>{tag("ok" if e.status == "active" else "plain", e.status)}</td>'
            f'<td class="r"><button class="btn ghost rowcta" '
            f'data-copy="aelio revert --id {escape(e.id)} --ledger {escape(ctx.ledger_path)}">'
            f'Revert</button></td></tr>')

    h.append('<div class="kpis" style="grid-template-columns:repeat(3,1fr)">'
             f'<div class="kpi"><div class="k">Predicted saving applied</div>'
             f'<div class="v">{usd(predicted_total)}</div>'
             f'<div class="s">{len([e for e in live if e.status == "active"])} active actions</div></div>'
             f'<div class="kpi"><div class="k">Observed saving to date</div>'
             f'<div class="v">{usd(obs_total, approx=True)}</div>'
             f'<div class="s">measured, not projected</div></div>'
             f'<div class="kpi"><div class="k">Reverted</div>'
             f'<div class="v">{reverted}</div><div class="s">actions rolled back</div></div>'
             '</div>')
    h.append('<div class="card"><header><h2>Ledger</h2></header><div class="body">'
             '<div class="scroll"><table><thead><tr><th>Applied</th><th>Actor</th>'
             '<th>Action</th><th>Target</th><th>Mode</th><th class="r">Predicted</th>'
             '<th class="r">Observed</th><th>Status</th><th></th></tr></thead><tbody>'
             + "".join(rowhtml) + '</tbody></table></div></div></div>')

    for e in live:
        o = ldg.observed_impact(e, cases)
        if ldg.prediction_missed(e, o):
            miss_usd = abs((o.value or 0) - (e.predicted_impact_usd or 0))
            h.append(insight_card(ins.Insight(
                finding_id="prediction-missed", title="Prediction missed",
                scored=sev.score("prediction-missed", impact_period=miss_usd,
                                 spend_period=None, period_days=None,
                                 k=1, n=max(o.n_after, 1)),
                claim=(f"{e.action_type} on {e.target} predicted "
                       f"{usd(e.predicted_impact_usd)}, observed {usd(o.value)} "
                       f"across {o.n_after} cases since."),
                evidence=[ins.Evidence("predicted", usd(e.predicted_impact_usd)),
                          ins.Evidence("observed", usd(o.value)),
                          ins.Evidence("cases after", f"{o.n_after}")],
                recommendation="review the estimate, or the rule",
                impact_usd=miss_usd,
                ctas=[ins.CTA("Open the rule", "C", "nav", target="policy"),
                      ins.CTA("Create ticket", "D", "ticket",
                              payload=f"{e.target}: predicted vs observed diverged")],
            ), ctx, {}))
    h.append('</section>')
    return "".join(h)


#: §7 — which screen each finding is open on. The two variant-scoped
#: re-tellings sit on Behaviour, where their card actually renders; a policy
#: violation is therefore open on both badges, because it is open on both
#: screens, and that is the honest count of what a reader finds there.
FINDING_SCREEN = {
    "loop-tax": "cost", "context-growth": "cost", "cache-destruction": "cost",
    "unused-tools": "cost", "expensive-tail": "cost", "model-mismatch": "cost",
    "no-terminal-activity": "reliability", "escalation-spike": "reliability",
    "repeat-contact": "reliability", "latency-tail": "reliability",
    "silent-model-downgrade": "reliability",
    "precedence-violation": "policy", "value-violation": "policy",
    "freshness-violation": "policy", "rule-blocking-healthy": "policy",
    "rule-ready-to-promote": "policy", "rule-degrading": "policy",
    "variant-never-terminates": "behaviour", "variant-violates-policy": "behaviour",
    "expensive-variant": "behaviour", "new-variant": "behaviour",
    "prediction-missed": "actions",
}


def _nav_badges(insight_list, band, ctx: Ctx):
    """Counts and hues for the rail. Nothing renders at zero (§7)."""
    counts = {k: 0 for k, _ in NAV}
    worst = {k: "" for k, _ in NAV}
    rank = {"HIGH": 3, "MEDIUM": 2, "LOW": 1, "INFO": 0}
    for i in list(insight_list or []) + list(band or []):
        if i.suppressed or ldg.applied_for(ctx.entries, i.finding_id):
            continue                    # applied or immaterial is not open
        k = FINDING_SCREEN.get(i.finding_id)
        if k not in counts:
            continue
        counts[k] += 1
        if rank.get(i.scored.severity, 0) > rank.get(worst[k] or "INFO", 0):
            worst[k] = i.scored.severity
    hue = {k: ("bad" if worst[k] == "HIGH" else "warn" if worst[k] == "MEDIUM"
               else "dim") for k in counts}
    return {k: (counts[k] or "") for k in counts}, hue


def render_dashboard(cases: list[Case], rows: list[VariantRow], findings=None,
                     quality: Quality | None = None,
                     divergence: DivergenceReport | None = None,
                     title: str = "Aelio console", subtitle: str = "",
                     max_sessions: int = 40,
                     ledger_path: str = "actions.jsonl",
                     spec_path: str = "constraints.yaml",
                     tool_inventory: list[str] | None = None,
                     role: str = "owner", actor: str = "you",
                     targets_path: str | None = None) -> str:
    """One analysis run as a seven-screen console built around the action model."""
    from .metrics import summarise

    rule_results = list(divergence.declared) if divergence else None
    o = summarise(cases, rule_results, quality)
    from .metrics import load_targets
    waste = wasted_spend(cases, o)
    targets = load_targets(targets_path)
    entries = ldg.load(ledger_path)
    suppressed = ldg.suppressed_insights(entries)

    # Policy state feeds the findings, so a CTA can branch on the mode a rule
    # is actually in rather than proposing the state it already holds.
    def _would_block(rule):
        try:
            return len(pv.build(rule, cases).blocks)
        except Exception:
            return 0

    rule_states = pol.build_rules(divergence, cases, entries, _would_block)
    economics = pol.build_economics(cases)
    insight_list = ins.collect(cases, rows, o, divergence, tool_inventory, suppressed,
                               rule_states, economics)

    versions = sorted({e.version for c in cases for e in c.events if e.version},
                      reverse=True)
    # The Behaviour band is derived from the same finding objects the other
    # screens render, so a violation cannot read one way here and another there.
    triage = ldg.triage_states(entries)
    vhealth = version_health(cases)
    behaviour_band = ins.behaviour(rows, cases, o, divergence, insight_list,
                                   versions, triage, suppressed=suppressed)
    env = next((e.env for c in cases for e in c.events if e.env), None)
    ctx = Ctx(cases=cases, entries=entries, window_days=o.window_days,
              spend_known=o.spend_known, role=role, ledger_path=ledger_path,
              spec_path=spec_path, actor=actor, targets=targets,
              cold=o.cold_start)

    previews: dict = {}
    body = [
        screen_overview(o, waste, insight_list, ctx, previews, rows,
                        quality, subtitle),
        screen_cost(cases, rows, o, insight_list, ctx, previews),
        screen_reliability(cases, o, insight_list, ctx, previews),
        screen_behaviour(cases, rows, o, ctx, previews, versions,
                         divergence, insight_list, behaviour_band, triage,
                         vhealth),
        screen_policy(cases, divergence, insight_list, ctx, previews,
                      rule_states, economics, o),
        screen_sessions(cases, rows, o, divergence, ctx, max_sessions,
                        previews),
        screen_actions(cases, ctx, insight_list),
    ]

    # §7 — one meaning for the badge across every row: open findings on that
    # screen. Object counts belong in the context bar; a badge that means
    # variants here and sessions there teaches the user nothing.
    counts, badge_hue = _nav_badges(insight_list, behaviour_band, ctx)
    nav = "".join(
        f'<button class="nav{" on" if n == 0 else ""}" data-screen="{k}" '
        f'aria-current="{"page" if n == 0 else "false"}" title="{escape(label)}">'
        f'<span class="tile">{_ico(k)}</span>'
        f'<span class="lbl">{label}</span>'
        + (f'<span class="n h-{badge_hue[k]}" title="{counts[k]} open '
           f'{"finding" if counts[k] == 1 else "findings"}">{counts[k]}</span>'
           if counts[k] else '')
        + '</button>'
        for n, (k, label) in enumerate(NAV))

    drawers = "".join(preview_drawer(key, i, c, ctx)
                      for key, (i, c) in previews.items())

    return "\n".join([
        f"<title>{escape(title)}</title>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        "<link rel='preconnect' href='https://fonts.gstatic.com' crossorigin>",
        "<link rel='stylesheet' href='https://fonts.googleapis.com/css2?"
        "family=Hanken+Grotesk:wght@400;500;700;800&display=swap'>",
        f"<style>{CSS}</style>",
        f"<script>{BOOT}</script>",
        '<div class="app">',
        '<nav class="rail" aria-label="Sections"><div class="brand">'
        '<canvas class="mark" data-size="30"></canvas>'
        '<span class="brandtext"><span class="word">Aelio.</span>'
        '<span class="product">Telemetry Console</span></span></div>',
        nav,
        '<div class="railfoot">'
        f'<div class="acct"><span class="avatar" aria-hidden="true">'
        f'{escape((actor or "?")[:1].upper())}</span>'
        f'<span class="acctname"><b>{escape(actor)}</b>'
        f'<span>{escape(role.title())}</span></span></div>'
        '<button class="collapse" id="railcollapse" aria-label="Collapse navigation">'
        '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" '
        'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<path d="M10 3.5 5.5 8l4.5 4.5"/></svg>'
        '<span class="lbl">Collapse</span></button></div></nav>',
        '<div class="main">',
        top_bar(title, subtitle, o, entries, env, versions),
        trust_line(quality, o, env, vhealth),
        "".join(body),
        '</div></div>',
        '<div class="scrim" id="scrim"></div>',
        drawers,
        f"<script>{JS}</script>",
        f"<script>{PM_JS}</script>",
    ])
