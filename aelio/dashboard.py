"""The Aelio console: a self-contained multi-view HTML dashboard.

Six views over one analysis run — overview, process map, variants, sessions
(with gate decisions inline on the timeline), divergence, and the gate audit
log. No server, no build step, no external assets beyond a webfont: one file
an operator can open, email, or attach to an audit.
"""
from __future__ import annotations

import json
from html import escape

from .divergence import DivergenceReport
from .events import LOOP_MARK, Case, Quality
from .findings import Finding
from .graph import build_dfg, render_svg
from .variants import VariantRow

CSS = """
:root{--ground:#f7f5f0;--surface:#fdfcf8;--surface2:#f1eee5;--ink:#201c15;--muted:#736d62;
--faint:#8a8375;--border:#e6e1d4;--border2:#ddd7c8;--accent:#11696b;--accent-ink:#0b4c4e;
--rail:#26221b;--rail-ink:#f4efe4;--rail-muted:#b6afa0;--rail-active:#3a3428;
--crit:#b3261e;--crit-bg:#f7e2e0;--warn:#a16207;--warn-bg:#f3e4c8;--ok:#2c5e34;--ok-bg:#dcead9;
--edge:#b9b2a1;--node:#ffffff;--node-line:#d8d2c2}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){
--ground:#17150f;--surface:#201d16;--surface2:#2a261e;--ink:#ece6d8;--muted:#a49d8e;
--faint:#8a8375;--border:#37332a;--border2:#443f34;--accent:#5cb3ac;--accent-ink:#8cccc6;
--rail:#12100b;--rail-ink:#ece6d8;--rail-muted:#8a8375;--rail-active:#2a261e;
--crit:#e08a80;--crit-bg:#3a201d;--warn:#d9a04c;--warn-bg:#33280f;--ok:#8abf94;--ok-bg:#1f3323;
--edge:#5c564a;--node:#262219;--node-line:#443f34}}
:root[data-theme="dark"]{--ground:#17150f;--surface:#201d16;--surface2:#2a261e;--ink:#ece6d8;
--muted:#a49d8e;--faint:#8a8375;--border:#37332a;--border2:#443f34;--accent:#5cb3ac;
--accent-ink:#8cccc6;--rail:#12100b;--rail-ink:#ece6d8;--rail-muted:#8a8375;--rail-active:#2a261e;
--crit:#e08a80;--crit-bg:#3a201d;--warn:#d9a04c;--warn-bg:#33280f;--ok:#8abf94;--ok-bg:#1f3323;
--edge:#5c564a;--node:#262219;--node-line:#443f34}
*{box-sizing:border-box}
body{margin:0;background:var(--ground);color:var(--ink);font-family:'IBM Plex Sans','Segoe UI',
system-ui,sans-serif;font-size:14px;line-height:1.55;-webkit-font-smoothing:antialiased}
.mono{font-family:'IBM Plex Mono',ui-monospace,Menlo,monospace}
.num{font-variant-numeric:tabular-nums}
.app{display:flex;min-height:100vh}
.rail{width:212px;flex-shrink:0;background:var(--rail);color:var(--rail-ink);padding:20px 12px;
display:flex;flex-direction:column;gap:2px;position:sticky;top:0;height:100vh}
.logo{display:flex;align-items:center;gap:9px;padding:2px 12px 18px}
.logo b{font-size:17px;font-weight:600;letter-spacing:.03em}
.navbtn{display:flex;align-items:center;gap:10px;height:42px;padding:0 12px;border:0;width:100%;
border-radius:7px;background:transparent;color:var(--rail-muted);font:500 13.5px/1 'IBM Plex Sans',
sans-serif;cursor:pointer;text-align:left}
.navbtn:hover{background:var(--rail-active);color:var(--rail-ink)}
.navbtn.on{background:var(--rail-active);color:var(--rail-ink)}
.navbtn .c{margin-left:auto;font:600 11px/1 'IBM Plex Mono',monospace;color:var(--faint)}
.railfoot{margin-top:auto;padding:14px 12px 0;border-top:1px solid var(--rail-active);
font-size:11.5px;color:var(--rail-muted);line-height:1.5}
.qbar{height:5px;border-radius:3px;background:var(--rail-active);overflow:hidden;margin:8px 0}
.qbar div{height:100%;background:#4e8d6d}
.main{flex-grow:1;min-width:0;display:flex;flex-direction:column}
.top{display:flex;align-items:center;gap:10px;padding:0 26px;height:62px;flex-shrink:0;
border-bottom:1px solid var(--border);background:var(--surface)}
.top h1{font-size:18px;font-weight:600;margin:0}
.chip{display:inline-flex;align-items:center;height:24px;padding:0 10px;border-radius:999px;
border:1px solid var(--border2);background:var(--ground);font:400 11.5px/1 'IBM Plex Mono',
monospace;color:var(--muted);white-space:nowrap}
.view{display:none;padding:22px 26px 60px}
.view.on{display:block}
.tiles{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:18px}
.tile{flex:1;min-width:150px;background:var(--surface);border:1px solid var(--border);
border-radius:10px;padding:13px 16px}
.tile .k{font:600 10.5px/1.4 'IBM Plex Mono',monospace;letter-spacing:.07em;color:var(--faint);
text-transform:uppercase}
.tile .v{font-size:25px;font-weight:600;font-variant-numeric:tabular-nums;letter-spacing:-.01em}
.tile .s{font-size:11.5px;color:var(--faint)}
.card{background:var(--surface);border:1px solid var(--border);border-radius:10px;margin-bottom:16px}
.card>h2{font-size:14px;font-weight:600;margin:0;padding:13px 16px;border-bottom:1px solid var(--border);
display:flex;align-items:center;gap:9px}
.card>h2 .sub{font-weight:400;font-size:12px;color:var(--faint)}
.pad{padding:16px}
.scroll{overflow-x:auto}
table{border-collapse:collapse;width:100%}
th{font:600 10.5px/1.4 'IBM Plex Mono',monospace;letter-spacing:.06em;color:var(--faint);
text-transform:uppercase;text-align:left;padding:9px 12px;border-bottom:1px solid var(--border);
white-space:nowrap}
td{padding:8px 12px;border-bottom:1px solid var(--border);vertical-align:middle;
font-variant-numeric:tabular-nums}
tr:last-child td{border-bottom:none}
td.r,th.r{text-align:right}
tbody tr:hover{background:var(--surface2)}
.tag{display:inline-flex;align-items:center;height:20px;padding:0 7px;border-radius:4px;
font:600 10.5px/1 'IBM Plex Mono',monospace;letter-spacing:.04em;white-space:nowrap}
.t-critical,.t-block{background:var(--crit-bg);color:var(--crit)}
.t-high,.t-warn{background:var(--warn-bg);color:var(--warn)}
.t-medium{background:var(--surface2);color:var(--muted)}
.t-low,.t-allow{background:var(--ground);border:1px solid var(--border2);color:var(--faint)}
.t-ok{background:var(--ok-bg);color:var(--ok)}
.chipath{display:inline-block;font:400 10.5px/1.5 'IBM Plex Mono',monospace;background:var(--surface2);
border:1px solid var(--border);border-radius:4px;padding:1px 5px;margin:1px 1px}
.arrow{color:var(--faint);font-size:10px;margin:0 1px}
.bar{width:78px;height:7px;border-radius:4px;background:var(--surface2);overflow:hidden;
display:inline-block;vertical-align:middle}
.bar div{height:100%;background:var(--accent);border-radius:4px}
.finding{display:flex;gap:14px;align-items:flex-start;padding:13px 16px;border-bottom:1px solid var(--border)}
.finding:last-child{border-bottom:none}
.finding .rank{font:600 14px/1.5 'IBM Plex Mono',monospace;color:var(--faint);width:20px;flex-shrink:0}
.finding .body{flex-grow:1;min-width:0}
.finding .title{font-weight:600;font-size:14px;margin-left:8px}
.finding .detail{color:var(--muted);font-size:13px;margin-top:4px}
.finding .impact{text-align:right;flex-shrink:0;width:110px}
.finding .impact b{font:600 16px/1.3 'IBM Plex Mono',monospace}
.finding .impact span{display:block;font-size:10.5px;color:var(--faint)}
.sess{display:grid;grid-template-columns:290px 1fr;gap:16px;align-items:start}
.slist{background:var(--surface);border:1px solid var(--border);border-radius:10px;overflow:hidden;
max-height:74vh;overflow-y:auto}
.sbtn{display:block;width:100%;border:0;border-bottom:1px solid var(--border);background:transparent;
padding:10px 13px;text-align:left;cursor:pointer;color:var(--ink)}
.sbtn:hover{background:var(--surface2)}
.sbtn.on{background:var(--surface2);box-shadow:inset 3px 0 0 var(--accent)}
.sbtn .id{font:600 12px/1.4 'IBM Plex Mono',monospace}
.sbtn .meta{font-size:11px;color:var(--faint);display:flex;gap:6px;align-items:center;margin-top:2px}
.detail{display:none}
.detail.on{display:block}
.tl{display:flex;gap:12px;align-items:baseline;padding:8px 16px;border-bottom:1px solid var(--border)}
.tl:last-child{border-bottom:none}
.tl .t{font:400 11px/1.6 'IBM Plex Mono',monospace;color:var(--faint);width:52px;flex-shrink:0}
.tl .kind{width:78px;flex-shrink:0}
.tl .what{font:400 12.5px/1.6 'IBM Plex Mono',monospace;flex-grow:1;min-width:0;word-break:break-word}
.tl .tok{font:400 11.5px/1.6 'IBM Plex Mono',monospace;color:var(--muted);flex-shrink:0}
.tl.blocked{background:var(--crit-bg)}
.tl.blocked .what{color:var(--crit)}
.dfg{width:100%;height:auto}
.dfg .edge{stroke:var(--edge)}
.dfg .arrow{fill:var(--edge)}
.dfg .arrow-loop{fill:var(--warn)}
.dfg .loop-edge{stroke:var(--warn);stroke-width:1.4}
.dfg .loop-label{fill:var(--warn);font:600 10px/1 'IBM Plex Mono',monospace}
.dfg .node rect{fill:var(--node);stroke:var(--node-line)}
.dfg .node-name{fill:var(--ink);font:500 12px/1 'IBM Plex Mono',monospace}
.dfg .node-count{fill:var(--faint);font:400 10px/1 'IBM Plex Mono',monospace}
.dfg .edge-label{fill:var(--muted);font:400 10px/1 'IBM Plex Mono',monospace;
paint-order:stroke;stroke:var(--ground);stroke-width:3px}
.dfg .terminal{fill:var(--ink)}
.dfg .terminal.end{fill:none;stroke:var(--ink);stroke-width:2}
.muted{color:var(--muted)}
.pre{margin:0;padding:14px 16px;font:400 11.5px/1.7 'IBM Plex Mono',monospace;overflow-x:auto;
color:var(--ink)}
@media (max-width:900px){.rail{width:64px}.rail .logo b,.navbtn span.lbl,.railfoot,.navbtn .c{display:none}
.sess{grid-template-columns:1fr}}
"""

