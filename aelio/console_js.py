"""Console behaviour. Keyboard-complete, and the block guard lives here too."""

JS = r"""
(function(){
'use strict';

/* ------------------------------------------------------------------ nav */
function show(screen){
  document.querySelectorAll('.nav').forEach(function(b){
    b.classList.toggle('on', b.dataset.screen===screen);
    b.setAttribute('aria-current', b.dataset.screen===screen ? 'page':'false');});
  document.querySelectorAll('.screen').forEach(function(s){
    s.classList.toggle('on', s.id==='s-'+screen);});
  window.scrollTo(0,0);
}
document.querySelectorAll('.nav').forEach(function(b){
  b.addEventListener('click', function(){ show(b.dataset.screen); });});
document.querySelectorAll('[data-goto]').forEach(function(b){
  b.addEventListener('click', function(){
    var t = b.dataset.goto, f = b.dataset.filter;
    if(f){
      PROMISED = b.dataset.count ? parseInt(b.dataset.count, 10) : null;
      var origin = document.querySelector('.screen.on'), oy = window.scrollY;
      window.__aelioBack = function(){
        if(origin) show(origin.id.replace(/^s-/, ''));
        window.scrollTo(0, oy);
      };
      applyFilter(f, b.dataset.from || '');
    }
    show(t);});});

/* --------------------------------------------------------------- drawer */
var scrim = document.getElementById('scrim');
var openDrawer = null, lastFocus = null;

function trap(e){
  if(!openDrawer) return;
  if(e.key === 'Escape'){ e.preventDefault(); closeDrawer(); return; }
  if(e.key !== 'Tab') return;
  var f = openDrawer.querySelectorAll(
    'button:not([disabled]),textarea,input,[href],select,[tabindex]:not([tabindex="-1"])');
  if(!f.length) return;
  var first = f[0], last = f[f.length-1];
  if(e.shiftKey && document.activeElement === first){ e.preventDefault(); last.focus(); }
  else if(!e.shiftKey && document.activeElement === last){ e.preventDefault(); first.focus(); }
}
function closeDrawer(){
  if(!openDrawer) return;
  openDrawer.classList.remove('open');
  openDrawer.setAttribute('aria-hidden','true');
  scrim.classList.remove('open');
  document.removeEventListener('keydown', trap, true);
  openDrawer = null;
  if(lastFocus){ lastFocus.focus(); lastFocus = null; }
}
function open(id, opener){
  var d = document.getElementById(id);
  if(!d) return;
  closeDrawer();
  lastFocus = opener || document.activeElement;
  openDrawer = d;
  d.classList.add('open');
  d.setAttribute('aria-hidden','false');
  scrim.classList.add('open');
  document.addEventListener('keydown', trap, true);
  var f = d.querySelector('button:not([disabled]),textarea');
  if(f) f.focus();
}
document.querySelectorAll('[data-preview]').forEach(function(b){
  b.addEventListener('click', function(){ open('dr-'+b.dataset.preview, b); });
  /* Some openers are SVG groups, which get no free keyboard activation. */
  if(b.tagName.toLowerCase() !== 'button')
    b.addEventListener('keydown', function(ev){
      if(ev.key === 'Enter' || ev.key === ' '){
        ev.preventDefault(); open('dr-'+b.dataset.preview, b); }});});
document.querySelectorAll('[data-close]').forEach(function(b){
  b.addEventListener('click', closeDrawer);});
if(scrim) scrim.addEventListener('click', closeDrawer);

/* ------------------------------------------- mode selector + block guard */
document.querySelectorAll('.modes').forEach(function(group){
  var note = group.parentNode.querySelector('.gatenote');
  var ack  = note ? note.querySelector('input[type=checkbox]') : null;
  var drawer = group.closest('.drawer');
  group.querySelectorAll('button').forEach(function(b){
    b.addEventListener('click', function(){
      var wantsBlock = b.dataset.mode === 'block';
      var allowed = group.dataset.canBlock === '1' || (ack && ack.checked);
      if(wantsBlock && !allowed){
        if(note) note.classList.add('show');
        if(ack) ack.focus();
        return;                       /* never silently jump to block */
      }
      group.querySelectorAll('button').forEach(function(x){
        x.classList.toggle('on', x===b);});
      group.dataset.mode = b.dataset.mode;
      if(note && !wantsBlock) note.classList.remove('show');
      if(drawer) syncApply(drawer);
    });});
  if(ack) ack.addEventListener('change', function(){
    group.querySelectorAll('button[data-mode=block]').forEach(function(x){
      x.disabled = !ack.checked && group.dataset.canBlock !== '1';});});
});

/* the apply command always reflects the selected mode and the edited YAML */
function syncApply(drawer){
  var group = drawer.querySelector('.modes');
  var mode = group ? (group.dataset.mode || 'observe') : 'observe';
  var out = drawer.querySelector('[data-applycmd]');
  if(!out) return;
  out.textContent = out.dataset.applycmd.replace('__MODE__', mode);
}
document.querySelectorAll('.drawer').forEach(syncApply);

/* ----------------------------------------------------------------- copy */
function flash(btn, msg){
  var old = btn.textContent;
  btn.textContent = msg;
  setTimeout(function(){ btn.textContent = old; }, 1400);
}
document.querySelectorAll('[data-copy]').forEach(function(b){
  b.addEventListener('click', function(){
    var sel = b.dataset.copyFrom;
    var text = sel ? (document.querySelector(sel)||{}).value ||
                     (document.querySelector(sel)||{}).textContent || ''
                   : b.dataset.copy;
    if(navigator.clipboard) navigator.clipboard.writeText(text).then(
      function(){ flash(b,'Copied'); }, function(){ flash(b,'Press ⌘C'); });
    else flash(b,'Press ⌘C');
  });});

/* -------------------------------------------------------- dismiss menus */
document.querySelectorAll('.menu>button').forEach(function(b){
  b.addEventListener('click', function(e){
    e.stopPropagation();
    var m = b.parentNode, was = m.classList.contains('open');
    document.querySelectorAll('.menu').forEach(function(x){x.classList.remove('open');});
    m.classList.toggle('open', !was);
    b.setAttribute('aria-expanded', String(!was));
  });});
document.addEventListener('click', function(){
  document.querySelectorAll('.menu').forEach(function(m){m.classList.remove('open');});});

/* ------------------------------------------------------- session filter */
/* Faceted: OR within a dimension, AND across dimensions — so "abandoned OR
   escalated" and "tool = issue_refund" narrow together the way a product
   owner expects. Numeric bounds are real comparisons, not bands. */
var FACETS = new Map();      /* dim -> Set(token) */
var BOUNDS = {};             /* key -> {min, max} */
var FQUERY = '';
var FSOURCE = '';            /* the insight that linked here, for the chip label */

function dimOf(t){ var i = t.indexOf(':'); return i < 0 ? t : t.slice(0, i); }
function valOf(t){ var i = t.indexOf(':'); return i < 0 ? t : t.slice(i + 1); }

function facetAdd(token){
  var d = dimOf(token) === token ? '__link__' : dimOf(token);
  if(!FACETS.has(d)) FACETS.set(d, new Set());
  FACETS.get(d).add(token);
}
function facetDrop(dim, token){
  var set = FACETS.get(dim);
  if(!set) return;
  if(token) set.delete(token); else set.clear();
  if(!set.size) FACETS.delete(dim);
}
function activeCount(){
  var n = FQUERY ? 1 : 0;
  FACETS.forEach(function(set){ n += set.size; });
  Object.keys(BOUNDS).forEach(function(k){
    if(BOUNDS[k] && (BOUNDS[k].min !== null || BOUNDS[k].max !== null)) n++; });
  return n + (FSOURCE ? 1 : 0);
}

var UNIT = {cost: '$', tokens: '', ms: 'ms'};
function boundLabel(k){
  var b = BOUNDS[k] || {};
  var u = UNIT[k] || '';
  if(b.min !== null && b.max !== null) return u + b.min + '–' + u + b.max;
  if(b.min !== null) return '≥ ' + u + b.min;
  return '≤ ' + u + b.max;
}

function renderChips(shown, total){
  var strip = document.getElementById('fchips');
  var clear = document.getElementById('fclear');
  if(!strip) return;
  var chips = '';
  if(FSOURCE){
    chips += '<span class="fchip src">from: ' + FSOURCE
          +  '<button data-drop-src aria-label="Remove source filter">&times;</button></span>';
  }
  FACETS.forEach(function(set, dim){
    set.forEach(function(token){
      chips += '<span class="fchip"><i>' + dim + '</i>' + valOf(token)
            +  '<button data-drop-dim="' + dim + '" data-drop-token="' + token
            +  '" aria-label="Remove ' + valOf(token) + ' filter">&times;</button></span>';
    });
  });
  Object.keys(BOUNDS).forEach(function(k){
    var b = BOUNDS[k];
    if(!b || (b.min === null && b.max === null)) return;
    chips += '<span class="fchip"><i>' + k + '</i>' + boundLabel(k)
          +  '<button data-drop-range="' + k + '" aria-label="Remove ' + k
          +  ' range">&times;</button></span>';
  });
  if(FQUERY){
    chips += '<span class="fchip"><i>find</i>' + FQUERY
          +  '<button data-drop-q aria-label="Clear search">&times;</button></span>';
  }
  strip.innerHTML = chips
    + '<span class="fcount">' + shown + ' of ' + total + ' sessions</span>';
  strip.hidden = activeCount() === 0;
  if(clear) clear.hidden = activeCount() === 0;

  strip.querySelectorAll('[data-drop-dim]').forEach(function(b){
    b.addEventListener('click', function(){
      facetDrop(b.dataset.dropDim, b.dataset.dropToken);
      syncBoxes(); runFilter(); }); });
  strip.querySelectorAll('[data-drop-range]').forEach(function(b){
    b.addEventListener('click', function(){
      var k = b.dataset.dropRange;
      BOUNDS[k] = {min: null, max: null};
      document.querySelectorAll('[data-key="' + k + '"]').forEach(function(i){
        i.value = ''; });
      runFilter(); }); });
  var q = strip.querySelector('[data-drop-q]');
  if(q) q.addEventListener('click', function(){
    FQUERY = ''; var f = document.getElementById('fsearch');
    if(f) f.value = ''; runFilter(); });
  var sc = strip.querySelector('[data-drop-src]');
  if(sc) sc.addEventListener('click', function(){
    FSOURCE = ''; facetDrop('__link__'); syncBoxes(); runFilter(); });
}

/* keep the checkboxes and the per-facet counters agreeing with the state */
function syncBoxes(){
  document.querySelectorAll('.fpop input[type=checkbox]').forEach(function(cb){
    var set = FACETS.get(cb.dataset.dim);
    cb.checked = !!(set && set.has(cb.value));
  });
  document.querySelectorAll('.facet').forEach(function(f){
    var set = FACETS.get(f.dataset.facet);
    var n = f.querySelector('.fn');
    var btn = f.querySelector('.fbtn');
    if(n){ n.textContent = set ? set.size : ''; n.hidden = !set || !set.size; }
    if(btn) btn.classList.toggle('on', !!(set && set.size));
  });
}

function inBounds(b, raw){
  if(!b || (b.min === null && b.max === null)) return true;
  if(raw === '' || raw === undefined) return false;   /* unknown cannot satisfy a bound */
  var v = parseFloat(raw);
  if(isNaN(v)) return false;
  if(b.min !== null && v < b.min) return false;
  if(b.max !== null && v > b.max) return false;
  return true;
}

function runFilter(){
  var btns = document.querySelectorAll('.sbtn');
  var shown = 0;
  btns.forEach(function(b){
    var tags = (b.dataset.tags || '').split(' ');
    var ok = true;
    FACETS.forEach(function(set){                 /* AND across dimensions */
      var hit = false;
      set.forEach(function(token){                /* OR within one */
        if(tags.indexOf(token) >= 0) hit = true; });
      if(!hit) ok = false;
    });
    if(ok) ok = inBounds(BOUNDS.cost, b.dataset.cost)
             && inBounds(BOUNDS.tokens, b.dataset.tokens)
             && inBounds(BOUNDS.ms, b.dataset.ms);
    if(ok && FQUERY) ok = (b.dataset.search || '').indexOf(FQUERY.toLowerCase()) >= 0;
    b.hidden = !ok;
    if(ok) shown++;
  });
  renderChips(shown, btns.length);
  recount();
  var cur = document.querySelector('.sbtn.on');
  if(!cur || cur.hidden){
    var first = Array.prototype.filter.call(btns, function(b){ return !b.hidden; })[0];
    if(first) first.click();
  }
  var empty = document.getElementById('fempty');
  if(empty) empty.hidden = shown !== 0;
}

/* §7.1 — every option counts itself against the filters *other* than its own
   dimension, which is what makes a facet list a map rather than a guess. */
function recount(){
  var rows = [].slice.call(document.querySelectorAll('.sbtn')).map(function(b){
    return {tags: (b.dataset.tags || '').split(' '), el: b}; });
  document.querySelectorAll('.fpop input[type=checkbox]').forEach(function(cb){
    var dim = cb.dataset.dim, n = 0;
    rows.forEach(function(r){
      var ok = true;
      FACETS.forEach(function(set, d){
        if(d === dim) return;                 /* ignore this facet's own picks */
        var hit = false;
        set.forEach(function(t){ if(r.tags.indexOf(t) >= 0) hit = true; });
        if(!hit) ok = false;
      });
      if(ok) ok = inBounds(BOUNDS.cost, r.el.dataset.cost)
               && inBounds(BOUNDS.tokens, r.el.dataset.tokens)
               && inBounds(BOUNDS.ms, r.el.dataset.ms);
      if(ok && FQUERY) ok = (r.el.dataset.search || '').indexOf(FQUERY) >= 0;
      if(ok && r.tags.indexOf(cb.value) >= 0) n++;
    });
    var out = cb.parentNode.querySelector('b');
    if(out) out.textContent = n;
    cb.disabled = (n === 0 && !cb.checked);
    cb.parentNode.classList.toggle('zero', cb.disabled);
  });
}

/* §7.2 — the arriving chip states what the source promised and what arrived */
var PROMISED = null;
function showFromChip(label, promised, actual){
  var box = document.getElementById('fromchip');
  if(!box) return;
  if(!label){ box.hidden = true; box.innerHTML = ''; return; }
  var mismatch = (promised !== null && promised !== actual);
  box.innerHTML = '<span class="micro">from</span><b>' + label + '</b>'
    + (promised === null ? '<span>' + actual + ' sessions</span>'
       : mismatch
         ? '<span class="mis">promised ' + promised + ' &middot; showing '
           + actual + ' &#9888;</span>'
         : '<span>' + actual + ' sessions</span>')
    + '<button class="lnk" data-back>&larr; back to finding</button>';
  box.hidden = false;
  var back = box.querySelector('[data-back]');
  if(back) back.addEventListener('click', function(){
    if(window.__aelioBack) window.__aelioBack(); });
}

/* incoming links from insights and the process map */
function applyFilter(token, label){
  if(!token){ FACETS.clear(); BOUNDS = {}; FQUERY = ''; FSOURCE = ''; }
  else { facetAdd(token); FSOURCE = label || ''; }
  syncBoxes(); runFilter();
  showFromChip(FSOURCE, PROMISED,
               document.querySelectorAll('.sbtn:not([hidden])').length);
}

/* --- facet popovers ----------------------------------------------------- */
document.querySelectorAll('.facet').forEach(function(f){
  var btn = f.querySelector('.fbtn'), pop = f.querySelector('.fpop');
  btn.addEventListener('click', function(e){
    e.stopPropagation();
    var open = !pop.hidden;
    document.querySelectorAll('.fpop').forEach(function(p){ p.hidden = true; });
    document.querySelectorAll('.fbtn').forEach(function(b){
      b.setAttribute('aria-expanded', 'false'); });
    pop.hidden = open;
    btn.setAttribute('aria-expanded', String(!open));
  });
  pop.addEventListener('click', function(e){ e.stopPropagation(); });
  pop.querySelectorAll('input[type=checkbox]').forEach(function(cb){
    cb.addEventListener('change', function(){
      if(cb.checked) facetAdd(cb.value);
      else facetDrop(cb.dataset.dim, cb.value);
      syncBoxes(); runFilter();
    });
  });
  var all = pop.querySelector('[data-all]'), none = pop.querySelector('[data-none]');
  if(all) all.addEventListener('click', function(){
    pop.querySelectorAll('input[type=checkbox]').forEach(function(cb){
      facetAdd(cb.value); });
    syncBoxes(); runFilter(); });
  if(none) none.addEventListener('click', function(){
    facetDrop(f.dataset.facet); syncBoxes(); runFilter(); });
});
document.addEventListener('click', function(){
  document.querySelectorAll('.fpop').forEach(function(p){ p.hidden = true; });
  document.querySelectorAll('.fbtn').forEach(function(b){
    b.setAttribute('aria-expanded', 'false'); }); });
document.addEventListener('keydown', function(e){
  if(e.key === 'Escape')
    document.querySelectorAll('.fpop').forEach(function(p){ p.hidden = true; }); });

/* --- numeric bounds ----------------------------------------------------- */
document.querySelectorAll('[data-key]').forEach(function(inp){
  inp.addEventListener('input', function(){
    var k = inp.dataset.key;
    BOUNDS[k] = BOUNDS[k] || {min: null, max: null};
    var v = inp.value === '' ? null : parseFloat(inp.value);
    BOUNDS[k][inp.dataset.bound] = (v === null || isNaN(v)) ? null : v;
    runFilter();
  });
});

var fsearch = document.getElementById('fsearch');
if(fsearch) fsearch.addEventListener('input', function(){
  FQUERY = fsearch.value.trim().toLowerCase(); runFilter(); });
var fclear = document.getElementById('fclear');
if(fclear) fclear.addEventListener('click', function(){
  FACETS.clear(); BOUNDS = {}; FQUERY = ''; FSOURCE = '';
  document.querySelectorAll('.fpop input[type=checkbox]').forEach(function(cb){
    cb.checked = false; });
  document.querySelectorAll('[data-key]').forEach(function(i){ i.value = ''; });
  if(fsearch) fsearch.value = '';
  syncBoxes(); runFilter();
});

document.querySelectorAll('.sbtn').forEach(function(b){
  b.addEventListener('click', function(){
    document.querySelectorAll('.sbtn').forEach(function(x){
      x.classList.toggle('on', x===b);});
    document.querySelectorAll('.spane').forEach(function(p){
      p.classList.toggle('on', p.id==='sp-'+b.dataset.s);});});});

/* --------------------------------------------------- chart view-as-table */
document.querySelectorAll('[data-table]').forEach(function(b){
  var shown = b.textContent;            /* whatever this view is called here */
  b.addEventListener('click', function(){
    var t = document.getElementById(b.dataset.table);
    if(!t) return;
    var on = t.classList.toggle('on');
    b.textContent = on ? 'Hide' : shown;
    b.setAttribute('aria-expanded', String(on));});});

/* ------------------------------------------------ collapsed path middles */
document.querySelectorAll('[data-expand]').forEach(function(b){
  b.addEventListener('click', function(){
    var cell = b.closest('.pathcell');
    if(cell) cell.classList.add('open');});});

/* ------------------------------------------------- dimension switchers  */
document.querySelectorAll('[data-dim]').forEach(function(b){
  b.addEventListener('click', function(){
    var g = b.closest('[data-dimgroup]');
    g.querySelectorAll('[data-dim]').forEach(function(x){
      x.classList.toggle('on', x===b);});
    g.parentNode.querySelectorAll('[data-dimpanel]').forEach(function(p){
      p.style.display = p.dataset.dimpanel === b.dataset.dim ? '' : 'none';});});});

/* ---------------------------------------------------------- the mark ---*/
(function(){
 var still = window.matchMedia &&
   window.matchMedia('(prefers-reduced-motion:reduce)').matches;
 var marks = [].slice.call(document.querySelectorAll('canvas.mark')).map(function(cv){
  var size = parseInt(cv.dataset.size,10)||28;
  var dpr = Math.min(window.devicePixelRatio||1, 2);
  cv.style.width=size+'px'; cv.style.height=size+'px';
  cv.width=size*dpr; cv.height=size*dpr;
  var ctx=cv.getContext('2d'); ctx.setTransform(dpr,0,0,dpr,0,0);
  function rand(a,b){return a+Math.random()*(b-a);}
  var dots=[], n=Math.max(180, Math.round(size*7));
  for(var i=0;i<n;i++){
   var tight=Math.random()<0.65;
   var orbit=tight?Math.pow(Math.random(),3)*0.10:Math.pow(Math.random(),1.8)*0.20;
   dots.push({angle:Math.random()*Math.PI*2, localAngle:Math.random()*Math.PI*2,
    localSpeed:rand(0.0045,0.0135)*(Math.random()<0.5?-1:1), baseOrbit:orbit, orbit:orbit,
    r:tight?rand(0.32,0.7):rand(0.42,1.05), grey:Math.random()<0.45,
    alpha:rand(0.5,1.0),
    twinkle:rand(0.5,1.5), phase:Math.random()*Math.PI*2});}
  return {cv:cv, ctx:ctx, size:size, dots:dots, rgb:'255,255,255'};});
 if(!marks.length) return;
 function reink(){ marks.forEach(function(m){
  var c = getComputedStyle(m.cv).color.match(/\d+/g);
  if(c) m.rgb = c.slice(0,3).join(','); }); }
 reink();
 window.__aelioReink = function(){ reink(); if(still) draw(0); };
 function draw(t){
  marks.forEach(function(m){
   var s=m.size, cx=s/2, cy=s/2, ring=s*0.33, ctx=m.ctx;
   ctx.clearRect(0,0,s,s);
   for(var i=0;i<m.dots.length;i++){
    var d=m.dots[i];
    if(!still) d.localAngle += d.localSpeed;
    d.orbit += (d.baseOrbit-d.orbit)*0.06;
    var ca=Math.cos(d.angle), sa=Math.sin(d.angle);
    var ax=cx+ca*ring, ay=cy+sa*ring, rad=Math.cos(d.localAngle)*ring*d.orbit;
    var z=Math.sin(d.localAngle), depth=0.55+0.45*(z*0.5+0.5);
    var a=d.alpha*depth*(0.75+0.25*Math.sin(t*0.001*d.twinkle+d.phase));
    ctx.beginPath(); ctx.arc(ax+ca*rad, ay+sa*rad, d.r*depth, 0, Math.PI*2);
    ctx.fillStyle='rgba('+m.rgb+','+(d.grey?a*0.55:a).toFixed(3)+')';
    ctx.fill();}});
  if(!still) requestAnimationFrame(draw);}
 if(still) draw(0); else requestAnimationFrame(draw);
})();
})();
"""

