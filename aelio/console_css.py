"""Design tokens for the console, transcribed from the Aelio Brand Guidelines.

Palette, type and the tag pattern are the guidelines' own; `--bad` / `--bad-deep`
are the spec's marked [EXTENSION] for the third status state (a rule violated,
a call blocked) and are confined to the tag/pip pattern so reverting them is a
one-token change.
"""

CSS = """
:root{
--black:#0A0A0A;--near-black:#111111;--code:#0D0D0D;--white:#FFFFFF;
--ink:#FFFFFF;--ink-70:rgba(255,255,255,0.66);--ink-45:rgba(255,255,255,0.42);
--hair:rgba(255,255,255,0.14);--wash:rgba(255,255,255,0.07);
--cream:#F5F0E8;
--ok:#7FB069;--warn:#E2B15E;--bad:#FF8A80;--bad-deep:#5C2B2E;
--ok-b:rgba(127,176,105,.45);--warn-b:rgba(226,177,94,.45);--bad-b:rgba(255,138,128,.45);
--accent-ink:#0A0A0A;--shadow:rgba(0,0,0,.5);
--mark-bg:#FFFFFF;--mark-ink:#0A0A0A;
--syn-keyword:#C586C0;--syn-function:#6FB3D2;--syn-string:#CE9178;
--syn-number:#B5CEA8;--syn-comment:#6A7267;--syn-punctuation:#FFFFFF;
--sans:'Hanken Grotesk',system-ui,-apple-system,'Segoe UI',sans-serif;
--mono:'SFMono-Regular',ui-monospace,Menlo,Consolas,monospace;
--ground:var(--black);--surface:var(--near-black);
color-scheme:dark}
:root[data-theme="light"]{
/* Surfaces are pure white per the brand; the *page* behind them is a warm
   off-white from the cream family, so a card reads as raised. With both at
   #FFFFFF the only thing separating a card from the page was a hairline, and
   at 14% on white that is invisible. */
--ground:#F4F2EF;--surface:#FFFFFF;
/* The opacity ladder is the brand's, retuned for the inverted ground: black
   at 42% on white is perceptibly weaker than white at 42% on near-black
   (3.0:1 against 4.2:1), so each step moves up to hold the same relationship. */
--ink:#0A0A0A;--ink-70:rgba(10,10,10,0.72);--ink-45:rgba(10,10,10,0.52);
--hair:rgba(10,10,10,0.20);--wash:rgba(10,10,10,0.055);
--cream:#0A0A0A;--accent-ink:#FFFFFF;--shadow:rgba(10,10,10,.16);
--mark-bg:#0A0A0A;--mark-ink:#FFFFFF;
--ok:#3F6B2E;--warn:#7A5610;--bad:#A3231C;--bad-deep:#E8C9C6;
--ok-b:rgba(63,107,46,.5);--warn-b:rgba(122,86,16,.5);--bad-b:rgba(163,35,28,.5);
color-scheme:light}
*{box-sizing:border-box}
[hidden]{display:none!important}
[hidden]{display:none!important}
html,body{margin:0;padding:0}
body{background:var(--ground);color:var(--ink-70);font-family:var(--sans);
font-size:14px;line-height:1.6;-webkit-font-smoothing:antialiased;
font-variant-numeric:tabular-nums}
.mono{font-family:var(--mono);font-variant-numeric:tabular-nums}
.dim{color:var(--ink-45)}
h1,h2,h3{margin:0;font-weight:700;letter-spacing:-0.02em;line-height:1.04;color:var(--ink)}
button{font-family:inherit;cursor:pointer}
a{color:inherit}
.micro{font:500 11px/1.4 var(--mono);letter-spacing:.06em;text-transform:uppercase;
color:var(--ink-45)}

/* ---------------------------------------------------------------- shell */
.app{display:grid;grid-template-columns:200px 1fr;min-height:100vh}
.rail{border-right:1px solid var(--hair);position:sticky;top:0;height:100vh;
display:flex;flex-direction:column;padding:14px 10px 10px;gap:1px;
background:var(--ground)}
.brand{display:flex;align-items:center;gap:11px;padding:2px 5px 26px}
canvas.mark{display:block;flex-shrink:0;border-radius:22%;
background:var(--mark-bg);color:var(--mark-ink)}
.brandtext{display:flex;flex-direction:column;gap:3px;min-width:0}
.word{font:700 17px/1 var(--sans);letter-spacing:-0.01em;color:var(--ink)}
.product{font:500 10px/1 var(--mono);letter-spacing:.11em;text-transform:uppercase;
color:var(--ink-45);white-space:nowrap}

/* Each item is an icon tile plus a label; the active row is an outlined
   container with the tile inverted, so selection reads without a hue. */
.nav{display:flex;align-items:center;gap:11px;height:40px;padding:0 7px;width:100%;
border:1px solid transparent;border-radius:9px;background:none;color:var(--ink-70);
text-align:left;font:500 13.5px/1 var(--sans)}
.nav .tile{width:28px;height:28px;flex-shrink:0;display:flex;align-items:center;
justify-content:center;border:1px solid var(--hair);border-radius:7px;
background:var(--wash);color:var(--ink-45)}
.nav:hover{background:var(--wash);color:var(--ink)}
.nav:hover .tile{color:var(--ink-70)}
.nav.on{background:var(--wash);border-color:var(--hair);color:var(--ink)}
.nav.on .tile{background:var(--ink);border-color:var(--ink);color:var(--ground)}
.nav .lbl{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.nav .n{margin-left:auto;font:500 10.5px/1 var(--mono);color:var(--ink-45)}

.railfoot{margin-top:auto;padding-top:9px;border-top:1px solid var(--hair);
display:flex;flex-direction:column;gap:1px}
.acct{display:flex;align-items:center;gap:11px;padding:4px 7px 5px}
.avatar{width:28px;height:28px;flex-shrink:0;border-radius:50%;display:flex;
align-items:center;justify-content:center;background:var(--ink);color:var(--ground);
font:700 12.5px/1 var(--sans)}
.acctname{display:flex;flex-direction:column;gap:2px;min-width:0}
.acctname b{font:600 13px/1.2 var(--sans);color:var(--ink);overflow:hidden;
text-overflow:ellipsis;white-space:nowrap}
.acctname span{font:400 11.5px/1 var(--sans);color:var(--ink-45)}
.collapse{display:flex;align-items:center;gap:11px;height:32px;padding:0 7px;
width:100%;border:0;border-radius:8px;background:none;color:var(--ink-45);
font:500 12.5px/1 var(--sans);text-align:left}
.collapse:hover{background:var(--wash);color:var(--ink-70)}
.collapse svg{width:14px;height:14px;flex-shrink:0;margin-left:7px;
transition:transform 120ms ease-out}

/* --- collapsed: tiles only --------------------------------------------- */
.app.railmin{grid-template-columns:64px 1fr}
.railmin .rail{padding:14px 8px 10px;align-items:center}
.railmin .brandtext,.railmin .nav .lbl,.railmin .nav .n,
.railmin .acctname,.railmin .collapse .lbl{display:none}
.railmin .brand{justify-content:center;padding:2px 0 26px}
.railmin .nav{justify-content:center;padding:0;gap:0;width:44px}
.railmin .acct{justify-content:center;padding:6px 0}
.railmin .collapse{justify-content:center;padding:0;width:44px}
.railmin .collapse svg{margin-left:0;transform:rotate(180deg)}
.main{min-width:0;display:flex;flex-direction:column}
.topbar{height:56px;flex-shrink:0;display:flex;align-items:center;gap:10px;
padding:0 20px;border-bottom:1px solid var(--hair);background:var(--ground);
position:sticky;top:0;z-index:40}
.trust{height:28px;flex-shrink:0;display:flex;align-items:center;gap:8px;padding:0 20px;
border-bottom:1px solid var(--hair);background:var(--ground);position:sticky;top:56px;
z-index:39;font:400 11.5px/1 var(--mono);color:var(--ink-45);overflow-x:auto;
white-space:nowrap}
.trust b{font-weight:500;color:var(--ink-70)}
.trust .sep{color:var(--hair)}
.trust.t-ok b.head{color:var(--ok)}
.trust.t-warn b.head{color:var(--warn)}
.trust.t-bad b.head{color:var(--bad)}
.pill{display:inline-flex;align-items:center;gap:6px;height:24px;padding:0 10px;
border:1px solid var(--hair);border-radius:3px;font:500 11px/1 var(--mono);
letter-spacing:.06em;text-transform:uppercase;color:var(--ink-45);background:none}
.pill.sel:hover{color:var(--ink);border-color:var(--ink-45)}
.themesw{display:inline-flex;align-items:center;gap:3px;padding:2px;
border:1px solid var(--hair);border-radius:999px;background:var(--surface)}
.themesw button{width:22px;height:22px;padding:0;border:0;border-radius:50%;
background:none;color:var(--ink-45);display:flex;align-items:center;
justify-content:center;transition:background 120ms ease-out,color 120ms ease-out}
.themesw button svg{width:12px;height:12px;fill:none;stroke:currentColor;
stroke-width:1.5;stroke-linecap:round;stroke-linejoin:round}
.themesw button:hover{color:var(--ink)}
.themesw button[aria-pressed="true"]{background:var(--ink);color:var(--surface)}
.themesw button[aria-pressed="true"]:hover{color:var(--surface)}
.dot{width:6px;height:6px;border-radius:50%;background:var(--ok);flex-shrink:0}
.dot.live{animation:pulse 2.4s ease-in-out infinite}
@keyframes pulse{0%,100%{opacity:.35}50%{opacity:1}}
.grow{margin-left:auto}
.screen{display:none;padding:16px 18px}
.screen.on{display:block}
.screen>h1{font-size:24px;margin-bottom:2px}
.screen>.lede{color:var(--ink-45);font-size:13px;margin-bottom:18px;max-width:62ch}

/* ------------------------------------------------------------- surfaces */
.card{background:var(--surface);border:1px solid var(--hair);border-radius:4px;
margin-bottom:14px}
.card>header{padding:12px 16px;border-bottom:1px solid var(--hair);display:flex;
align-items:baseline;gap:10px;flex-wrap:wrap}
.card>header h2{font-size:12px;letter-spacing:.14em;text-transform:uppercase}
.card>header .sub{font:400 12px/1.4 var(--sans);color:var(--ink-45);letter-spacing:0}
.card>header .grow{margin-left:auto}
.body{padding:14px 16px}
.scroll{overflow-x:auto}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:18px}

/* ----------------------------------------------------------------- kpis */
.kpis{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:10px;margin-bottom:12px}
.kpi{background:var(--surface);border:1px solid var(--hair);border-radius:4px;
padding:10px 13px;position:relative;display:flex;flex-direction:column;gap:2px;
min-width:0;overflow:hidden}
.kpi .k,.kpi .basis{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.kpi .k{font:500 10px/1.3 var(--mono);letter-spacing:.08em;text-transform:uppercase;
color:var(--ink-45)}
.kpi .v{font:700 27px/1.04 var(--sans);letter-spacing:-0.02em;color:var(--ink);
font-variant-numeric:tabular-nums}
.kpi .s{font:400 11px/1.4 var(--mono);color:var(--ink-45)}
.kpi .row{display:flex;align-items:flex-end;gap:8px;justify-content:space-between}
/* The target line and the verb sit on the floor of the tile. `auto` eats the
   slack the grid's equal heights leave above them, so all five line up
   whatever the copy above is doing. */
.kpi .kfoot{margin-top:auto;display:flex;flex-direction:column;gap:2px}
/* Just above the 3-column breakpoint five tiles get narrow enough that
   `target 10.0%` broke across two lines. Let the row wrap between its two
   items instead — a figure split mid-phrase reads as two figures. */
.kpi .kfoot .row{flex-wrap:wrap;row-gap:1px}
.kpi .tgt{white-space:nowrap}
.kpi .cta{font:500 11px/1 var(--sans);color:var(--ink-45);background:none;border:0;
padding:4px 0 0;text-align:left}
.kpi .cta:hover{color:var(--ink)}
.delta{font:500 11px/1 var(--mono);white-space:nowrap}
.delta.good{color:var(--ok)}.delta.bad{color:var(--bad)}.delta.flat{color:var(--ink-45)}
.spark{display:block}

/* --------------------------------------------------------- insight card */
.insight{background:var(--surface);border:1px solid var(--hair);border-radius:4px;
padding:13px 16px;margin-bottom:10px}
.insight.applied{opacity:.72}
.ihead{display:flex;align-items:flex-start;gap:10px}
.sev{display:inline-flex;align-items:center;gap:6px;flex-shrink:0;margin-top:3px}
.sev i{width:6px;height:6px;border-radius:50%;flex-shrink:0}
.sev span{font:500 10px/1 var(--mono);letter-spacing:.08em;text-transform:uppercase}
.sev.critical i,.sev.critical span{background:none;color:var(--bad)}
.sev.critical i{background:var(--bad)}
.sev.high i{background:var(--warn)}.sev.high span{color:var(--warn)}
.sev.medium i{background:var(--ink-45)}.sev.medium span{color:var(--ink-45)}
.sev.low i{background:var(--ink-45);opacity:.6}.sev.low span{color:var(--ink-45)}
.ihead h3{font-size:16px;flex-grow:1;min-width:0}
.impact{flex-shrink:0;text-align:right;font:500 12px/1.3 var(--mono);color:var(--ink);
border:1px solid var(--hair);border-radius:3px;padding:4px 9px;white-space:nowrap}
.claim{margin:6px 0 0;color:var(--ink-70);max-width:62ch;font-size:13.5px;line-height:1.5}
.ev{margin-top:7px;display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center;
font:400 11.5px/1.5 var(--mono);color:var(--ink-45)}
.ev b{color:var(--ink-70);font-weight:500}
.ev .drill{background:none;border:0;color:var(--ink-70);text-decoration:underline;
text-underline-offset:3px;font:inherit;padding:0}
.ev .drill:hover{color:var(--ink)}
.rec{margin-top:7px;background:var(--wash);border:1px solid var(--hair);
border-radius:3px;padding:5px 10px;font:400 12px/1.5 var(--mono);
color:var(--ink-70);overflow-x:auto;white-space:nowrap}
.rec::before{content:"fix ";color:var(--ink-45)}
.actions{margin-top:10px;display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.btn{display:inline-flex;align-items:center;gap:7px;height:28px;padding:0 12px;
border:1px solid var(--hair);border-radius:3px;background:none;color:var(--ink-70);
font:500 12px/1 var(--sans)}
.btn:hover{color:var(--ink);border-color:var(--ink-45)}
.btn.primary{background:var(--cream);border-color:var(--cream);
color:var(--accent-ink)}
.btn.primary:hover{opacity:.88;color:var(--accent-ink)}
.btn[disabled]{opacity:.4;cursor:not-allowed}
.btn.ghost{border-color:transparent;color:var(--ink-45);padding:0 6px}
.btn.ghost:hover{color:var(--ink-70)}
.applied-note{font:400 12px/1.4 var(--mono);color:var(--ink-45)}
.applied-note b{color:var(--ink-70);font-weight:500}
.menu{position:relative;display:inline-block}
.menu>ul{display:none;position:absolute;right:0;bottom:34px;z-index:30;min-width:180px;
list-style:none;margin:0;padding:4px;background:var(--surface);
border:1px solid var(--hair);border-radius:4px}
.menu.open>ul{display:block}
.menu li button{display:block;width:100%;text-align:left;background:none;border:0;
padding:7px 10px;border-radius:3px;color:var(--ink-70);font:400 12.5px/1 var(--sans)}
.menu li button:hover{background:var(--wash);color:var(--ink)}

/* ------------------------------------------------------------------ tag */
.tag{display:inline-flex;align-items:center;gap:5px;border:1px solid var(--hair);
color:var(--ink-45);background:none;font-family:var(--mono);font-size:11px;
text-transform:uppercase;letter-spacing:.06em;padding:2px 7px;border-radius:3px;
white-space:nowrap;vertical-align:middle}
.tag i{width:5px;height:5px;border-radius:50%;background:currentColor;flex-shrink:0}
.tag.ok{color:var(--ok);border-color:var(--ok-b)}
.tag.warn{color:var(--warn);border-color:var(--warn-b)}
.tag.bad{color:var(--bad);border-color:var(--bad-b)}
.tag.plain{color:var(--ink-70);border-color:var(--hair)}
.unk{color:var(--ink-45);font-family:var(--mono);border-bottom:1px dotted var(--hair);
cursor:help}
.approx{color:var(--ink-45)}

/* --------------------------------------------------------------- tables */
table{border-collapse:collapse;width:100%}
th{font:500 10.5px/1.4 var(--mono);letter-spacing:.08em;text-transform:uppercase;
color:var(--ink-45);text-align:left;padding:8px 14px;border-bottom:1px solid var(--hair);
white-space:nowrap;background:var(--surface)}
td{padding:0 14px;height:32px;border-bottom:1px solid var(--hair);
font:400 12.5px/1.4 var(--mono);color:var(--ink-70);vertical-align:middle}
td.s{font-family:var(--sans);font-size:13px}
td b{color:var(--ink);font-weight:500}
tr:last-child td{border-bottom:none}
th.r,td.r{text-align:right}
tbody tr:hover td{background:var(--wash)}
tbody tr:hover .rowcta{opacity:1}
.rowcta{opacity:0;transition:opacity 120ms ease}
.chip{display:inline-block;font:400 11px/1.5 var(--mono);color:var(--ink-70);
border:1px solid var(--hair);border-radius:3px;padding:0 5px;margin:1px 0;white-space:nowrap}
.arrow{color:var(--ink-45);font-size:10px;margin:0 2px}
.bar{height:6px;border-radius:2px;background:var(--wash);overflow:hidden;min-width:60px}
.bar>i{display:block;height:100%;background:var(--ink-45)}
.bar>i.focal{background:var(--cream)}

/* --------------------------------------------------------------- drawer */
.scrim{position:fixed;inset:0;background:rgba(0,0,0,.6);z-index:60;display:none}
.scrim.open{display:block}
.drawer{position:fixed;top:0;right:0;bottom:0;width:min(560px,100vw);z-index:61;
background:var(--surface);border-left:1px solid var(--hair);display:none;
flex-direction:column;transform:translateX(12px);transition:transform 200ms ease}
.drawer.open{display:flex;transform:none}
.drawer>header{padding:16px 20px;border-bottom:1px solid var(--hair);display:flex;
align-items:flex-start;gap:10px}
.drawer>header h2{font-size:18px;flex-grow:1}
.drawer .scrollbody{overflow-y:auto;padding:18px 20px;flex-grow:1}
.drawer footer{padding:14px 20px;border-top:1px solid var(--hair);display:flex;
gap:8px;align-items:center;flex-wrap:wrap}
.sect{margin-bottom:18px}
.sect>h4{font:500 10.5px/1.4 var(--mono);letter-spacing:.1em;text-transform:uppercase;
color:var(--ink-45);margin:0 0 8px}
.yaml{width:100%;min-height:96px;resize:vertical;background:var(--code);
border:1px solid rgba(255,255,255,.14);border-radius:3px;padding:11px 13px;
color:rgba(255,255,255,.66);
font:400 12.5px/1.7 var(--mono);tab-size:2}
.yaml:focus{outline:1px solid rgba(255,255,255,.42);outline-offset:-1px}
.figs{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.fig{border:1px solid var(--hair);border-radius:3px;padding:10px 12px}
.fig .k{font:500 10px/1.3 var(--mono);letter-spacing:.08em;text-transform:uppercase;
color:var(--ink-45)}
.fig .v{font:700 22px/1.1 var(--sans);letter-spacing:-.02em;color:var(--ink)}
.fig.risk .v{color:var(--bad)}
.fig .s{font:400 11px/1.4 var(--mono);color:var(--ink-45)}
.arith{background:var(--code);border:1px solid rgba(255,255,255,.14);
border-radius:3px;padding:10px 13px;font:400 12px/1.9 var(--mono);
color:rgba(255,255,255,.66);white-space:pre-line}
.arith .tot{color:#FFFFFF;border-top:1px solid rgba(255,255,255,.14);
display:block;margin-top:5px;padding-top:5px}
.blocklist{max-height:190px;overflow-y:auto;border:1px solid var(--hair);border-radius:3px}
.blocklist div{display:flex;gap:10px;align-items:center;padding:6px 11px;
border-bottom:1px solid var(--hair);font:400 11.5px/1.4 var(--mono)}
.blocklist div:last-child{border-bottom:none}
.blocklist .cid{color:var(--ink-45);flex-grow:1;min-width:0;overflow:hidden;
text-overflow:ellipsis}
.modes{display:inline-flex;border:1px solid var(--hair);border-radius:3px;overflow:hidden}
.modes button{background:none;border:0;padding:6px 13px;color:var(--ink-45);
font:500 11px/1 var(--mono);letter-spacing:.08em;text-transform:uppercase;
border-right:1px solid var(--hair)}
.modes button:last-child{border-right:0}
.modes button.on{background:var(--wash);color:var(--ink)}
.modes button[disabled]{opacity:.35;cursor:not-allowed}
.gatenote{margin-top:9px;padding:9px 12px;border:1px solid var(--warn-b);
border-radius:3px;font:400 12px/1.55 var(--sans);color:var(--ink-70);display:none}
.gatenote.show{display:block}
.gatenote label{display:flex;gap:8px;align-items:center;margin-top:8px;
font-family:var(--mono);font-size:11.5px;color:var(--ink-45)}
.applynote{font:400 11.5px/1.5 var(--mono);color:var(--ink-45);flex-basis:100%;margin:0}

/* --------------------------------------------------------------- charts */
.chart{width:100%;height:auto;display:block}
.chart .axis{stroke:var(--hair)}
.chart .grid{stroke:var(--hair);stroke-dasharray:2 4}
.chart .lbl{fill:var(--ink-45);font:400 10px/1 var(--mono)}
.chart .ser-a{fill:var(--ink-45)}
.chart .ser-b{fill:var(--cream)}
.chart .line{fill:none;stroke:var(--ink);stroke-width:1.5}
.chart .band{fill:var(--ink-45);opacity:.22}
.chart .deploy{stroke:var(--ink-45);stroke-dasharray:2 3}
.chart .thresh{stroke:var(--warn);stroke-dasharray:3 3}
.chart .pip{fill:var(--bad)}
.caption{font-size:13px;color:var(--ink-70);margin:0 0 10px;max-width:62ch}
.astable{display:none}
.astable.on{display:block}

/* --------------------------------------------------------------- funnel */
.funnel{display:flex;flex-direction:column;gap:6px}
.fstep{display:grid;grid-template-columns:180px 1fr 150px;gap:12px;align-items:center;
background:none;border:0;padding:4px 0;text-align:left;width:100%}
.fstep:hover .fbar>i{background:var(--ink-70)}
.fstep .fname{font:400 12.5px/1.4 var(--mono);color:var(--ink-70)}
.fbar{height:22px;background:var(--wash);border-radius:2px;overflow:hidden}
.fbar>i{display:block;height:100%;background:var(--ink-45)}
.fstep .fnum{font:400 11.5px/1.4 var(--mono);color:var(--ink-45);text-align:right}
.drop{font:400 11.5px/1.4 var(--mono);color:var(--bad)}

/* ------------------------------------------------------------- sessions */
.sess{display:grid;grid-template-columns:300px 1fr;gap:16px;align-items:start}
.filterchip{display:inline-flex;align-items:center;gap:8px;border:1px solid var(--hair);
border-radius:3px;padding:4px 10px;font:400 11.5px/1 var(--mono);color:var(--ink-70);
margin-bottom:10px}
.filterchip button{background:none;border:0;color:var(--ink-45);padding:0;font-size:13px}
.filterchip button:hover{color:var(--ink)}
.slist{border:1px solid var(--hair);border-radius:4px;max-height:72vh;overflow-y:auto;
background:var(--surface)}
.sbtn{display:block;width:100%;text-align:left;background:none;border:0;
border-bottom:1px solid var(--hair);padding:10px 13px;color:var(--ink-70)}
.sbtn:hover{background:var(--wash)}
.sbtn.on{background:var(--wash);box-shadow:inset 2px 0 0 var(--cream)}
.sbtn .id{font:500 12px/1.4 var(--mono);color:var(--ink)}
.sbtn .meta{font:400 11px/1.5 var(--mono);color:var(--ink-45);margin-top:4px;
display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.spane{display:none}.spane.on{display:block}
.tl{display:grid;grid-template-columns:60px 96px 1fr auto;gap:12px;align-items:baseline;
padding:8px 18px;border-bottom:1px solid var(--hair);font:400 12px/1.5 var(--mono)}
.tl:last-child{border-bottom:none}
.tl .t{color:var(--ink-45)}
.tl .what{color:var(--ink-70);min-width:0;word-break:break-word}
.tl .what b{color:var(--ink);font-weight:500}
.tl .num{color:var(--ink-45);text-align:right;white-space:nowrap}
.tl.blocked{box-shadow:inset 2px 0 0 var(--bad)}
.tl.blocked .what{color:var(--bad)}
.argdiff{margin-top:3px;color:var(--warn)}

/* ------------------------------------------------------------- process */
.dfg{width:100%;height:auto}
.dfg .edge{stroke:var(--ink-45)}
.dfg .arrow{fill:var(--ink-45)}
.dfg .arrow-loop{fill:var(--warn)}
.dfg .loop-edge{stroke:var(--warn);stroke-width:1.4}
.dfg .loop-label{fill:var(--warn);font:500 10px/1 var(--mono)}
.dfg .node rect{fill:var(--ground);stroke:var(--hair)}
.dfg .node-name{fill:var(--ink);font:500 12px/1 var(--mono)}
.dfg .node-count{fill:var(--ink-45);font:400 10px/1 var(--mono)}
.dfg .edge-label{fill:var(--ink-45);font:400 10px/1 var(--mono);paint-order:stroke;
stroke:var(--surface);stroke-width:3px}
.dfg .terminal{fill:var(--ink)}
.dfg .terminal.end{fill:none;stroke:var(--ink);stroke-width:2}

/* ----------------------------------------------------------------- code */
/* The code surface stays #0D0D0D in both themes: the brand pins the syntax
   tokens to it, and they are unreadable on white. */
.codeblk{background:var(--code);border:1px solid rgba(255,255,255,.14);
border-radius:3px;padding:13px 15px;font:400 12.5px/1.9 var(--mono);
color:rgba(255,255,255,.66);white-space:pre;overflow-x:auto}
.codeblk .hl{display:block;background:rgba(255,255,255,.07);margin:0 -15px;
padding:0 15px}
.codeblk .cm{color:var(--syn-comment);font-style:italic}
.codeblk .kw{color:var(--syn-keyword)}
.codeblk .st{color:var(--syn-string)}
.codeblk .nu{color:var(--syn-number)}
.codeblk .pn{color:var(--syn-punctuation)}

.empty{padding:26px 18px;color:var(--ink-45);font-size:13px;max-width:62ch}
.empty b{color:var(--ink-70);font-weight:500;display:block;margin-bottom:4px}
.banner{border:1px solid var(--warn-b);border-radius:3px;padding:11px 14px;
margin-bottom:16px;font-size:13px;color:var(--ink-70)}
.banner b{color:var(--warn);font-weight:500}

:focus-visible{outline:2px solid var(--cream);outline-offset:2px}
@media (max-width:1100px){
.app{grid-template-columns:64px 1fr}
.rail{padding:14px 8px 10px;align-items:center}
.brandtext,.nav .lbl,.nav .n,.acctname,.collapse .lbl{display:none}
.brand{justify-content:center;padding:2px 0 26px}
.nav{justify-content:center;padding:0;gap:0;width:44px}
.acct{justify-content:center;padding:6px 0}
.collapse{justify-content:center;padding:0;width:44px}
.collapse svg{margin-left:0;transform:rotate(180deg)}
.kpis{grid-template-columns:repeat(3,1fr)}
.grid2{grid-template-columns:1fr}
.drawer{width:100vw}
.sess{grid-template-columns:1fr}}
@media (max-width:700px){
.mobile-lock{display:inline!important}
.btn[data-cls="A"],.btn[data-cls="B"],.modes{pointer-events:none;opacity:.4}}
.mobile-lock{display:none;font:400 11.5px/1.4 var(--mono);color:var(--warn)}
@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
"""