JS = """
document.querySelectorAll('.navbtn').forEach(b=>b.addEventListener('click',()=>{
 document.querySelectorAll('.navbtn').forEach(x=>x.classList.toggle('on',x===b));
 document.querySelectorAll('.view').forEach(v=>v.classList.toggle('on',v.id==='v-'+b.dataset.v));
 document.getElementById('title').textContent=b.dataset.title;
 window.scrollTo(0,0);}));
document.querySelectorAll('.sbtn').forEach(b=>b.addEventListener('click',()=>{
 document.querySelectorAll('.sbtn').forEach(x=>x.classList.toggle('on',x===b));
 document.querySelectorAll('.detail').forEach(d=>d.classList.toggle('on',d.id==='d-'+b.dataset.s));}));
"""

ICONS = {
    "overview": '<path d="M2.5 8.5h3.5l2-5 2.5 9 2-4h2.5"/>',
    "map": '<circle cx="3.5" cy="3.5" r="1.8"/><circle cx="12.5" cy="8" r="1.8"/>'
           '<circle cx="3.5" cy="12.5" r="1.8"/><path d="M5.2 4.4l5.5 2.7M5.2 11.6l5.5-2.7"/>',
    "variants": '<path d="M2.5 4h11M2.5 8h7M2.5 12h9.5"/>',
    "sessions": '<circle cx="8" cy="8" r="6"/><path d="M8 4.5V8l2.5 1.5"/>',
    "divergence": '<circle cx="4" cy="4" r="2"/><circle cx="12" cy="12" r="2"/>'
                  '<path d="M4 6v3a3 3 0 0 0 3 3h3M12 10V7a3 3 0 0 0-3-3H9"/>',
    "gate": '<path d="M8 1.8l5 1.9v4c0 3.4-2.1 5.4-5 6.5-2.9-1.1-5-3.1-5-6.5v-4z"/>',
}