JS += r"""
/* ------------------------------------------------------------- theme ---- */
(function(){
 var root = document.documentElement;
 var sw = document.getElementById('themesw');
 if(!sw) return;
 var opts = [].slice.call(sw.querySelectorAll('[data-set-theme]'));
 function sync(){
   var cur = root.getAttribute('data-theme') === 'light' ? 'light' : 'dark';
   opts.forEach(function(b){
     b.setAttribute('aria-pressed', String(b.dataset.setTheme === cur)); });
   /* the particle mark inks from currentColor, so it has to be redrawn */
   if(window.__aelioReink) window.__aelioReink();
 }
 opts.forEach(function(b){
   b.addEventListener('click', function(){
     root.setAttribute('data-theme', b.dataset.setTheme);
     try{ localStorage.setItem('aelio-theme', b.dataset.setTheme); }catch(e){}
     sync();
   });
 });
 sync();
})();
"""

JS += r"""
/* ---------------------------------------------- sessions: annotations --- */
(function(){
 document.querySelectorAll('.anhead').forEach(function(h){
   h.addEventListener('click', function(){
     var body = h.parentNode.querySelector('.anbody');
     if(!body) return;
     var open = !body.hidden;
     body.hidden = open;
     h.setAttribute('aria-expanded', String(!open));
   });
 });
 /* the findings summary jumps to a bracket and pulses it */
 document.querySelectorAll('[data-jump]').forEach(function(b){
   b.addEventListener('click', function(){
     var el = document.getElementById(b.dataset.jump);
     if(!el) return;
     el.scrollIntoView({block:'center', behavior:'smooth'});
     var body = el.querySelector('.anbody'), head = el.querySelector('.anhead');
     if(body && body.hidden && head) head.click();
     el.classList.remove('pulse');
     void el.offsetWidth;
     el.classList.add('pulse');
   });
 });
 /* sort the rail without re-rendering it */
 var sort = document.getElementById('ssort');
 if(sort) sort.addEventListener('change', function(){
   var list = document.querySelector('.slist');
   if(!list) return;
   var rows = [].slice.call(list.querySelectorAll('.sbtn'));
   var k = sort.value;
   function num(b, key){ var v = parseFloat(b.dataset[key]); return isNaN(v) ? -1 : v; }
   rows.sort(function(a, b){
     if(k === 'tokens')   return num(b,'tokens') - num(a,'tokens');
     if(k === 'duration') return num(b,'ms') - num(a,'ms');
     if(k === 'signals')  return num(b,'signals') - num(a,'signals');
     if(k === 'recency')  return 0;
     return num(b,'cost') - num(a,'cost');
   });
   rows.forEach(function(r){ list.insertBefore(r, list.querySelector('#fempty')); });
 });
})();
"""

