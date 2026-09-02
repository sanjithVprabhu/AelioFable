"""Static HTML report: variants, findings, divergence, data quality — one file."""
from __future__ import annotations

from html import escape

from .divergence import DivergenceReport
from .events import Case, Quality
from .findings import Finding
from .variants import VariantRow

CSS = """
body{margin:0;font-family:'IBM Plex Sans','Segoe UI',system-ui,sans-serif;background:#f7f5f0;
     color:#201c15;font-size:14px;line-height:1.55}
.wrap{max-width:1080px;margin:0 auto;padding:36px 20px 80px}
h1{font-size:24px;margin:0 0 4px} h2{font-size:17px;margin:36px 0 10px}
.sub{color:#736d62;margin:0 0 20px}
.mono{font-family:'IBM Plex Mono',ui-monospace,Menlo,monospace}
.tiles{display:flex;gap:12px;flex-wrap:wrap;margin:18px 0}
.tile{flex:1;min-width:150px;background:#fdfcf8;border:1px solid #e6e1d4;border-radius:10px;
      padding:12px 16px}
.tile .k{font-size:10.5px;font-weight:600;letter-spacing:.07em;color:#8a8375;text-transform:uppercase}
.tile .v{font-size:22px;font-weight:600;font-variant-numeric:tabular-nums}
table{border-collapse:collapse;width:100%;background:#fdfcf8;border:1px solid #e6e1d4;
      border-radius:10px}
th{font-size:10.5px;font-weight:600;letter-spacing:.06em;color:#8a8375;text-transform:uppercase;
   text-align:left;padding:9px 12px;border-bottom:1px solid #e6e1d4;white-space:nowrap}
td{padding:8px 12px;border-bottom:1px solid #eeeadf;vertical-align:top;
   font-variant-numeric:tabular-nums}
td.r,th.r{text-align:right}
.pathchip{display:inline-block;font-family:'IBM Plex Mono',monospace;font-size:11px;
          background:#f1eee5;border:1px solid #e6e1d4;border-radius:4px;padding:1px 5px;margin:1px 2px}
.tag{display:inline-block;padding:1px 7px;border-radius:4px;font-size:10.5px;font-weight:600}
.t-critical{background:#f7e2e0;color:#8f1d15}.t-high{background:#f3e4c8;color:#7a4a06}
.t-medium{background:#e9e5d8;color:#5f594d}.t-low{background:#fff;border:1px solid #ddd7c8;color:#8a8375}
.t-ok{background:#dcead9;color:#2c5e34}
.scroll{overflow-x:auto}
.finding{background:#fdfcf8;border:1px solid #e6e1d4;border-radius:10px;padding:12px 16px;margin:8px 0}
.finding b{font-size:14.5px}
.qbar{height:6px;border-radius:3px;background:#eeeadf;overflow:hidden;max-width:280px}
.qbar div{height:100%;background:#2e7d4f}
"""


def _tokens(v: float) -> str:
    if v >= 1e6:
        return f"{v / 1e6:.1f}M"
    if v >= 1e3:
        return f"{v / 1e3:.1f}k"
    return f"{v:.0f}"


def _cost(v: float | None, known: bool = True) -> str:
    if v is None or not known:
        return "unknown"
    return f"${v:,.2f}"


def _path_html(path) -> str:
    if not path:
        return '<span class="pathchip">(no tool calls)</span>'
    return " ".join(f'<span class="pathchip">{escape(a)}</span>' for a in path)