CSS += """
/* ----------------------------------------------- v2: context + ribbon */
.ctxbar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;
font:400 11.5px/1 var(--mono);color:var(--ink-45);margin-bottom:12px}
.ctxbar .sep{color:var(--hair)}
.ribbon{display:flex;align-items:center;gap:10px;padding:9px 2px;margin-bottom:14px;
border-top:1px solid var(--hair);border-bottom:1px solid var(--hair);
font:400 12px/1 var(--mono);color:var(--ink-45)}
.ribbon .sep{color:var(--hair)}
.ribbon .saved{letter-spacing:.06em;color:var(--ink-45)}
.ribbon .saved b{color:var(--ok);font-weight:500;font-size:13.5px;margin-left:6px}
.footstrip{display:flex;align-items:center;gap:10px;padding:11px 2px;
border-top:1px solid var(--hair);font:400 12px/1 var(--mono);color:var(--ink-45)}
.footstrip b{color:var(--ink);font-weight:500}
.footstrip .sep{color:var(--hair)}

/* ------------------------------------------------------- v2: kpi tile */
.kpi .basis{font:400 11px/1.4 var(--mono);color:var(--ink-45)}
.kpi .row:last-of-type{margin-top:3px}
.kpi .tgt,.kpi .notarget{font:400 11px/1.4 var(--mono);color:var(--ink-45)}
.kpi .notarget{opacity:.85}
.kpi.s-warn .v{color:var(--warn)}
.kpi.s-bad .v{color:var(--bad)}
.kpi .cta.fix{color:var(--ink);font-weight:500}
.kpi .cta.fix::after{content:" →"}
.lnk{background:none;border:0;padding:0;color:var(--ink-70);font:inherit;
text-decoration:underline;text-underline-offset:3px}
.lnk:hover{color:var(--ink)}

/* -------------------------------------------------- v2: card details */
.conf{font:400 11px/1 var(--mono);color:var(--ink-45);white-space:nowrap}
.conf.c-low{color:var(--warn)}
.actions .grow{margin-left:auto}
.more{padding:10px 2px 2px;font:400 12px/1.5 var(--mono);color:var(--ink-45)}
.suppline{padding:5px 0;font:400 11.5px/1.4 var(--mono);color:var(--ink-45);
border-top:1px solid var(--hair)}
"""