JS += r"""
/* ------------------------------------------------------------- policy --- */
(function(){
 /* the block-payload panel follows the selected gate-log row */
 document.querySelectorAll('.glrow[data-block]').forEach(function(row){
   row.addEventListener('click', function(){
     document.querySelectorAll('.glrow').forEach(function(r){
       r.classList.remove('sel'); });
     row.classList.add('sel');
     document.querySelectorAll('.blockcase').forEach(function(b){
       b.classList.toggle('on', b.id === 'bp-' + row.dataset.block); });
     var panel = document.getElementById('blockpanel');
     if(panel) panel.scrollIntoView({block:'nearest', behavior:'smooth'});
   });
 });
 /* the allow rows are hidden by default; one toggle reveals the audit trail */
 document.querySelectorAll('[data-showall]').forEach(function(b){
   b.addEventListener('click', function(){
     var t = document.getElementById(b.dataset.showall);
     if(!t) return;
     var on = t.classList.toggle('gatelog-all');
     b.textContent = on ? 'blocks and warns only'
                        : b.textContent.replace(/^blocks.*$/, 'show all');
   });
 });
 document.querySelectorAll('[data-scroll]').forEach(function(b){
   b.addEventListener('click', function(){
     var el = document.getElementById(b.dataset.scroll);
     if(el) el.scrollIntoView({block:'start', behavior:'smooth'});
   });
 });
})();
"""