def render(cases: list[Case], rows: list[VariantRow], findings: list[Finding],
           quality: Quality | None = None, divergence: DivergenceReport | None = None,
           title: str = "Aelio report", top: int = 20) -> str:
    total_spend_known = all(r.spend_known for r in rows)
    total_spend = sum(r.spend for r in rows)
    total_tokens = sum(c.tokens for c in cases)
    h = [f"<title>{escape(title)}</title>"
         "<link rel='stylesheet' href='https://fonts.googleapis.com/css2?"
         "family=IBM+Plex+Sans:wght@400;500;600&family=IBM+Plex+Mono:wght@400;500;600"
         "&display=swap'>"
         f"<style>{CSS}</style><div class='wrap'>"]
    h.append(f"<h1>{escape(title)}</h1>")
    h.append(f"<p class='sub'>{len(cases):,} cases &middot; {len(rows)} behavioural variants "
             "&middot; tokens primary, dollars derived</p>")

    h.append("<div class='tiles'>")
    for k, v in (("Cases", f"{len(cases):,}"), ("Variants", f"{len(rows)}"),
                 ("Tokens", _tokens(total_tokens)),
                 ("Attributed spend", _cost(total_spend, total_spend_known))):
        h.append(f"<div class='tile'><div class='k'>{k}</div><div class='v'>{v}</div></div>")
    if quality and quality.usage_complete_ratio is not None:
        pct = quality.usage_complete_ratio
        h.append("<div class='tile'><div class='k'>Usage data complete</div>"
                 f"<div class='v'>{pct:.0%}</div><div class='qbar'><div style='width:{pct:.0%}'>"
                 "</div></div></div>")
    h.append("</div>")

    h.append(f"<h2>Variant table (top {min(top, len(rows))}, by attributed spend)</h2>")
    h.append("<div class='scroll'><table><tr><th>Variant</th><th>Path</th><th class='r'>Cases</th>"
             "<th class='r'>Share</th><th class='r'>Med tok</th><th class='r'>P95</th>"
             "<th class='r'>Med $/case</th><th class='r'>Spend</th><th class='r'>% of spend</th></tr>")
    for r in rows[:top]:
        h.append(f"<tr><td class='mono'><b>{r.variant_id}</b></td><td>{_path_html(r.path)}</td>"
                 f"<td class='r'>{r.n:,}</td><td class='r'>{r.share:.1%}</td>"
                 f"<td class='r'>{_tokens(r.med_tokens)}</td><td class='r'>{_tokens(r.p95_tokens)}</td>"
                 f"<td class='r'>{_cost(r.med_cost)}</td>"
                 f"<td class='r'>{_cost(r.spend, r.spend_known)}</td>"
                 f"<td class='r'>{r.spend_share:.1%}</td></tr>")
    rest = rows[top:]
    if rest:
        h.append(f"<tr><td colspan='9'>+ {len(rest)} more variants &middot; "
                 f"{sum(r.n for r in rest):,} cases</td></tr>")
    h.append("</table></div>")

    h.append("<h2>Findings</h2>")
    if not findings:
        h.append("<p class='sub'>No findings fired on this log.</p>")
    for f in findings:
        cost = f" &middot; impact {_cost(f.impact_cost)}" if f.impact_cost is not None else ""
        sessions = ", ".join(escape(s) for s in f.sample_cases[:3])
        h.append(f"<div class='finding'><span class='tag t-{f.severity}'>{f.severity.upper()}</span> "
                 f"<b>{escape(f.title)}</b><br>{escape(f.detail)}{cost}"
                 f"<br><span class='mono' style='font-size:11px;color:#8a8375'>sessions: {sessions}</span></div>")

    if divergence is not None:
        h.append("<h2>Divergence: declared vs observed</h2>")
        h.append("<div class='scroll'><table><tr><th>Rule</th><th>Statement</th>"
                 "<th class='r'>Applicable</th><th class='r'>Held</th><th class='r'>Violations</th></tr>")
        for rr in divergence.declared:
            held = rr.held_ratio
            tag = ("<span class='tag t-ok'>0</span>" if not rr.violations else
                   f"<span class='tag t-critical'>{len(rr.violations):,}</span>")
            h.append(f"<tr><td class='mono'><b>{escape(rr.rule.id)}</b></td>"
                     f"<td>{escape(rr.rule.describe())}</td><td class='r'>{rr.applicable:,}</td>"
                     f"<td class='r'>{'n/a' if held is None else f'{held:.2%}'}</td>"
                     f"<td class='r'>{tag}</td></tr>")
        h.append("</table></div>")
        if divergence.mined_not_declared:
            h.append("<h2>Mined from your log — not in your spec</h2>")
            h.append("<div class='scroll'><table><tr><th>Suggested rule</th>"
                     "<th class='r'>Support</th><th class='r'>Confidence</th></tr>")
            for m in divergence.mined_not_declared[:15]:
                h.append(f"<tr><td>{escape(m.rule.describe())}</td><td class='r'>{m.support:,}</td>"
                         f"<td class='r'>{m.confidence:.1%}</td></tr>")
            h.append("</table></div>")

    h.append("</div>")
    return "\n".join(h)
