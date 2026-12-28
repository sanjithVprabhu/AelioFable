"""Static HTML report: variants, findings, divergence, data quality — one file."""
from __future__ import annotations

from html import escape

from .divergence import DivergenceReport
from .events import Case, Quality
from .findings import Finding
from .variants import VariantRow

CSS = """
:root{color-scheme:dark;
--ground:#0A0A0A;--surface:#111111;--surface2:rgba(255,255,255,.05);
--ink:#FFFFFF;--ink70:rgba(255,255,255,.66);--ink45:rgba(255,255,255,.42);
--hair:rgba(255,255,255,.14);--hair2:rgba(255,255,255,.24);
--accent:#F5F0E8;--mark:10,10,10;--mark-bg:#FFFFFF;--mark-ink:#0A0A0A;
--ok:#7FB069;--ok-b:rgba(127,176,105,.45);--warn:#E2B15E;--warn-b:rgba(226,177,94,.45);
--sans:'Hanken Grotesk',system-ui,-apple-system,'Segoe UI',sans-serif;
--mono:'SFMono-Regular',ui-monospace,Menlo,Consolas,monospace}
:root[data-theme="light"]{color-scheme:light;
--ground:#FFFFFF;--surface:#FFFFFF;--surface2:rgba(10,10,10,.045);
--ink:#0A0A0A;--ink70:rgba(10,10,10,.66);--ink45:rgba(10,10,10,.42);
--hair:rgba(10,10,10,.14);--hair2:rgba(10,10,10,.24);
--accent:#0A0A0A;--mark:255,255,255;--mark-bg:#0A0A0A;--mark-ink:#FFFFFF;
--ok:#4C7A38;--ok-b:rgba(76,122,56,.45);--warn:#8A6210;--warn-b:rgba(138,98,16,.45)}
*{box-sizing:border-box}
body{margin:0;background:var(--ground);color:var(--ink70);font-family:var(--sans);
font-size:14px;line-height:1.6;-webkit-font-smoothing:antialiased}
.wrap{max-width:1080px;margin:0 auto;padding:44px 22px 90px}
.head{display:flex;align-items:center;gap:14px;margin-bottom:26px}
canvas.mark{display:block;flex-shrink:0;border-radius:22%;
background:var(--mark-bg);color:var(--mark-ink)}
.word{font:700 20px/1 var(--sans);letter-spacing:-.01em;color:var(--ink)}
.tbtn{margin-left:auto;display:inline-flex;align-items:center;height:28px;padding:0 13px;
border-radius:100px;border:1px solid var(--hair);background:none;color:var(--ink45);
cursor:pointer;font:500 10.5px/1 var(--mono);letter-spacing:.12em;text-transform:uppercase}
.tbtn:hover{color:var(--ink);border-color:var(--hair2)}
h1{font:700 30px/1.04 var(--sans);letter-spacing:-.02em;color:var(--ink);margin:0 0 8px}
h2{font:700 12px/1.4 var(--sans);letter-spacing:.14em;text-transform:uppercase;color:var(--ink);
margin:42px 0 12px}
.sub{color:var(--ink45);margin:0 0 22px;max-width:62ch}
.mono{font-family:var(--mono)}
.tiles{display:flex;gap:12px;flex-wrap:wrap;margin:20px 0}
.tile{flex:1;min-width:158px;background:var(--surface);border:1px solid var(--hair);
border-radius:6px;padding:15px 17px}
.tile .k{font:700 10.5px/1.4 var(--mono);letter-spacing:.12em;color:var(--ink45);
text-transform:uppercase}
.tile .v{font:700 28px/1.04 var(--sans);letter-spacing:-.02em;color:var(--ink);
font-variant-numeric:tabular-nums;margin:9px 0 0}
table{border-collapse:collapse;width:100%;background:var(--surface);border:1px solid var(--hair);
border-radius:6px;overflow:hidden}
th{font:700 10.5px/1.4 var(--mono);letter-spacing:.1em;color:var(--ink45);text-transform:uppercase;
text-align:left;padding:10px 14px;border-bottom:1px solid var(--hair);white-space:nowrap}
td{padding:9px 14px;border-bottom:1px solid var(--hair);vertical-align:top;font-size:13px;
color:var(--ink70);font-variant-numeric:tabular-nums}
td b{color:var(--ink);font-weight:700}
tr:last-child td{border-bottom:none}
td.r,th.r{text-align:right}
tr:hover td{background:var(--surface2)}
.scroll{overflow-x:auto}
.pathchip{display:inline-block;font:400 11px/1.55 var(--mono);color:var(--ink70);
border:1px solid var(--hair);border-radius:4px;padding:1px 6px;margin:1.5px 2px 1.5px 0;
white-space:nowrap}
.tag{display:inline-flex;align-items:center;gap:6px;padding:3px 9px;border-radius:100px;
border:1px solid var(--hair);background:none;font:500 10.5px/1 var(--mono);letter-spacing:.06em;
color:var(--ink45);white-space:nowrap;vertical-align:middle}
.tag i{width:5px;height:5px;border-radius:50%;background:currentColor;flex-shrink:0}
.t-critical{color:var(--warn);border-color:var(--warn-b)}
.t-ok{color:var(--ok);border-color:var(--ok-b)}
.t-high{color:var(--ink);border-color:var(--hair2)}
.t-medium{color:var(--ink70);border-color:var(--hair)}
.t-low{color:var(--ink45);border-color:var(--hair)}
.finding{background:var(--surface);border:1px solid var(--hair);border-radius:6px;
padding:14px 17px;margin:10px 0}
.finding b{font:700 15px/1.4 var(--sans);letter-spacing:-.01em;color:var(--ink);margin-left:10px}
.finding .detail{margin-top:7px;max-width:62ch}
.finding .srcs{font:400 11px/1.5 var(--mono);color:var(--ink45);margin-top:7px}
.qbar{height:4px;border-radius:100px;background:var(--surface2);overflow:hidden;
max-width:280px;margin-top:10px}
.qbar div{height:100%;background:var(--accent)}
"""