JS += r"""
/* ------------------------------------------------------- rail collapse -- */
(function(){
 var btn = document.getElementById('railcollapse');
 var app = document.querySelector('.app');
 if(!btn || !app) return;
 var KEY = 'aelio-rail';
 function sync(min){
   app.classList.toggle('railmin', min);
   btn.setAttribute('aria-label', min ? 'Expand navigation' : 'Collapse navigation');
   btn.setAttribute('aria-expanded', String(!min));
   if(window.__aelioReink) window.__aelioReink();
 }
 var saved = null;
 try{ saved = localStorage.getItem(KEY); }catch(e){}
 sync(saved === 'min');
 btn.addEventListener('click', function(){
   var min = !app.classList.contains('railmin');
   try{ localStorage.setItem(KEY, min ? 'min' : 'full'); }catch(e){}
   sync(min);
 });
})();
"""

# ------------------------------------------------ variant table sort (§4.5)
JS += """
(function(){
var card = document.getElementById('vcard');
if(!card) return;
var sel  = card.querySelector('.vsort select');
var body = card.querySelector('.vtable tbody');
var disc = card.querySelector('.vdisc');
var meta = card.querySelector('.vsort-data');
var TEXT = meta ? JSON.parse(meta.textContent) : {};
var KEY  = 'aelio.variant-sort';

function apply(k){
  var rows = Array.prototype.slice.call(body.querySelectorAll('tr'));
  rows.sort(function(a,b){
    /* `watching` stays pinned whatever the sort: it is the list a returning
       reviewer came back for, and burying it defeats the point. */
    var pa = +a.dataset.pin, pb = +b.dataset.pin;
    if(pa !== pb) return pa - pb;
    return (+b.dataset['k'+k[0].toUpperCase()+k.slice(1)] || 0)
         - (+a.dataset['k'+k[0].toUpperCase()+k.slice(1)] || 0);
  });
  rows.forEach(function(r){ body.appendChild(r); });
  if(disc && TEXT[k]) disc.textContent = TEXT[k];
}

try{
  var saved = localStorage.getItem(KEY);
  if(saved && TEXT[saved]){ sel.value = saved; apply(saved); }
}catch(e){}

sel.addEventListener('change', function(){
  apply(sel.value);
  try{ localStorage.setItem(KEY, sel.value); }catch(e){}
});
})();
"""