def _ico(k: str) -> str:
    return (f'<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" '
            f'stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">{ICONS[k]}</svg>')


def _tok(v: float) -> str:
    if v >= 1e6:
        return f"{v / 1e6:.1f}M"
    if v >= 1e3:
        return f"{v / 1e3:.1f}k"
    return f"{v:,.0f}"


def _usd(v: float | None, known: bool = True) -> str:
    return "unknown" if v is None or not known else f"${v:,.2f}"


def _path(path) -> str:
    if not path:
        return '<span class="chipath">(no tool calls)</span>'
    out = []
    for i, a in enumerate(path):
        if i:
            out.append('<span class="arrow">&rarr;</span>')
        out.append(f'<span class="chipath">{escape(a)}</span>')
    return "".join(out)


def _cases(r) -> str:
    """Observed rows, and the population estimate when sampling makes them
    differ — showing only one of the two would be a lie either way."""
    if abs(r.weight - r.n) < 0.5:
        return f"{r.n:,}"
    return (f"{r.n:,}<span class='muted' style='font-size:11px'> of ~"
            f"{r.weight:,.0f}</span>")


def _tile(k, v, s=""):
    return (f'<div class="tile"><div class="k">{k}</div><div class="v">{v}</div>'
            f'<div class="s">{s}</div></div>')