CSS += """
.kpi .tnote{font:400 10.5px/1.35 var(--mono);color:var(--warn);opacity:.85;
margin-top:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
"""

CSS += """
/* ================================================= process map (rebuilt) */
.pm .pm-legend{display:inline-flex;align-items:center;gap:7px}
.pm .sw-modal{width:16px;height:2px;background:var(--cream);display:inline-block}
.pm-ctl{display:inline-flex;gap:1px}
.pm-ctl .btn.on{color:var(--ink);background:var(--wash)}
.pm-bar{display:flex;align-items:center;gap:9px;padding:9px 16px;
border-bottom:1px solid var(--hair);font:400 11.5px/1 var(--mono);color:var(--ink-45)}
.pm-bar .sep{color:var(--hair)}
.pm-bar b{color:var(--ink-70);font-weight:500}
.pm-cov{display:inline-flex;align-items:center;gap:8px;letter-spacing:.08em}
.pm-cov input{width:120px;accent-color:var(--cream);height:3px}
.pm-hidden{color:var(--warn)}
.pm-hint{color:var(--ink-45);opacity:.8}
.pm-warn{padding:8px 16px;border-bottom:1px solid var(--hair);
font:400 11.5px/1.5 var(--mono);color:var(--warn)}
.pm-canvas{position:relative;overflow:hidden;background:var(--ground)}
.pm-svg{display:block;width:100%;height:340px;cursor:grab;touch-action:none}
.pm-svg.grabbing{cursor:grabbing}

/* --- nodes ------------------------------------------------------------- */
.pm-node{cursor:pointer}
.pm-node .box{fill:var(--surface);stroke:var(--hair);stroke-width:1}
.pm-node .accent{fill:var(--ink);opacity:.3}
.pm-node .nname{fill:var(--ink);font:500 13px/1 var(--mono)}
.pm-node .nsub{fill:var(--ink-45);font:400 11px/1 var(--mono)}
.pm-node .ncost{fill:var(--ink-70);font:400 11px/1 var(--mono)}
.pm-node .nterm{fill:var(--ink-45);font:400 11px/1 var(--mono)}
.pm-node .term{fill:var(--ink)}
.pm-node .term.ring{fill:none;stroke:var(--ink);stroke-width:2}
.pm-node .pip{fill:var(--bad)}
.pm-node .unbal{fill:var(--warn);font:500 10px/1 var(--mono)}
.pm-node .o-res{fill:var(--ink-45)}
.pm-node .o-esc{fill:var(--warn)}
.pm-node .o-aban{fill:var(--bad)}
.pm-node .o-blk{fill:var(--bad-deep)}
.n-drop .box{fill:none;stroke:var(--bad);stroke-dasharray:3 3}
.n-drop .nname{fill:var(--bad)}
.pm-node:focus-visible .box{stroke:var(--cream);stroke-width:2}

/* --- edges -------------------------------------------------------------- */
.pm-edge{cursor:pointer}
.pm-edge .hit{stroke:transparent;stroke-width:16;fill:none}
.pm-edge .line{fill:none;stroke:var(--ink);stroke-opacity:var(--op,.35);
stroke-width:var(--sw,1.5px);stroke-linecap:round;stroke-linejoin:round}
.e-modal .line{stroke:var(--cream);stroke-opacity:.75}
.e-back .line{stroke:var(--warn);stroke-opacity:.45;stroke-dasharray:4 3}
.e-self .line{stroke:var(--warn);stroke-opacity:.6;stroke-width:1.4}
.e-viol .line{stroke:var(--bad);stroke-opacity:.6}
.e-drop .line{stroke:var(--bad);stroke-opacity:.5;stroke-dasharray:2 3}
.pm-edge .loopn{fill:var(--warn);font:500 10px/1 var(--mono)}
.elabel{opacity:0;transition:opacity 120ms ease-out}
.elabel rect{fill:var(--ground);stroke:none}
.elabel text{fill:var(--ink-45);font:400 10px/1 var(--mono)}
.lbl-top .elabel{opacity:1}

/* --- hover / pin -------------------------------------------------------- */
.pm-node,.pm-edge{transition:opacity 120ms ease-out}
.pm.hov .pm-node.dim,.pm.hov .pm-edge.dim{opacity:.10}
.pm.hov .pm-edge.adj .line,.pm.hov .pm-edge.on .line{stroke-opacity:1}
.pm.hov .pm-edge.adj .elabel,.pm.hov .pm-edge.on .elabel{opacity:1}
.pm.hov .pm-edge.adj .line,.pm.hov .pm-edge.on .line{stroke-width:calc(var(--sw,1.5px) + 1px)}
.pm.hov .pm-node.on .box{stroke:var(--ink);stroke-width:1.5}
.pm.pinned .pm-node.on .box{stroke:var(--cream);stroke-width:2}
.pm.pinned .pm-edge.on .line{stroke-opacity:1}
.pm.z-far .ncost,.pm.z-far .pm-node rect[class^="o-"]{display:none}
.pm.z-far .elabel{display:none}

/* --- tooltip ------------------------------------------------------------ */
.pm{position:relative}
.pm-tip{position:absolute;z-index:20;min-width:250px;max-width:330px;
max-height:min(70vh,460px);overflow-y:auto;
background:var(--surface);border:1px solid var(--hair);border-radius:4px;
padding:11px 13px;font:400 11.5px/1.5 var(--mono);color:var(--ink-70);
pointer-events:auto;box-shadow:0 6px 22px var(--shadow)}
.pm-tip h4{margin:0 0 2px;font:500 12.5px/1.3 var(--mono);color:var(--ink);
letter-spacing:0;text-transform:none}
.pm-tip hr{border:0;border-top:1px solid var(--hair);margin:7px 0}
.pm-tip .tr{display:flex;gap:10px;justify-content:space-between;align-items:baseline}
.pm-tip .tr b{color:var(--ink);font-weight:500;text-align:right}
.pm-tip .k{color:var(--ink-45);letter-spacing:.08em;font-size:10px}
.pm-tip .bad{color:var(--bad)}
.pm-tip .tacts{display:flex;gap:6px;flex-wrap:wrap}
.pm-tip .btn{height:26px;font-size:11px;padding:0 9px}
@media (prefers-reduced-motion:reduce){
.pm-node,.pm-edge,.elabel{transition:none!important}}
"""