BOOT = """
(function(){var r=document.documentElement,t=null;
try{t=localStorage.getItem('aelio-theme');}catch(e){}
r.setAttribute('data-theme',t==='light'?'light':'dark');})();
"""

JS = """
(function(){
 var still=window.matchMedia&&window.matchMedia('(prefers-reduced-motion:reduce)').matches;
 var marks=[].slice.call(document.querySelectorAll('canvas.mark')).map(function(cv){
  var size=parseInt(cv.dataset.size,10)||32,dpr=Math.min(window.devicePixelRatio||1,2);
  cv.style.width=size+'px';cv.style.height=size+'px';
  cv.width=size*dpr;cv.height=size*dpr;
  var ctx=cv.getContext('2d');ctx.setTransform(dpr,0,0,dpr,0,0);
  function rand(a,b){return a+Math.random()*(b-a);}
  var dots=[],n=Math.max(120,Math.round(size*4));
  for(var i=0;i<n;i++){
   var tight=Math.random()<0.65;
   var orbit=tight?Math.pow(Math.random(),3)*0.16:Math.pow(Math.random(),1.8)*0.34;
   dots.push({angle:Math.random()*Math.PI*2,localAngle:Math.random()*Math.PI*2,
    localSpeed:rand(0.0045,0.0135)*(Math.random()<0.5?-1:1),baseOrbit:orbit,orbit:orbit,
    r:tight?rand(0.3,0.7):rand(0.4,1.2),grey:Math.random()<0.45,alpha:rand(0.35,0.95),
    twinkle:rand(0.5,1.5),phase:Math.random()*Math.PI*2});}
  return {cv:cv,ctx:ctx,size:size,dots:dots,rgb:'255,255,255'};
 });
 function reink(){marks.forEach(function(m){
  m.rgb=(getComputedStyle(m.cv).getPropertyValue('--mark')||'255,255,255').trim();});}
 function draw(t){
  marks.forEach(function(m){
   var s=m.size,cx=s/2,cy=s/2,ring=s*0.36,ctx=m.ctx;
   ctx.clearRect(0,0,s,s);
   for(var i=0;i<m.dots.length;i++){
    var d=m.dots[i];
    if(!still)d.localAngle+=d.localSpeed;
    d.orbit+=(d.baseOrbit-d.orbit)*0.06;
    var ca=Math.cos(d.angle),sa=Math.sin(d.angle);
    var ax=cx+ca*ring,ay=cy+sa*ring,rad=Math.cos(d.localAngle)*ring*d.orbit;
    var z=Math.sin(d.localAngle),depth=0.55+0.45*(z*0.5+0.5);
    var a=d.alpha*depth*(0.75+0.25*Math.sin(t*0.001*d.twinkle+d.phase));
    ctx.beginPath();ctx.arc(ax+ca*rad,ay+sa*rad,d.r*depth,0,Math.PI*2);
    ctx.fillStyle='rgba('+m.rgb+','+(d.grey?a*0.45:a).toFixed(3)+')';
    ctx.fill();}});
  if(!still)requestAnimationFrame(draw);}
 if(marks.length){reink();if(still)draw(0);else requestAnimationFrame(draw);}
 var r=document.documentElement,btn=document.getElementById('themebtn');
 if(!btn)return;
 function label(){btn.textContent=r.getAttribute('data-theme')==='light'?'Dark':'Light';}
 label();
 btn.addEventListener('click',function(){
  r.setAttribute('data-theme',r.getAttribute('data-theme')==='light'?'dark':'light');
  try{localStorage.setItem('aelio-theme',r.getAttribute('data-theme'));}catch(e){}
  label();reink();if(still)draw(0);});
})();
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
           title: str = "Aelio report", top: int = 20,
           opportunities: dict | None = None) -> str:
    total_spend_known = all(r.spend_known for r in rows)
    total_spend = sum(r.spend for r in rows)
    total_tokens = sum(c.tokens for c in cases)
    h = [f"<title>{escape(title)}</title>"
         "<meta name='viewport' content='width=device-width,initial-scale=1'>"
         "<link rel='preconnect' href='https://fonts.gstatic.com' crossorigin>"
         "<link rel='stylesheet' href='https://fonts.googleapis.com/css2?"
         "family=Hanken+Grotesk:wght@400;500;700;800&display=swap'>"
         f"<style>{CSS}</style><script>{BOOT}</script><div class='wrap'>"]
    h.append("<div class='head'><canvas class='mark' data-size='32'></canvas>"
             "<span class='word'>Aelio.</span>"
             "<button class='tbtn' id='themebtn' type='button'>Light</button></div>")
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

    if opportunities is not None:
        paths = opportunities.get("paths", [])
        h.append("<h2>Compilation opportunities</h2>")
        h.append("<p class='sub'>Evidence shortlist per request. Review is not approval to run a "
                 "flow. Verification, shadow comparison and the live rule gate are required.</p>")
        h.append("<div class='scroll'><table><tr><th>Path</th><th class='r'>Runs</th>"
                 "<th class='r'>Resolved</th><th class='r'>Gross model spend ceiling</th>"
                 "<th>Status / evidence gaps</th></tr>")
        for p in paths[:top]:
            gaps = "; ".join(p["blockers"]) if p["blockers"] else "Evidence supports review"
            spend = p["gross_model_spend_upper_bound_usd"]
            h.append(f"<tr><td>{_path_html(p['path'])}</td>"
                     f"<td class='r'>{p['observed_runs']:,}</td>"
                     f"<td class='r'>{p['resolved_runs']:,}</td>"
                     f"<td class='r'>{_cost(spend)}</td>"
                     f"<td><b>{escape(p['status'])}</b>: {escape(gaps)}</td></tr>")
        if len(paths) > top:
            h.append(f"<tr><td colspan='5'>+ {len(paths) - top} more paths in JSON export</td></tr>")
        if not paths:
            h.append("<tr><td colspan='5'>No paths observed.</td></tr>")
        h.append("</table></div>")

        asks = opportunities.get("asks", [])
        h.append("<h2>Requests and their paths</h2>")
        h.append("<p class='sub'>Opaque ask IDs are local to this report. Exact repeats use "
                 "identical captured requests, not inferred intent. A0 is unknown. Prompt "
                 "bodies and hashes are not exported.</p>")
        h.append("<div class='scroll'><table><tr><th>Ask</th><th>Basis</th>"
                 "<th class='r'>Runs</th><th class='r'>Share</th><th>Observed path</th>"
                 "<th>Evidence</th></tr>")
        for ask in asks[:top]:
            label = ask.get("operator_label")
            name = escape(ask["ask_id"])
            if label:
                name += f"<br>{escape(label)}"
            for path in ask["paths"][:3]:
                gaps = "; ".join(path["blockers"]) if path["blockers"] else "review evidence"
                h.append(f"<tr><td><b>{name}</b></td><td>{escape(ask['basis'])}</td>"
                         f"<td class='r'>{ask['observed_runs']:,}</td>"
                         f"<td class='r'>{ask['share']:.1%}</td>"
                         f"<td>{_path_html(path['path'])}</td>"
                         f"<td>{escape(path['status'])}: {escape(gaps)}</td></tr>")
        if len(asks) > top:
            h.append(f"<tr><td colspan='6'>+ {len(asks) - top} more asks in JSON export</td></tr>")
        if not asks:
            h.append("<tr><td colspan='6'>No requests observed.</td></tr>")
        h.append("</table></div>")

    h.append("<h2>Findings</h2>")
    if not findings:
        h.append("<p class='sub'>No findings fired on this log.</p>")
    for f in findings:
        cost = f" &middot; impact {_cost(f.impact_cost)}" if f.impact_cost is not None else ""
        sessions = ", ".join(escape(s) for s in f.sample_cases[:3])
        pip = "<i></i>" if f.severity == "critical" else ""
        h.append(f"<div class='finding'>"
                 f"<span class='tag t-{f.severity}'>{pip}{f.severity.upper()}</span>"
                 f"<b>{escape(f.title)}</b>"
                 f"<div class='detail'>{escape(f.detail)}{cost}</div>"
                 f"<div class='srcs'>sessions: {sessions}</div></div>")

    if divergence is not None:
        h.append("<h2>Divergence: declared vs observed</h2>")
        h.append("<div class='scroll'><table><tr><th>Rule</th><th>Statement</th>"
                 "<th class='r'>Applicable</th><th class='r'>Held</th><th class='r'>Violations</th></tr>")
        for rr in divergence.declared:
            held = rr.held_ratio
            tag = ("<span class='tag t-ok'><i></i>0</span>" if not rr.violations else
                   f"<span class='tag t-critical'><i></i>{len(rr.violations):,}</span>")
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

    h.append(f"</div><script>{JS}</script>")
    return "\n".join(h)