def _sev_tag(sev: str) -> str:
    return f'<span class="tag t-{sev}">{sev.upper()}</span>'


def render_dashboard(cases: list[Case], rows: list[VariantRow], findings: list[Finding],
                     quality: Quality | None = None,
                     divergence: DivergenceReport | None = None,
                     title: str = "Aelio console", subtitle: str = "",
                     max_sessions: int = 40) -> str:
    total_spend = sum(r.spend for r in rows)
    spend_known = all(r.spend_known for r in rows)
    total_tokens = sum(c.tokens for c in cases)
    dfg = build_dfg(cases)
    gate_events = [e for c in cases for e in c.events if e.kind == "gate_decision"]
    blocks = [e for e in gate_events if e.verdict == "block"]
    violated = divergence.violated_rules if divergence else []
    n_viol = sum(len(r.violations) for r in violated)

    h: list[str] = [
        f"<title>{escape(title)}</title>",
        "<link rel='stylesheet' href='https://fonts.googleapis.com/css2?"
        "family=IBM+Plex+Sans:wght@400;500;600&family=IBM+Plex+Mono:wght@400;500;600"
        "&display=swap'>",
        f"<style>{CSS}</style><div class='app'>",
    ]

    # ---------------------------------------------------------------- rail
    nav = [("overview", "Overview", "Overview", ""),
           ("map", "Process map", "Process map", f"{len(dfg.nodes)}"),
           ("variants", "Variants", "Variants", f"{len(rows)}"),
           ("sessions", "Sessions", "Session detail", f"{len(cases):,}"),
           ("divergence", "Divergence", "Divergence report", f"{len(violated)}"),
           ("gate", "Gate log", "Gate audit log", f"{len(gate_events):,}")]
    h.append("<nav class='rail'><div class='logo'>"
             "<svg width='20' height='20' viewBox='0 0 20 20' fill='none'>"
             "<circle cx='10' cy='10' r='8.2' stroke='#e8b04b' stroke-width='1.6'/>"
             "<path d='M6 12.8 10 6l4 6.8' stroke='#f4efe4' stroke-width='1.6' "
             "stroke-linecap='round' stroke-linejoin='round'/></svg><b>Aelio</b></div>")
    for i, (key, label, ttl, count) in enumerate(nav):
        on = " on" if i == 0 else ""
        h.append(f"<button class='navbtn{on}' data-v='{key}' data-title='{escape(ttl)}'>"
                 f"{_ico(key)}<span class='lbl'>{label}</span>"
                 f"<span class='c'>{count}</span></button>")
    if quality and quality.usage_complete_ratio is not None:
        pct = quality.usage_complete_ratio
        extra = ""
        samp = getattr(quality, "sampling", None)
        if samp is not None and samp.is_sampled:
            extra += (f"<br><b style='color:#e8b04b'>sampled</b> &middot; "
                      f"{escape(samp.describe())}")
        if getattr(quality, "truncated_spans", 0):
            extra += (f"<br><b style='color:#e8b04b'>{quality.truncated_spans:,} "
                      f"truncated</b> spans dropped {quality.dropped_fields:,} fields")
        # Stated either way: no error signal at all and a genuinely clean run
        # look identical in a count, and only one of them is good news.
        errs = getattr(quality, "error_spans", 0)
        extra += (f"<br><b style='color:#e8b04b'>{errs:,} failed</b> spans"
                  if errs else "<br>no span reported a failure")
        h.append("<div class='railfoot'><div style='font:600 10.5px/1.4 IBM Plex Mono,monospace;"
                 "letter-spacing:.09em'>DATA QUALITY</div>"
                 f"<div class='qbar'><div style='width:{pct:.0%}'></div></div>"
                 f"{pct:.0%} of LLM spans carry complete usage<br>"
                 f"<span class='mono' style='font-size:11px'>{quality.spans_total:,} spans "
                 f"&middot; {quality.unmapped_spans:,} unmapped</span>{extra}</div>")
    h.append("</nav>")

    h.append("<div class='main'><div class='top'><h1 id='title'>Overview</h1>")
    if subtitle:
        h.append(f"<span class='chip'>{escape(subtitle)}</span>")
    h.append(f"<span class='chip'>{len(cases):,} cases</span>"
             f"<span class='chip'>{len(rows)} variants</span></div>")

    # ------------------------------------------------------------ overview
    h.append("<div class='view on' id='v-overview'><div class='tiles'>")
    h.append(_tile("Cases", f"{len(cases):,}", "one case = one session"))
    h.append(_tile("Variants", f"{len(rows)}", f"from {len(cases):,} raw paths"))
    h.append(_tile("Tokens", _tok(total_tokens), "median "
                   f"{_tok(sorted(c.tokens for c in cases)[len(cases) // 2] if cases else 0)} per case"))
    h.append(_tile("Attributed spend", _usd(total_spend, spend_known), "tokens primary"))
    h.append(_tile("Rule violations", f"{n_viol:,}",
                   f"across {len(violated)} rules" if violated else "none"))
    h.append(_tile("Gate blocks", f"{len(blocks):,}",
                   f"of {len(gate_events):,} decisions" if gate_events else "gate not run"))
    h.append("</div>")

    h.append("<div class='card'><h2>Top variants by attributed spend</h2><div class='scroll'>"
             "<table><tr><th>Variant</th><th>Path</th><th class='r'>Cases</th>"
             "<th class='r'>Share</th><th class='r'>Spend</th><th class='r'>% of spend</th></tr>")
    for r in rows[:6]:
        w = int(r.spend_share / max((rows[0].spend_share if rows else 1), 1e-9) * 100)
        h.append(f"<tr><td class='mono'><b>{r.variant_id}</b></td><td>{_path(r.path)}</td>"
                 f"<td class='r num'>{r.n:,}</td><td class='r num'>{r.share:.1%}</td>"
                 f"<td class='r num'>{_usd(r.spend, r.spend_known)}</td>"
                 f"<td class='r'><span class='bar'><div style='width:{w}%'></div></span> "
                 f"<span class='mono num' style='font-size:11.5px'>{r.spend_share:.1%}</span></td></tr>")
    h.append("</table></div></div>")

    h.append("<div class='card'><h2>Findings <span class='sub'>ranked by severity, then impact"
             "</span></h2>")
    if not findings:
        h.append("<div class='pad muted'>No findings fired on this log.</div>")
    for i, f in enumerate(findings, 1):
        imp = (f"<b>{_usd(f.impact_cost)}</b><span>attributed</span>" if f.impact_cost is not None
               else f"<b>{_tok(f.impact_tokens)}</b><span>tokens</span>" if f.impact_tokens
               else "")
        sess = ", ".join(escape(s) for s in f.sample_cases[:2])
        h.append(f"<div class='finding'><div class='rank'>{i}</div><div class='body'>"
                 f"{_sev_tag(f.severity)}<span class='title'>{escape(f.title)}</span>"
                 f"<div class='detail'>{escape(f.detail)}</div>"
                 f"<div class='mono' style='font-size:11px;color:var(--faint);margin-top:5px'>"
                 f"sessions: {sess}</div></div><div class='impact'>{imp}</div></div>")
    h.append("</div></div>")

    # ----------------------------------------------------------- process map
    h.append("<div class='view' id='v-map'><div class='card'>"
             "<h2>Directly-follows graph <span class='sub'>edge width &prop; case count &middot; "
             "amber arcs are self-loops (retries)</span></h2>"
             f"<div class='pad scroll'>{render_svg(dfg)}</div></div>")
    h.append("<div class='card'><h2>Transitions</h2><div class='scroll'><table>"
             "<tr><th>From</th><th>To</th><th class='r'>Cases</th><th class='r'>Share</th></tr>")
    tot = len(cases) or 1
    for (a, b), n in sorted(dfg.edges.items(), key=lambda kv: -kv[1])[:18]:
        h.append(f"<tr><td class='mono'>{escape(a)}</td><td class='mono'>{escape(b)}</td>"
                 f"<td class='r num'>{n:,}</td><td class='r num'>{n / tot:.1%}</td></tr>")
    h.append("</table></div></div></div>")

    # -------------------------------------------------------------- variants
    h.append("<div class='view' id='v-variants'><div class='card'>"
             "<h2>Variant table <span class='sub'>sorted by attributed spend</span></h2>"
             "<div class='scroll'><table><tr><th>Variant</th><th>Path</th><th class='r'>Cases</th>"
             "<th class='r'>Share</th><th class='r'>Med tok</th><th class='r'>P95</th>"
             "<th class='r'>Med $/case</th><th class='r'>Spend</th><th class='r'>% spend</th></tr>")
    for r in rows:
        loop = ' <span class="tag t-warn">LOOP</span>' if any(
            a.endswith(LOOP_MARK) for a in r.path) else ""
        h.append(f"<tr><td class='mono'><b>{r.variant_id}</b>{loop}</td><td>{_path(r.path)}</td>"
                 f"<td class='r num'>{_cases(r)}</td><td class='r num'>{r.share:.1%}</td>"
                 f"<td class='r num'>{_tok(r.med_tokens)}</td><td class='r num'>{_tok(r.p95_tokens)}</td>"
                 f"<td class='r num'>{_usd(r.med_cost)}</td>"
                 f"<td class='r num'>{_usd(r.spend, r.spend_known)}</td>"
                 f"<td class='r num'>{r.spend_share:.1%}</td></tr>")
    h.append("</table></div></div></div>")

    # -------------------------------------------------------------- sessions
    viol_cases = {cid for rr in violated for cid in rr.violations}
    def interest(c: Case):
        return (0 if c.case_id in viol_cases else 1,
                0 if any(e.verdict == "block" for e in c.events) else 1,
                -c.repeats, -c.tokens)
    picked = sorted(cases, key=interest)[:max_sessions]

    h.append("<div class='view' id='v-sessions'><div class='sess'><div class='slist'>")
    for i, c in enumerate(picked):
        tags = []
        if c.case_id in viol_cases:
            tags.append("<span class='tag t-critical'>VIOLATION</span>")
        if any(e.verdict == "block" for e in c.events):
            tags.append("<span class='tag t-block'>BLOCKED</span>")
        if c.repeats:
            tags.append("<span class='tag t-warn'>LOOP</span>")
        h.append(f"<button class='sbtn{' on' if i == 0 else ''}' data-s='{i}'>"
                 f"<div class='id'>{escape(c.case_id[:22])}</div><div class='meta'>"
                 f"{_tok(c.tokens)} tok &middot; {_usd(c.cost)} {''.join(tags)}</div></button>")
    h.append("</div><div>")
    for i, c in enumerate(picked):
        base = c.events[0].ts if c.events else 0
        h.append(f"<div class='detail{' on' if i == 0 else ''}' id='d-{i}'><div class='card'>"
                 f"<h2><span class='mono'>{escape(c.case_id)}</span>"
                 f"<span class='sub'>{len(c.events)} events &middot; {c.llm_steps} LLM steps "
                 f"&middot; {_tok(c.tokens)} tokens &middot; {_usd(c.cost)}"
                 + (f" &middot; outcome {escape(c.outcome)}" if c.outcome else "") + "</span></h2>")
        h.append(f"<div class='pad' style='border-bottom:1px solid var(--border)'>{_path(c.path)}</div>")
        for e in c.events:
            dt = (e.ts - base) / 1e9
            cls = " blocked" if e.verdict == "block" else ""
            if e.kind == "call_llm":
                kind = "<span class='tag t-low'>LLM</span>"
                what = (f"{escape(e.model or '?')} &middot; in {e.in_tokens if e.in_tokens is not None else 'unknown'}"
                        f" / out {e.out_tokens if e.out_tokens is not None else 'unknown'}")
                tok = f"{(e.in_tokens or 0) + (e.out_tokens or 0):,}"
            elif e.kind == "execute_tool":
                kind = "<span class='tag t-ok'>TOOL</span>"
                args = escape((e.args or "")[:110])
                what = f"<b>{escape(e.activity)}</b>({args})"
                tok = ""
            elif e.kind == "gate_decision":
                kind = f"<span class='tag t-{e.verdict or 'allow'}'>{(e.verdict or '').upper()}</span>"
                what = (f"gate {e.verdict} {escape(e.activity)}"
                        + (f" &middot; {escape(e.rule or '')}: {escape(e.message or '')}"
                           if e.verdict == "block" else ""))
                tok = ""
            else:
                kind = f"<span class='tag t-low'>{e.kind.replace('_', ' ').upper()}</span>"
                what = escape(e.outcome or e.kind)
                tok = ""
            h.append(f"<div class='tl{cls}'><div class='t'>+{dt:.1f}s</div>"
                     f"<div class='kind'>{kind}</div><div class='what'>{what}</div>"
                     f"<div class='tok'>{tok}</div></div>")
        h.append("</div></div>")
    h.append("</div></div></div>")

    # ------------------------------------------------------------ divergence
    h.append("<div class='view' id='v-divergence'>")
    if divergence is None:
        h.append("<div class='card'><div class='pad muted'>No constraint spec supplied. "
                 "Pass <span class='mono'>--spec constraints.yaml</span> to compare declared "
                 "rules against observed behaviour.</div></div>")
    else:
        h.append("<div class='card'><h2>Declared rules vs observed behaviour"
                 f"<span class='sub'>{len(violated)} of {len(divergence.declared)} violated"
                 "</span></h2><div class='scroll'><table><tr><th>Rule</th><th>Type</th>"
                 "<th>Statement</th><th class='r'>Applicable</th><th class='r'>Held</th>"
                 "<th class='r'>Violations</th></tr>")
        for rr in divergence.declared:
            held = rr.held_ratio
            tag = ("<span class='tag t-ok'>0</span>" if not rr.violations
                   else f"<span class='tag t-critical'>{len(rr.violations):,}</span>")
            h.append(f"<tr><td class='mono'><b>{escape(rr.rule.id)}</b></td>"
                     f"<td><span class='tag t-low'>{rr.rule.type.upper()}</span></td>"
                     f"<td class='mono' style='font-size:12px'>{escape(rr.rule.describe())}</td>"
                     f"<td class='r num'>{rr.applicable:,}</td>"
                     f"<td class='r num'>{'n/a' if held is None else f'{held:.2%}'}</td>"
                     f"<td class='r'>{tag}</td></tr>")
        h.append("</table></div></div>")
        if divergence.mined_not_declared:
            h.append("<div class='card'><h2>Mined from your log "
                     "<span class='sub'>held across the log but not in your spec &mdash; "
                     "review, then add</span></h2><div class='scroll'><table>"
                     "<tr><th>Suggested rule</th><th>Type</th><th class='r'>Support</th>"
                     "<th class='r'>Confidence</th></tr>")
            for m in divergence.mined_not_declared[:20]:
                h.append(f"<tr><td class='mono' style='font-size:12px'>"
                         f"{escape(m.rule.describe())}</td>"
                         f"<td><span class='tag t-low'>{m.rule.type.upper()}</span></td>"
                         f"<td class='r num'>{m.support:,}</td>"
                         f"<td class='r num'>{m.confidence:.1%}</td></tr>")
            h.append("</table></div></div>")
    h.append("</div>")

    # -------------------------------------------------------------- gate log
    h.append("<div class='view' id='v-gate'>")
    if not gate_events:
        h.append("<div class='card'><div class='pad muted'>No gate decisions in this log. "
                 "When <span class='mono'>aelio_gate</span> runs, every allow/warn/block is "
                 "written back as an <span class='mono'>aelio.gate.decision</span> span and "
                 "appears here.</div></div>")
    else:
        allows = len(gate_events) - len(blocks)
        h.append("<div class='tiles'>"
                 + _tile("Decisions", f"{len(gate_events):,}", "written back as spans")
                 + _tile("Allowed", f"{allows:,}", f"{allows / len(gate_events):.1%}")
                 + _tile("Blocked", f"{len(blocks):,}", "structured, recoverable")
                 + _tile("Rules fired", f"{len({e.rule for e in blocks if e.rule})}",
                         "distinct rules") + "</div>")
        h.append("<div class='card'><h2>Decisions <span class='sub'>every gate verdict, "
                 "as recorded in the trace stream</span></h2><div class='scroll'><table>"
                 "<tr><th>Session</th><th>Tool</th><th>Verdict</th><th>Rule</th>"
                 "<th>Reason</th></tr>")
        ordered = sorted(gate_events, key=lambda e: (e.verdict != "block", e.ts))
        for e in ordered[:120]:
            h.append(f"<tr><td class='mono' style='font-size:12px'>{escape(e.case_id[:20])}</td>"
                     f"<td class='mono' style='font-size:12px'>{escape(e.activity)}</td>"
                     f"<td><span class='tag t-{e.verdict or 'allow'}'>"
                     f"{(e.verdict or '').upper()}</span></td>"
                     f"<td class='mono' style='font-size:12px'>{escape(e.rule or '—')}</td>"
                     f"<td style='font-size:12.5px' class='muted'>{escape(e.message or '')}</td></tr>")
        h.append("</table></div></div>")
        h.append("<div class='card'><h2>What a block returns to the model</h2>"
                 "<pre class='pre'>" + escape(json.dumps({
                     "error": "constraint_violation",
                     "rule": (blocks[0].rule if blocks else "R-01"),
                     "message": (blocks[0].message if blocks else ""),
                     "recoverable": True,
                     "suggestion": "…"}, indent=2)) + "</pre></div>")
    h.append("</div>")

    h.append(f"</div></div><script>{JS}</script>")
    return "\n".join(h)