CSS += """
/* ------------------------------------------- process map: navigation ---- */
/* JS refines this from the drawing's aspect; these are the pre-script paint. */
.pm-svg{height:clamp(380px,54vh,620px)}
.pm.expanded .pm-svg{height:clamp(520px,82vh,1100px)}
.pm-canvas{position:relative}

.pm-nav{position:absolute;right:12px;bottom:12px;z-index:12;display:flex;
flex-direction:column;gap:-1px;border:1px solid var(--hair);border-radius:4px;
overflow:hidden;background:var(--surface)}
.pm-nb{width:30px;height:28px;display:flex;align-items:center;justify-content:center;
background:none;border:0;border-bottom:1px solid var(--hair);color:var(--ink-45);
font:500 9.5px/1 var(--mono);padding:0}
.pm-nb:last-child{border-bottom:0}
.pm-nb:hover{background:var(--wash);color:var(--ink)}
.pm-nb[disabled]{opacity:.3;cursor:not-allowed}
.pm-nb svg{width:13px;height:13px;fill:none;stroke:currentColor;stroke-width:1.5;
stroke-linecap:round}
.pm-nb.pm-level{width:30px;letter-spacing:0;font-size:9px}

.pm-minimap{position:absolute;right:52px;bottom:12px;z-index:12;width:132px;
height:76px;border:1px solid var(--hair);border-radius:4px;background:var(--ground);
overflow:hidden;cursor:crosshair}
.pm-minimap .pm-mini-svg{width:100%;height:100%;display:block;opacity:.5}
.pm-minimap text,.pm-minimap .elabel,.pm-minimap .loopn{display:none}
.pm-mini-view{position:absolute;border:1px solid var(--cream);
background:rgba(245,240,232,.10);pointer-events:none;border-radius:1px}
:root[data-theme="light"] .pm-mini-view{background:rgba(10,10,10,.08)}

@media (max-width:860px){.pm-minimap{display:none}}
"""

