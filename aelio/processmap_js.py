"""Process map behaviour: hover, pin, trace, zoom, coverage, keyboard."""

PM_JS = r"""
(function(){
'use strict';
var root = document.getElementById('pm');
if(!root) return;
var svg   = root.querySelector('.pm-svg');
var zoomG = root.querySelector('.pm-zoom');
var tip   = root.querySelector('.pm-tip');
var raw   = root.querySelector('.pm-data');
var D     = raw ? JSON.parse(raw.textContent) : {tips:{nodes:{},edges:{}},dims:{},cov:{}};
var TIPS  = D.tips || {nodes:{},edges:{}};
var COLD  = !!(TIPS.cold);
var pinned = null, activeGid = null;

/* ------------------------------------------------------------ formatting */
function money(v){ if(v===null||v===undefined) return 'unknown';
  return Math.abs(v)<1 ? '$'+v.toFixed(4) : '$'+v.toFixed(2); }
function thin(n){ return String(Math.round(n)).replace(/\B(?=(\d{3})+(?!\d))/g,' '); }
function pc(v){ return (v===null||v===undefined) ? null : (v*100).toFixed(1)+'%'; }
function dur(ms){ if(ms===null||ms===undefined) return 'unknown';
  if(ms<0.1) return '<0.1ms'; if(ms<10) return ms.toFixed(1)+'ms';
  if(ms<1000) return Math.round(ms)+'ms'; return (ms/1000).toFixed(1)+'s'; }
function row(a,b){ return '<div class="tr"><span>'+a+'</span><b>'+b+'</b></div>'; }
function esc(s){ return String(s).replace(/[&<>"]/g, function(c){
  return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]; }); }

/* --------------------------------------------------------------- tooltips */
function nodeTip(id){
  var d = TIPS.nodes[id]; if(!d) return '';
  var h = '<h4>'+esc(d.t)+'</h4><hr>';
  h += row(d.n+' of '+(TIPS.meta.total_cases||d.n)+' cases',
           pc(d.share)||'—');
  h += row(money(d.spend)+' attributed', pc(d.spend_share)||'—');
  h += row(thin(d.med_tok)+' median tokens', 'p95 '+thin(d.p95_tok));
  if(d.med_ms!==null&&d.med_ms!==undefined)
    h += row(dur(d.med_ms)+' median', 'p95 '+dur(d.p95_ms));
  if(d.loops) h += row('repeats consecutively', d.loops+' cases');
  if(!d.bal) h += row('<span class="bad">unbalanced flow</span>',
                      d.inflow+' in / '+d.outflow+' out');
  if(d['in'].length || d['out'].length){
    h += '<hr>';
    d['in'].forEach(function(p,i){
      h += row(i?'':'<span class="k">IN</span>', esc(p[0])+' <b>'+p[1]+'</b>'); });
    d['out'].forEach(function(p,i){
      h += row(i?'':'<span class="k">OUT</span>', esc(p[0])+' <b>'+p[1]+'</b>'); });
  }
  h += '<hr>';
  var mix = d.mix||{}, parts = [];
  ['resolved','escalated','abandoned','blocked'].forEach(function(k){
    if(mix[k]) parts.push(mix[k]+' '+k); });
  if(parts.length) h += row('<span class="k">OUTCOME</span>', parts.join(' · '));
  if(d.findings.length)
    h += row('<span class="k">FINDINGS</span>', esc(d.findings.join(' · ')));
  if(d.rules.length)
    h += row('<span class="k">RULES</span>', esc(d.rules.join(' · ')));
  h += '<hr><div class="tacts">'
     + '<button class="btn" data-goto="sessions" data-filter="activity:'+esc(id)+'">'
     + 'View '+d.n+' sessions →</button>'
     + '<button class="btn ghost" data-copy="aelio apply --insight manual --target '
     + esc(id)+' --mode observe">Add rule here →</button></div>';
  return h;
}

function edgeTip(id){
  var d = TIPS.edges[id]; if(!d) return '';
  if(d.self) return '<h4>'+esc(d.s)+' ↺</h4><hr>'
    + row('repeats consecutively', d.n+' cases')
    + '<hr><div class="tacts"><button class="btn" data-goto="sessions" '
    + 'data-filter="has-loop">View sessions →</button></div>';
  var h = '<h4>'+esc(d.s)+' → '+esc(d.t)+'</h4><hr>';
  h += row(d.n+' cases', pc(d.all)||'—');
  if(!COLD){
    h += row('of everything leaving '+esc(d.s), '<b>'+pc(d.sout)+'</b>');
    h += row('of everything entering '+esc(d.t), '<b>'+pc(d.tin)+'</b>');
  }
  h += '<hr>';
  /* Reaching an end state costs nothing to decide, so there is no spend to
     attribute here. That is not the same as unknown, and must not read as it. */
  if(d.spend!==null && d.spend!==undefined)
    h += row(money(d.spend)+' on this transition', thin(d.med_tok)+' med tok');
  else if(!d.drop && d.t!=='end')
    h += row('spend', 'unknown');
  if(d.gap!==null&&d.gap!==undefined) h += row('median gap', dur(d.gap));
  if(d.variants.length) h += row('<span class="k">APPEARS IN</span>',
                                 esc(d.variants.join(' · ')));
  if(d.rules.length) h += row('<span class="k">RULES</span>',
    esc(d.rules.join(' · ')) + (d.viol ? ' <span class="bad">'+d.viol
      +' violations ⚠</span>' : ''));
  h += '<hr><div class="tacts">'
     + '<button class="btn" data-goto="sessions" data-filter="edge:'+esc(id)+'">'
     + 'View '+d.n+' sessions →</button>'
     + '<button class="btn ghost" data-copy="aelio apply --insight manual --target '
     + esc(d.src_id)+'->'+esc(d.tgt_id)+' --mode observe">Forbid this transition '
     + '→</button></div>';
  return h;
}

function placeTip(evtTarget){
  /* Anchored to the card, not the canvas: the canvas clips its own overflow
     so a tall tooltip would lose its last rows. */
  var cr = root.getBoundingClientRect();
  var br = evtTarget.getBoundingClientRect();
  tip.hidden = false;
  var w = tip.offsetWidth, h = tip.offsetHeight;
  var left = br.right - cr.left + 12;
  if(left + w > cr.width - 8) left = br.left - cr.left - w - 12;
  if(left < 8) left = 8;
  var top = br.top - cr.top;
  if(top + h > cr.height - 8) top = Math.max(8, cr.height - h - 8);
  tip.style.left = left+'px'; tip.style.top = top+'px';
}

/* --------------------------------------------------------- highlighting */
function clearHL(){
  root.classList.remove('hov');
  root.querySelectorAll('.on,.adj,.dim').forEach(function(el){
    el.classList.remove('on','adj','dim'); });
  tip.hidden = true;
}

function step(){ return root.querySelector('.pm-step-wrap[style*="display: "], '
  + '.pm-step-wrap:not([style*="none"])'); }

function highlightNode(id, trace){
  var g = step(); if(!g) return;
  var keep = {}; keep[id] = 1;
  var edges = [];
  g.querySelectorAll('.pm-edge').forEach(function(e){
    var s = e.dataset.src, t = e.dataset.tgt;
    if(s===id || t===id || (e.classList.contains('e-self') &&
        e.dataset.id.indexOf(id+'~self')===0)){
      edges.push(e); keep[s]=1; keep[t]=1; }
  });
  if(trace){
    /* walk both directions to the ends of every path through this node */
    var frontier=[id], seen={}; seen[id]=1;
    while(frontier.length){
      var cur = frontier.pop();
      g.querySelectorAll('.pm-edge').forEach(function(e){
        if(e.dataset.src===cur && !seen[e.dataset.tgt]){
          seen[e.dataset.tgt]=1; frontier.push(e.dataset.tgt); edges.push(e); }
        if(e.dataset.tgt===cur && !seen[e.dataset.src]){
          seen[e.dataset.src]=1; frontier.push(e.dataset.src); edges.push(e); }
      });
    }
    keep = seen; keep[id]=1;
  }
  root.classList.add('hov');
  g.querySelectorAll('.pm-node').forEach(function(n){
    if(n.dataset.id===id) n.classList.add('on');
    else if(keep[n.dataset.id]) n.classList.add('adj');
    else n.classList.add('dim'); });
  g.querySelectorAll('.pm-edge').forEach(function(e){
    if(edges.indexOf(e)>=0) e.classList.add('adj'); else e.classList.add('dim'); });
}

function highlightEdge(id){
  var g = step(); if(!g) return;
  var el = g.querySelector('.pm-edge[data-id="'+CSS.escape(id)+'"]');
  if(!el) return;
  var s = el.dataset.src, t = el.dataset.tgt;
  root.classList.add('hov');
  g.querySelectorAll('.pm-node').forEach(function(n){
    if(n.dataset.id===s||n.dataset.id===t) n.classList.add('adj');
    else n.classList.add('dim'); });
  g.querySelectorAll('.pm-edge').forEach(function(e){
    if(e===el) e.classList.add('on'); else e.classList.add('dim'); });
}

function show(el, kind, trace){
  clearHL();
  var id = el.dataset.id;
  if(kind==='node'){ highlightNode(id, trace); tip.innerHTML = nodeTip(id); }
  else { highlightEdge(id); tip.innerHTML = edgeTip(id); }
  placeTip(el);
}

/* ------------------------------------------------------------- listeners */
function bind(){
  root.querySelectorAll('.pm-node,.pm-edge').forEach(function(el){
    var kind = el.classList.contains('pm-node') ? 'node' : 'edge';
    el.addEventListener('mouseenter', function(ev){
      if(pinned) return; show(el, kind, ev.shiftKey); });
    el.addEventListener('focus', function(){ if(!pinned) show(el, kind, false); });
    el.addEventListener('mouseleave', function(){ if(!pinned) clearHL(); });
    el.addEventListener('blur', function(){ if(!pinned) clearHL(); });
    el.addEventListener('click', function(ev){
      ev.stopPropagation();
      if(pinned===el){ pinned=null; clearHL(); return; }
      pinned = el; show(el, kind, ev.shiftKey); root.classList.add('pinned'); });
    el.addEventListener('keydown', function(ev){
      if(ev.key==='Enter'||ev.key===' '){ ev.preventDefault(); el.click(); } });
  });
}
bind();

document.addEventListener('keydown', function(ev){
  if(ev.key==='Escape' && pinned){ pinned=null; root.classList.remove('pinned');
    clearHL(); }
});
var canvas = root.querySelector('.pm-canvas');
canvas.addEventListener('click', function(ev){
  if(ev.target===canvas||ev.target===svg||ev.target===zoomG){
    pinned=null; root.classList.remove('pinned'); clearHL(); } });

/* ------------------------------------------------------------ view box */
var view = {x:0,y:0,w:0,h:0}, base = {w:0,h:0};
function activeDims(){
  var g = step();
  var gid = g ? g.dataset.gid : null;
  var d = gid && D.dims[gid];
  return d ? {w:d[0], h:d[1]} : {w:1000, h:400};
}
function fit(){
  /* The canvas keeps the height CSS gives it (which the Expand control
     changes); the viewBox is fitted inside it. Setting the height from the
     drawing's aspect here would override both. */
  var d = activeDims();
  var pad = Math.max(12, d.w * 0.01);
  base = {w: d.w + pad * 2, h: d.h + pad * 2};
  view = {x: -pad, y: -pad, w: base.w, h: base.h};
  /* Follow the drawing's aspect within generous bounds, so a wide, short map
     is not surrounded by dead space — and so Expand still means something. */
  var cw = svg.parentNode.clientWidth || 1000;
  var want = cw * (base.h / Math.max(base.w, 1)) + 48;
  var big = root.classList.contains('expanded');
  var lo = big ? 520 : 380, hi = big ? 1100 : 620;
  svg.style.height = Math.round(Math.max(lo, Math.min(hi, big ? want * 1.6 : want)))
    + 'px';
  apply();
}
var ZMIN = 0.4, ZMAX = 2.5;
function zoomNow(){ return base.w / view.w; }

function apply(){
  svg.setAttribute('viewBox', view.x.toFixed(1)+' '+view.y.toFixed(1)+' '
    + view.w.toFixed(1)+' '+view.h.toFixed(1));
  var z = zoomNow();
  root.classList.toggle('z-far', z < 0.7);
  root.classList.toggle('z-near', z > 1.6);
  var lvl = root.querySelector('.pm-level');
  if(lvl) lvl.textContent = Math.round(z*100)+'%';
  var zi = root.querySelector('[data-pmzoom="in"]');
  var zo = root.querySelector('[data-pmzoom="out"]');
  if(zi) zi.disabled = z >= ZMAX - 1e-6;
  if(zo) zo.disabled = z <= ZMIN + 1e-6;
  /* No coordinate readout: it is debug output, and the zoom percentage
     already sits on the reset button where a user would look for it. */
  paintMini();
}

/* --- minimap: a scaled clone of the live step, plus the viewport rect ---- */
var mini    = root.querySelector('.pm-minimap');
var miniSvg = root.querySelector('.pm-mini-svg');
var miniView = root.querySelector('.pm-mini-view');
var miniFor = null;
function buildMini(){
  var g = step(); if(!g || !miniSvg) return;
  var gid = g.dataset.gid;
  if(miniFor === gid) return;
  miniFor = gid;
  /* Match the drawing's aspect, or the map collapses to a sliver in the box. */
  var mw = 132, mh = Math.max(46, Math.min(104, Math.round(mw * base.h / base.w)));
  mini.style.width = mw + 'px';
  mini.style.height = mh + 'px';
  miniSvg.setAttribute('viewBox', '0 0 '+base.w+' '+base.h);
  miniSvg.innerHTML = '';
  var clone = g.cloneNode(true);
  clone.removeAttribute('style');
  clone.querySelectorAll('.hit,.elabel,text').forEach(function(el){ el.remove(); });
  clone.querySelectorAll('[id]').forEach(function(el){ el.removeAttribute('id'); });
  miniSvg.appendChild(clone);
}
function paintMini(){
  if(!miniView || !miniSvg) return;
  buildMini();
  var box = miniSvg.getBoundingClientRect();
  var host = miniSvg.parentNode.getBoundingClientRect();
  if(!base.w || !base.h) return;
  /* the mini svg letterboxes with `meet`, so mirror that mapping exactly */
  var sc = Math.min(box.width / base.w, box.height / base.h);
  var ox = (box.width - base.w * sc) / 2 + (box.left - host.left);
  var oy = (box.height - base.h * sc) / 2 + (box.top - host.top);
  miniView.style.left   = (ox + view.x * sc) + 'px';
  miniView.style.top    = (oy + view.y * sc) + 'px';
  miniView.style.width  = Math.max(4, view.w * sc) + 'px';
  miniView.style.height = Math.max(4, view.h * sc) + 'px';
}
fit();

svg.addEventListener('wheel', function(ev){
  ev.preventDefault();
  var f = ev.deltaY > 0 ? 1.12 : 1/1.12;
  var z = base.w / (view.w * f);
  if(z < 0.4 || z > 2.5) return;
  var r = svg.getBoundingClientRect();
  var px = (ev.clientX - r.left) / r.width, py = (ev.clientY - r.top) / r.height;
  var nx = view.x + view.w * px * (1 - f), ny = view.y + view.h * py * (1 - f);
  view = {x:nx, y:ny, w:view.w*f, h:view.h*f};
  apply();
}, {passive:false});

var drag = null;
svg.addEventListener('pointerdown', function(ev){
  if(ev.target.closest('.pm-node,.pm-edge')) return;
  drag = {x:ev.clientX, y:ev.clientY, vx:view.x, vy:view.y};
  svg.setPointerCapture(ev.pointerId); svg.classList.add('grabbing'); });
svg.addEventListener('pointermove', function(ev){
  if(!drag) return;
  var r = svg.getBoundingClientRect();
  view.x = drag.vx - (ev.clientX-drag.x) * (view.w/r.width);
  view.y = drag.vy - (ev.clientY-drag.y) * (view.h/r.height);
  apply(); });
['pointerup','pointercancel'].forEach(function(t){
  svg.addEventListener(t, function(){ drag=null; svg.classList.remove('grabbing'); }); });
svg.addEventListener('dblclick', fit);
root.querySelectorAll('[data-pmfit]').forEach(function(b){
  b.addEventListener('click', fit); });

/* --- zoom buttons, anchored on the canvas centre ------------------------ */
function zoomBy(f){
  var z = zoomNow() / f;
  if(z < ZMIN) f = zoomNow() / ZMIN;
  if(z > ZMAX) f = zoomNow() / ZMAX;
  var cx = view.x + view.w/2, cy = view.y + view.h/2;
  view.w *= f; view.h *= f;
  view.x = cx - view.w/2; view.y = cy - view.h/2;
  apply();
}
root.querySelectorAll('[data-pmzoom]').forEach(function(b){
  b.addEventListener('click', function(){
    var k = b.dataset.pmzoom;
    if(k === 'in') zoomBy(1/1.25);
    else if(k === 'out') zoomBy(1.25);
    else {                                   /* reset to a true 1:1 */
      var cx = view.x + view.w/2, cy = view.y + view.h/2;
      view.w = base.w; view.h = base.h;
      view.x = cx - view.w/2; view.y = cy - view.h/2;
      apply();
    }
  });
});

/* --- expand the canvas -------------------------------------------------- */
var expBtn = root.querySelector('[data-pmexpand]');
if(expBtn) expBtn.addEventListener('click', function(){
  var on = root.classList.toggle('expanded');
  expBtn.textContent = on ? 'Collapse' : 'Expand';
  expBtn.setAttribute('aria-pressed', String(on));
  fit();          /* the canvas width is unchanged, so no reflow wait is needed */
});

/* --- drag the minimap to pan -------------------------------------------- */
if(mini){
  var mdrag = false;
  function jump(ev){
    var box = miniSvg.getBoundingClientRect();
    var sc = Math.min(box.width / base.w, box.height / base.h);
    var ox = box.left + (box.width - base.w * sc) / 2;
    var oy = box.top + (box.height - base.h * sc) / 2;
    view.x = (ev.clientX - ox) / sc - view.w / 2;
    view.y = (ev.clientY - oy) / sc - view.h / 2;
    apply();
  }
  mini.addEventListener('pointerdown', function(ev){
    mdrag = true; mini.setPointerCapture(ev.pointerId); jump(ev); });
  mini.addEventListener('pointermove', function(ev){ if(mdrag) jump(ev); });
  ['pointerup','pointercancel'].forEach(function(t){
    mini.addEventListener(t, function(){ mdrag = false; }); });
}

/* --- keyboard navigation ------------------------------------------------ */
root.querySelector('.pm-canvas').setAttribute('tabindex', '0');
root.querySelector('.pm-canvas').addEventListener('keydown', function(ev){
  var pan = view.w * 0.12;
  if(ev.key === '+' || ev.key === '='){ zoomBy(1/1.25); }
  else if(ev.key === '-' || ev.key === '_'){ zoomBy(1.25); }
  else if(ev.key === '0'){ fit(); }
  else if(ev.key === '1'){ view.w = base.w; view.h = base.h; apply(); }
  else if(ev.key === 'ArrowLeft'){ view.x -= pan; apply(); }
  else if(ev.key === 'ArrowRight'){ view.x += pan; apply(); }
  else if(ev.key === 'ArrowUp'){ view.y -= pan * 0.6; apply(); }
  else if(ev.key === 'ArrowDown'){ view.y += pan * 0.6; apply(); }
  else return;
  ev.preventDefault();
});

/* ------------------------------------------------------------- coverage */
var slider = root.querySelector('.pm-cov input');
if(slider) slider.addEventListener('input', function(){
  var pctv = D.steps[+slider.value];
  var gid = D.cov[pctv] || D.cov[String(pctv)];
  root.querySelectorAll('.pm-step-wrap').forEach(function(g){
    g.style.display = (g.dataset.gid===gid) ? '' : 'none'; });
  var wrap = root.querySelector('.pm-step-wrap[data-gid="'+gid+'"]');
  /* Every count in the header comes from the server-side coverage meta for
     this step. Recounting drawn elements in the browser is how a header
     starts disagreeing with the picture it describes. */
  var meta = (D.covmeta||{})[pctv] || (D.covmeta||{})[String(pctv)] || {};
  var all = D.edges_total || 0;
  var shown = meta.shown != null ? meta.shown
    : (wrap ? wrap.querySelectorAll('.pm-edge:not(.e-self)').length : 0);
  root.querySelector('.pm-covout').innerHTML = 'covering <b>'+pctv+'%</b> of cases';
  root.querySelector('.pm-shown').textContent = shown+' of '+all+' edges shown';
  slider.setAttribute('aria-valuetext',
    pctv+'% coverage, '+shown+' of '+all+' edges shown');
  var hid = root.querySelector('.pm-hidden');
  if(hid) hid.textContent = (all-shown)+' below threshold';
  var pinTxt = root.querySelector('.pm-pinned');
  if(pinTxt) pinTxt.textContent = (meta.pinned||0)+' pinned by findings';
  var short = root.querySelector('.pm-short');
  if(short){
    var hc = meta.hidden_cases||0;
    short.hidden = !hc;
    var lead = short.firstChild;
    if(lead) lead.textContent = hc + (hc===1 ? ' case leaves' : ' cases leave')
      + ' through hidden edges ';
  }
  pinned=null; clearHL(); bind(); miniFor=null; fit();
});

/* `show all` jumps the slider to full coverage rather than making the reader
   hunt for the control that would explain the gap. */
root.querySelectorAll('[data-pmcov]').forEach(function(b){
  b.addEventListener('click', function(){
    if(!slider) return;
    var want = D.steps.indexOf(+b.dataset.pmcov);
    slider.value = want < 0 ? D.steps.length-1 : want;
    slider.dispatchEvent(new Event('input'));});});

/* ------------------------------------------------------------- colour by */
root.querySelectorAll('[data-pmcolor]').forEach(function(b){
  b.addEventListener('click', function(){
    root.querySelectorAll('[data-pmcolor]').forEach(function(x){
      x.classList.toggle('on', x===b); });
    root.dataset.color = b.dataset.pmcolor;
    paint();
  });
});
function paint(){
  var mode = root.dataset.color || 'frequency';
  var g = step(); if(!g) return;
  var vals = {};
  Object.keys(TIPS.nodes).forEach(function(id){
    var d = TIPS.nodes[id];
    vals[id] = mode==='spend' ? (d.spend||0)
             : mode==='failure' ? (d.fail||0)
             : mode==='duration' ? (d.med_ms||0) : d.n;
  });
  var max = Math.max.apply(null, Object.keys(vals).map(function(k){return vals[k];}).concat([1]));
  g.querySelectorAll('.pm-node').forEach(function(n){
    var v = vals[n.dataset.id]||0, box = n.querySelector('.box'),
        acc = n.querySelector('.accent');
    if(!box) return;
    if(mode==='failure'){
      box.style.strokeOpacity = '';
      if(acc) acc.style.fill = v>0.15 ? 'var(--bad)' : v>0.05 ? 'var(--warn)'
                                                             : 'var(--ink-45)';
      if(acc) acc.style.opacity = v>0.05 ? 1 : 0.25;
    } else {
      box.style.strokeOpacity = (0.2 + 0.8*(v/max)).toFixed(2);
      if(acc){ acc.style.fill='var(--ink)'; acc.style.opacity=(0.15+0.85*(v/max)).toFixed(2); }
    }
  });
}
paint();
})();
"""