CSS += """
/* ------------------------------------------------ sessions: filter bar -- */
.filterbar{display:flex;flex-wrap:wrap;align-items:center;gap:8px;padding:10px 12px;
margin-bottom:10px;border:1px solid var(--hair);border-radius:4px;
background:var(--surface)}

.facet{position:relative}
.fbtn{display:inline-flex;align-items:center;gap:6px;height:28px;padding:0 10px;
border:1px solid var(--hair);border-radius:3px;background:none;color:var(--ink-70);
font:500 11.5px/1 var(--sans)}
.fbtn:hover{color:var(--ink);border-color:var(--ink-45)}
.fbtn.on{border-color:var(--cream);color:var(--ink)}
.fbtn i{font-style:normal;font-size:9px;color:var(--ink-45)}
.fbtn .fn{min-width:15px;height:15px;padding:0 4px;border-radius:8px;
background:var(--cream);color:var(--accent-ink);font:600 9.5px/15px var(--mono);
text-align:center}
.fpop{position:absolute;z-index:35;top:32px;left:0;min-width:190px;max-height:264px;
overflow-y:auto;padding:5px;background:var(--surface);border:1px solid var(--hair);
border-radius:4px;box-shadow:0 8px 24px var(--shadow)}
.fpop-head{display:flex;gap:10px;padding:3px 7px 6px;border-bottom:1px solid var(--hair);
margin-bottom:4px}
.fpop-head .lnk{font:400 10.5px/1 var(--mono);color:var(--ink-45)}
.fopt{display:flex;align-items:center;gap:8px;padding:5px 7px;border-radius:3px;
font:400 11.5px/1.3 var(--mono);color:var(--ink-70);cursor:pointer}
.fopt:hover{background:var(--wash);color:var(--ink)}
.fopt input{margin:0;accent-color:var(--cream);flex-shrink:0}
.fopt span{flex-grow:1;min-width:0;overflow:hidden;text-overflow:ellipsis}
.fopt b{font-weight:400;color:var(--ink-45);font-size:10.5px}

.frange{display:inline-flex;align-items:center;gap:5px;height:28px;padding:0 8px;
border:1px solid var(--hair);border-radius:3px}
.frange .flab{font:500 9.5px/1 var(--mono);letter-spacing:.08em;text-transform:uppercase;
color:var(--ink-45)}
.frange .fdash{color:var(--ink-45);font-size:10px}
.frange input{width:74px;height:20px;padding:0 5px;border:1px solid var(--hair);
border-radius:2px;background:var(--ground);color:var(--ink);
font:400 11px/1 var(--mono)}
.frange input::placeholder{color:var(--ink-45);opacity:.75}
.frange input:focus-visible{outline:2px solid var(--cream);outline-offset:1px}

.fsearch{flex-grow:1;min-width:180px;display:flex}
.fsearch input{flex-grow:1;height:28px;padding:0 10px;border:1px solid var(--hair);
border-radius:3px;background:var(--ground);color:var(--ink);
font:400 11.5px/1 var(--mono)}
.fsearch input::placeholder{color:var(--ink-45)}
.fsearch input:focus-visible{outline:2px solid var(--cream);outline-offset:1px}

.fchips{display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin-bottom:10px}
.fchip{display:inline-flex;align-items:center;gap:6px;height:24px;padding:0 4px 0 9px;
border:1px solid var(--hair);border-radius:3px;background:var(--surface);
font:400 11.5px/1 var(--mono);color:var(--ink-70);white-space:nowrap}
.fchip i{font-style:normal;color:var(--ink-45);letter-spacing:.06em}
.fchip i::after{content:":";margin-right:2px}
.fchip.src{border-color:var(--cream);color:var(--ink)}
.fchip button{width:16px;height:16px;display:flex;align-items:center;
justify-content:center;border:0;border-radius:2px;background:none;color:var(--ink-45);
font-size:13px;line-height:1;padding:0}
.fchip button:hover{background:var(--wash);color:var(--ink)}
.fcount{font:400 11.5px/1 var(--mono);color:var(--ink-45);margin-left:4px}
.sbtn[hidden]{display:none}
"""

CSS += """
/* ================================================= sessions: proof surface */
.sortbar{display:flex;align-items:center;gap:8px;margin-bottom:10px}
.sortbar select{height:26px;padding:0 7px;border:1px solid var(--hair);border-radius:3px;
background:var(--ground);color:var(--ink-70);font:400 11.5px/1 var(--mono)}
.fromchip{display:flex;align-items:center;gap:10px;padding:8px 12px;margin-bottom:10px;
border:1px solid var(--cream);border-radius:3px;background:var(--surface);
font:400 11.5px/1 var(--mono);color:var(--ink)}
.fromchip .mis{color:var(--warn)}

/* --- list rail ---------------------------------------------------------- */
.sbtn{padding:9px 12px}
.srow1{display:flex;align-items:center;gap:8px;margin-bottom:4px}
.sid{font:500 12px/1 var(--mono);color:var(--ink)}
.svar{font:400 11px/1 var(--mono);color:var(--ink-45)}
.srow2{display:block;font:400 11px/1.5 var(--mono);color:var(--ink-45)}
.srow3{display:flex;flex-wrap:wrap;gap:5px;margin-top:6px}
.dimr{color:var(--ink-45);opacity:.8}

/* --- detail header ------------------------------------------------------ */
.shead{display:block;padding:12px 16px;border-bottom:1px solid var(--hair)}
.sh1{display:flex;align-items:center;gap:9px;margin-bottom:5px}
.shid{font:500 13px/1 var(--mono);color:var(--ink)}
.sh2{font:400 11.5px/1.6 var(--mono);color:var(--ink-70)}
.sh3{font:400 11px/1.6 var(--mono);color:var(--ink-45)}
.tqwarn{padding:8px 16px;border-bottom:1px solid var(--hair);
font:400 11.5px/1.5 var(--mono);color:var(--warn)}
.fsummary{display:flex;flex-wrap:wrap;align-items:center;gap:8px;padding:9px 16px;
border-bottom:1px solid var(--hair)}
.fsum{display:inline-flex;align-items:center;gap:6px;background:none;border:0;padding:0;
font:400 11.5px/1 var(--mono);color:var(--ink-70)}
.fsum:hover{color:var(--ink)}
.pathstrip{padding:11px 16px;border-bottom:1px solid var(--hair)}

/* --- the log ------------------------------------------------------------ */
.logwrap{position:relative}
.loghead,.lrow,.logfoot{display:grid;
grid-template-columns:26px 62px 74px minmax(0,1fr) 92px 84px 68px;
gap:10px;align-items:baseline;padding:6px 16px}
.loghead{font:500 9.5px/1 var(--mono);letter-spacing:.09em;text-transform:uppercase;
color:var(--ink-45);border-bottom:1px solid var(--hair);position:sticky;top:0;
background:var(--surface);z-index:2}
.lrow{border-bottom:1px solid var(--hair);font:400 12px/1.5 var(--mono);
color:var(--ink-70)}
.lrow:hover{background:var(--wash)}
.lrow:focus-visible{outline:2px solid var(--cream);outline-offset:-2px}
.lrow.blocked{box-shadow:inset 2px 0 0 var(--bad)}
.ln,.lu,.ld,.loghead .ln,.loghead .lu,.loghead .ld{text-align:right}
.lt{color:var(--ink-45);white-space:nowrap}
.ln{color:var(--ink);font-variant-numeric:tabular-nums}
.lu{color:var(--ink-70);font-variant-numeric:tabular-nums}
.ld{color:var(--ink-45);font-variant-numeric:tabular-nums}
.lc{min-width:0;word-break:break-word;position:relative;padding-left:30px}
.lc b{color:var(--ink);font-weight:500}
.logfoot{position:sticky;bottom:0;background:var(--surface);
border-top:1px solid var(--hair);font:500 11.5px/1.5 var(--mono);color:var(--ink);
z-index:2}
.blockline{margin-top:3px;color:var(--bad);font-size:11.5px}
.argdiff{margin-top:3px;color:var(--warn);font-size:11.5px}

/* gutter: annotation brackets and the folded gate decision */
.lg{display:flex;align-items:stretch;gap:2px;align-self:stretch;position:relative}
.br{width:2px;border-radius:1px;display:block}
.br-bad{background:var(--bad)}
.br-warn{background:var(--warn)}
.br-plain{background:var(--ink-45);opacity:.5}
.pip{width:4px;height:4px;border-radius:50%;align-self:center;flex-shrink:0}
.pip-allow{background:var(--ok);opacity:.55}
.pip-warn{background:var(--warn)}
.pip-block{background:var(--bad)}

/* cumulative token trace */
.cumbar{position:absolute;left:0;top:50%;transform:translateY(-50%);width:24px;
height:9px;background:var(--wash);border-radius:1px;overflow:hidden}
.cumbar>i{display:block;height:100%;background:var(--ink-45);opacity:.45}

/* --- annotations -------------------------------------------------------- */
.anno{margin:0 16px;border-left:2px solid var(--ink-45);padding-left:10px}
.anno.sev-bad{border-left-color:var(--bad)}
.anno.sev-warn{border-left-color:var(--warn)}
.anhead{display:flex;align-items:center;gap:9px;width:100%;background:none;border:0;
padding:8px 0;text-align:left;color:var(--ink-70);font:400 12px/1.4 var(--sans)}
.anhead b{color:var(--ink);font-weight:600}
.anhead .anim{color:var(--ink-45);font-family:var(--mono);font-size:11.5px}
.anhead i{margin-left:auto;font-style:normal;color:var(--ink-45);font-size:10px}
.anhead:hover b{color:var(--ink)}
.anbody{padding:0 0 10px}
.anbody p{margin:0 0 5px;font-size:12.5px;color:var(--ink-70);max-width:62ch}
.anbody .andim{color:var(--ink-45);font-family:var(--mono);font-size:11px}
.anfix{margin:6px 0;padding:5px 9px;border:1px solid var(--hair);border-radius:3px;
background:var(--wash);font:400 11.5px/1.4 var(--mono);color:var(--ink-70);
display:inline-block}
.anacts{display:flex;gap:7px;margin-top:6px}
.anno.pulse{animation:anpulse 1.2s ease-out}
@keyframes anpulse{0%,100%{background:transparent}30%{background:var(--wash)}}
@media (max-width:1100px){
.loghead,.lrow,.logfoot{grid-template-columns:22px 56px 66px minmax(0,1fr) 78px 72px 60px;
gap:8px;padding:6px 10px}}
"""

CSS += """
.fopt.zero{opacity:.4}
.fopt input:disabled{cursor:not-allowed}
.fromchip .micro{letter-spacing:.09em}
.fromchip b{font-weight:500}
.fromchip .lnk{margin-left:auto}
"""

CSS += """
.fopt.zero{opacity:.4}
.fopt input:disabled{cursor:not-allowed}
.fromchip .micro{letter-spacing:.09em}
.fromchip b{font-weight:500}
.fromchip .lnk{margin-left:auto}
"""

CSS += """
/* --- session actions: a toolbar, not header metadata -------------------- */
.paneactions{display:flex;align-items:center;gap:8px;margin-bottom:10px}
.paneactions .pa-ctx{font:400 11.5px/1 var(--mono);color:var(--ink-45)}
.paneactions .btn{height:30px}
.actico{width:13px;height:13px;flex-shrink:0}
@media (max-width:1100px){
.paneactions{flex-wrap:wrap}
.paneactions .pa-ctx{width:100%}}
"""

CSS += """
/* ==================================================== policy: two bands -- */
.healthband{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;
margin-bottom:14px}
.hb{background:var(--surface);border:1px solid var(--hair);border-radius:4px;
padding:12px 14px;display:flex;flex-direction:column;gap:3px;min-width:0}
.hb .k{font:500 10px/1.3 var(--mono);letter-spacing:.09em;text-transform:uppercase;
color:var(--ink-45)}
.hb .v{font:700 24px/1.1 var(--sans);letter-spacing:-.02em;color:var(--ink)}
.hb .s{font:400 11px/1.4 var(--mono);color:var(--ink-45)}
.hb.bad .v{color:var(--bad)}
.hb .lnk{align-self:flex-start;font:400 11px/1.4 var(--mono);margin-top:2px}

/* --- rule table --------------------------------------------------------- */
.modes3{display:inline-flex;border:1px solid var(--hair);border-radius:3px;
overflow:hidden}
.mseg{background:none;border:0;border-right:1px solid var(--hair);padding:4px 8px;
color:var(--ink-45);font:500 9.5px/1 var(--mono);letter-spacing:.07em;
text-transform:uppercase}
.mseg:last-child{border-right:0}
.mseg:hover:not([disabled]){background:var(--wash);color:var(--ink)}
.mseg.on{background:var(--wash);color:var(--ink)}
.mseg[disabled]{opacity:.34;cursor:not-allowed}
td .bar{display:inline-block;width:52px;margin-left:7px;vertical-align:middle}
td .bar.cold{opacity:.3;outline:1px dashed var(--hair);outline-offset:1px}
.reconcile{padding:9px 2px 14px;font:400 11.5px/1.4 var(--mono);color:var(--ink-45);
border-top:1px solid var(--hair);margin-bottom:14px}

/* --- what a block returns ---------------------------------------------- */
.blockcase{display:none}
.blockcase.on{display:block}
.whatnext{margin-top:12px;padding-top:11px;border-top:1px solid var(--hair)}
.wn{font:400 12px/1.6 var(--mono);margin:4px 0 8px}
.wn.ok{color:var(--ok)}
.wn.bad{color:var(--bad)}
.wn b{color:var(--ink);font-weight:500}

/* --- gate log ----------------------------------------------------------- */
.glrow.allowrow{display:none}
.gatelog-all .glrow.allowrow{display:table-row}
.glrow[data-block]{cursor:pointer}
.glrow.sel td{background:var(--wash)}
td .ok{color:var(--ok)}
td .bad{color:var(--bad)}
.kpi.s-ok .v{color:var(--ok)}
"""

# ------------------------------------------------ Behaviour screen (v1.0)
CSS += """
/* Findings band: the verdicts, above the description. */
.band{display:flex;flex-direction:column;gap:14px;margin:0 0 22px}
.band .insight{margin:0}

/* Variant table. Every numeric cell is nowrap + tabular; a grouped number
   that breaks across two lines reads as a different number. */
.vtable{font-size:12px}
.vtable td,.vtable th{vertical-align:top}
.vtable .num,.vtable td.r,.vtable .obar,.vtable .omix{
white-space:nowrap;font-variant-numeric:tabular-nums}
.vtable .tri{margin-top:4px}
.vtable td.sigs{max-width:190px}
.vtable td.sigs .tag{margin:0 4px 3px 0;font-size:10px;padding:1px 6px}
.vtable td.pathcell{min-width:260px;max-width:420px}
.vtable .delta{display:block;font:400 10px/1.4 var(--mono);color:var(--ink-45)}
.vtable .delta.up{color:var(--warn)}
.vtable tr.t-forbidden td:first-child{box-shadow:inset 2px 0 0 var(--bad)}
.vtable tr.t-expected td:first-child{box-shadow:inset 2px 0 0 var(--ok)}
.vtable tr.t-watching td:first-child{box-shadow:inset 2px 0 0 var(--warn)}
.prog{margin-left:auto;color:var(--ink-45)}
.tfoot{margin:10px 2px 0;font-size:11px;line-height:1.6;color:var(--ink-45);
display:flex;flex-direction:column;gap:3px}

/* Path chips are controls, not decoration. */
.chip.step{background:none;cursor:pointer;font:400 11px/1.5 var(--mono);
color:var(--ink-70);border:1px solid var(--hair);border-radius:3px;padding:1px 5px;
margin:1px 0;white-space:nowrap}
.chip.step:hover{color:var(--ink);border-color:var(--ink-45)}
.chip.step:focus-visible{outline:2px solid var(--cream);outline-offset:1px}
.chip .rep{font-style:normal;color:var(--warn);margin-left:3px}
.chip.more{background:none;cursor:pointer;color:var(--ink-45);
border:1px dashed var(--hair);border-radius:3px;padding:1px 5px;
font:400 11px/1.5 var(--mono)}
.pathcell.open .chip.folded{display:inline-block}
.pathcell.open .arrow.folded{display:inline}
.chip.folded,.arrow.folded{display:none}
.pathcell.open .chip.more{display:none}

/* Outcome mix: a 4px bar that never carries meaning alone. */
.obar{display:block;height:4px;width:76px;border-radius:2px;overflow:hidden;
background:var(--wash);margin:3px 0 4px}
.obar>i{display:inline-block;height:4px;vertical-align:top}
.obar>i.ok{height:4px;background:var(--ink-45)}
.obar>i.warn{height:4px;background:var(--warn)}
.obar>i.bad{height:4px;background:var(--bad)}
.obar>i.plain{height:4px;background:var(--hair)}
.omix{display:block;font:400 10px/1.4 var(--mono);color:var(--ink-45)}

.rowacts{display:flex;flex-direction:column;gap:4px;align-items:stretch}
.rowacts .btn{white-space:nowrap;font-size:11px;padding:3px 8px}

@media (max-width:700px){
  /* §10 — below this the screen is read-only: a verdict is a decision, and a
     decision taken by mistake on a phone is worse than one deferred. */
  .rowmenu>.btn{pointer-events:none;opacity:.45}
  .rowmenu>ul{display:none!important}
  .rowacts::after{content:"Change enforcement on desktop";
  font:400 10px/1.3 var(--mono);color:var(--ink-45);text-align:right;max-width:96px}
  .vtable td.sigs{max-width:none}
  /* The map is unreadable at this width; the table is the same data. */
  .pm .pm-canvas,.pm .pm-key,.pm [data-pmexpand],.pm [data-table="pm-table"]{
  display:none}
  .pm #pm-table{display:block}
}
"""

# ------------------------------- process map: legend, pinning, drop CTA
CSS += """
/* §5.4 — one line under the header, so nothing on the map is unexplained. */
.pm-key{display:flex;flex-wrap:wrap;gap:16px;padding:8px 16px;
border-bottom:1px solid var(--hair);font:400 11px/1.5 var(--sans);
color:var(--ink-45)}
.pm-key span{display:inline-flex;align-items:center;gap:6px}
.pm-key i{flex-shrink:0;display:inline-block}
.pm-key .sw-modal{width:16px;height:2px;background:var(--cream)}
.pm-key .sw-pip{width:7px;height:7px;border-radius:50%;background:var(--bad)}
.pm-key .sw-pin{width:16px;height:0;border-top:2px dashed var(--ink-45)}
.pm-key .sw-mix{width:16px;height:4px;border-radius:2px;
background:linear-gradient(90deg,var(--ink-45) 0 55%,var(--warn) 55% 75%,
var(--bad) 75% 100%)}

/* §5.1 — never let the user do the subtraction. */
.pm-short{padding:7px 16px;border-bottom:1px solid var(--hair);
font:400 11.5px/1.4 var(--mono);color:var(--ink-45)}
.pm-short .lnk{margin-left:2px}
.pm-pinned{color:var(--ink-70)}

/* §5.2 — kept below threshold because a finding needs it. */
.pm-edge.e-pinned .line{stroke-dasharray:5 4}

/* §5.3 — the sink can act. */
.pm-cta{cursor:pointer}
.pm-cta rect{fill:none;stroke:var(--ink-45);stroke-width:1;rx:3}
.pm-cta text{font:500 10px/1 var(--mono);fill:var(--ink-70);
letter-spacing:.03em;text-transform:uppercase}
.pm-cta:hover rect{stroke:var(--cream)}
.pm-cta:hover text{fill:var(--cream)}
.pm-cta:focus-visible rect{stroke:var(--cream);stroke-width:1.5}
"""

# --------------------------------------- nav badges: open findings only
CSS += """
/* §7 — one meaning, and the hue is the highest open severity behind it.
   Border and text carry the status; nothing fills behind the number. */
.nav .n{border:1px solid transparent;border-radius:3px;padding:1px 5px;
min-width:18px;text-align:center}
.nav .n.h-dim{color:var(--ink-45)}
.nav .n.h-warn{color:var(--warn);border-color:var(--warn-b)}
.nav .n.h-bad{color:var(--bad);border-color:var(--bad-b)}
"""

# ------------------------------------------------ variant table sort (§4.5)
CSS += """
.vsort{display:inline-flex;align-items:center;gap:6px;margin-left:auto;
font:400 11px/1 var(--mono);color:var(--ink-45);text-transform:uppercase;
letter-spacing:.06em}
.vsort select{background:var(--surface);color:var(--ink-70);
border:1px solid var(--hair);border-radius:3px;padding:3px 6px;
font:400 11px/1.3 var(--mono)}
.vsort select:focus-visible{outline:2px solid var(--cream);outline-offset:1px}
.prog{margin-left:0}
"""

# ----------------------------------------------- variant row actions (§4.1)
CSS += """
.rowacts{display:flex;flex-direction:column;gap:5px;align-items:flex-end}
.rowacts>.btn{white-space:nowrap;font-size:11px;padding:3px 8px}
/* The table scrolls horizontally, which clips any absolutely-positioned
   popup. The verdict menu expands in place instead, so nothing a reader
   opens can be cut off by a container they cannot see. */
.rowmenu>ul{position:static;bottom:auto;min-width:0;margin-top:4px;
padding:3px;text-align:left}
.rowmenu li button{padding:5px 8px;font:400 11.5px/1.2 var(--sans);
white-space:nowrap}
.rowmenu>.btn{font-size:11px;padding:3px 8px}
"""
