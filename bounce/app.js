/* Bounce or Bust .com - draws everything from ../data/bounce/market.json and news.json. */
(function () {
  'use strict';

  var $ = function (s, r) { return (r || document).querySelector(s); };
  var NS = 'http://www.w3.org/2000/svg';
  var ERAS = ['dotcom', 'gfc', 'now'];                 // draw order: today on top
  var ERA_NEWS = { dotcom: '2000', gfc: '2008', now: '2026' };
  var NEWS_ERA = { '2000': 'dotcom', '2008': 'gfc', '2026': 'now' };
  var COLOR = { now: 'var(--s-now)', dotcom: 'var(--s-dot)', gfc: 'var(--s-gfc)' };
  var ERA_LONG = { dotcom: 'Dot-com 2000', gfc: '2008 crisis', now: 'AI 2026' };
  var COLS = [['2000', 'Dot-com, 2000–02'], ['2008', '2008 crisis, 2007–09'], ['2026', 'AI 2026, now']];
  var MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  var OUTCOMES = [
    { k: 'rally_first', name: 'Rally first, then a bigger crash', tag: 'the 2000 path',
      desc: 'A 10%+ rally starts before the index breaks −15%. It fails, and the index ends 20%+ below its top.' },
    { k: 'fall_first', name: 'Deeper drop, relief rally, then a bigger crash', tag: 'the 2008 path',
      desc: 'The index breaks −15% first, then rallies 10%+, then falls to a much lower low (20%+ below its top).' },
    { k: 'straight_down', name: 'Bear market with no tradable rally first', tag: 'like 1987 and 2020',
      desc: 'It falls 20%+ without a failed 10% rally on the way to the low.' },
    { k: 'correction', name: 'Just a correction', tag: 'the usual outcome',
      desc: 'It never closes 20% below its top, and later makes new highs.' }
  ];
  var CHAT = [
    ['sys', '*** Now talking in #bagholders'],
    ['dotcom_dan', 'nasdaq down 37%. buying opportunity of a lifetime'],
    ['y2k_survivor', 'fed is done hiking. soft landing baby'],
    ['sock_puppet', 'we just bought a super bowl ad'],
    ['sys', '*** Topic: it is different this time'],
    ['bear_intern', 'the worst is behind us'],
    ['subprime_steve', 'housing never goes down nationally'],
    ['lehman_temp', 'all good here. see you monday'],
    ['sys', '*** 18 years later'],
    ['gpu_rich', 'huang is back, nvda only goes up'],
    ['pc_lender', 'our loans are marked fine. we mark them ourselves'],
    ['neocloud_ceo', 'funding closes next quarter, promise'],
    ['oldtimer', 'heard all of this in 2000. and in 2008'],
    ['root', 'ok who wants to hold the bag']
  ];

  var st = {
    sym: 'SPY', range: '60', analogs: false, show: { dotcom: true, gfc: true, now: true },
    era: 'dotcom', sample: 'all', cat: '', hl: null, cursor: null
  };
  var M = null, NEWS = null;
  var pinEls = {};

  // ---------- helpers ----------
  function svg(tag, attrs, parent) {
    var e = document.createElementNS(NS, tag);
    if (attrs) for (var k in attrs) if (attrs[k] != null) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }
  function stxt(parent, attrs, text) { var t = svg('text', attrs, parent); t.textContent = text; return t; }
  function h(tag, attrs) {
    var e = document.createElement(tag);
    if (attrs) for (var k in attrs) {
      var v = attrs[k];
      if (v == null || v === false) continue;
      if (k === 'class') e.className = v;
      else if (k.slice(0, 2) === 'on') e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v === true ? '' : v);
    }
    for (var i = 2; i < arguments.length; i++) add(e, arguments[i]);
    return e;
  }
  function add(e, c) {
    if (c == null || c === false) return;
    if (Array.isArray(c)) { c.forEach(function (x) { add(e, x); }); return; }
    e.appendChild(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  function fd(iso, style) {
    var p = iso.split('-').map(Number);
    if (style === 'short') return MON[p[1] - 1] + ' ' + p[2] + ' ’' + String(p[0]).slice(2);
    if (style === 'md') return MON[p[1] - 1] + ' ' + p[2];
    if (style === 'my') return MON[p[1] - 1] + ' ' + p[0];
    return MON[p[1] - 1] + ' ' + p[2] + ', ' + p[0];
  }
  function pct(v, d, plus) {
    if (v == null || isNaN(v)) return '–';
    d = d == null ? 1 : d;
    var s = Math.abs(v * 100).toFixed(d);
    if (Number(s) === 0) return s + '%';
    return (v < 0 ? '−' : (plus === false ? '' : '+')) + s + '%';
  }
  function num(v, d) {
    if (v == null || isNaN(v)) return '–';
    d = d == null ? 2 : d;
    return v.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  function niceStep(range, target) {
    var raw = range / target, p = Math.pow(10, Math.floor(Math.log10(raw))), f = raw / p;
    return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * p;
  }
  function wilson(k, n) {
    if (!n) return [0, 0];
    var z = 1.96, p = k / n, d = 1 + z * z / n, c = p + z * z / (2 * n);
    var r = z * Math.sqrt(p * (1 - p) / n + z * z / (4 * n * n));
    return [Math.max(0, (c - r) / d), Math.min(1, (c + r) / d)];
  }
  function pathD(pts, X, Y, yi) {
    var d = '';
    for (var i = 0; i < pts.length; i++) d += (i ? 'L' : 'M') + X(pts[i][0]).toFixed(1) + ',' + Y(pts[i][yi]).toFixed(1);
    return d;
  }
  function sessionOf(era, iso) {
    var pts = era.points;
    if (iso < pts[0][3] || iso > pts[pts.length - 1][3]) return null;
    var lo = 0, hi = pts.length - 1;
    while (lo < hi) { var mid = (lo + hi) >> 1; if (pts[mid][3] >= iso) hi = mid; else lo = mid + 1; }
    return pts[lo][0];
  }
  function keyLine(color) { return h('span', { class: 'key', style: 'background:' + color }); }
  function tileBy(sym) { return (M.tiles || []).filter(function (t) { return t.sym === sym; })[0]; }
  function tilePx(t, v) {
    if (!t) return '–';
    v = v == null ? t.last : v;
    if (t.sym === '^VIX') return num(v, 1);
    return '$' + num(v, 2);
  }
  // Push labels apart vertically where their x ranges overlap. Each item: {x, w, y}; sets .ly.
  // Items marked fixed (end dots) never move; the others steer around them.
  function dodge(items, gap, top, bottom) {
    var hitX = function (a, b) { return a.x < b.x + b.w && a.x + a.w > b.x; };
    var fixed = items.filter(function (l) { l.ly = l.y; return l.fixed; });
    var list = items.filter(function (l) { return !l.fixed; }).sort(function (a, b) { return a.y - b.y; });
    var near = gap - 0.01;   // tolerance: q.ly + gap - q.ly can come back as 14.999…
    list.forEach(function (l, i) {
      l.ly = Math.max(top, l.y);
      var others = fixed.concat(list.slice(0, i));
      for (var pass = 0, moved = true; moved && pass < 50; pass++) {
        moved = false;
        for (var j = 0; j < others.length; j++) {
          var q = others[j];
          if (hitX(l, q) && Math.abs(l.ly - q.ly) < near) { l.ly = q.ly + gap; moved = true; }
        }
      }
    });
    // anything pushed past the bottom pulls its neighbours up with it
    for (var i = list.length - 1; i >= 0; i--) {
      var l = list[i];
      if (l.ly > bottom) l.ly = bottom;
      for (var j = i + 1; j < list.length; j++) {
        var q = list[j];
        if (hitX(l, q) && q.ly - l.ly < near) l.ly = q.ly - gap;
      }
    }
    return list;
  }
  // Touch: a tap shows the tooltip and it stays until the next tap elsewhere (see init).
  var hovers = {};
  function bindHover(key, hit, move, off) {
    hovers[key] = { hit: hit, off: off };
    hit.addEventListener('pointermove', move);
    hit.addEventListener('pointerdown', move);
    hit.addEventListener('pointerleave', function (ev) { if (ev.pointerType !== 'touch') off(); });
  }

  // ---------- tooltip ----------
  var tip = $('#tip');
  function showTip(nodes, x, y) {
    tip.textContent = '';
    nodes.forEach(function (n) { tip.appendChild(n); });
    tip.hidden = false;
    var r = tip.getBoundingClientRect();
    var L = x + 16, T = y + 16;
    if (L + r.width > window.innerWidth - 8) L = x - r.width - 16;
    if (T + r.height > window.innerHeight - 8) T = y - r.height - 16;
    tip.style.left = Math.max(4, L) + 'px';
    tip.style.top = Math.max(4, T) + 'px';
  }
  function hideTip() { tip.hidden = true; }
  function tipRow(color, value, label) {
    return h('div', { class: 'r' }, keyLine(color), h('b', null, value), h('span', null, label));
  }

  // ---------- overlay chart ----------
  function overlayX() {
    var eras = M.overlay[st.sym], nowS = eras.now.sessions;
    var shown = ERAS.filter(function (e) { return st.show[e]; });
    if (st.range === '60') return Math.max(60, nowS + 6);
    if (st.range === '250') return Math.max(250, nowS + 6);
    return Math.max.apply(null, [nowS + 6].concat(shown.map(function (e) { return eras[e].sessions; })));
  }

  function drawOverlay() {
    var box = $('#ov-chart');
    var eras = M.overlay[st.sym];
    var W = Math.max(320, box.clientWidth);
    var H = Math.round(Math.max(290, Math.min(440, W * 0.56)));
    var mg = { l: 52, r: 66, t: 16, b: 46 };
    var xmax = overlayX();
    var series = ERAS.filter(function (e) { return st.show[e]; }).map(function (id) {
      return { id: id, era: eras[id], pts: eras[id].points.filter(function (p) { return p[0] <= xmax; }) };
    });
    var analogs = (st.analogs && st.sym === 'SPY' && M.analogs) ? M.analogs.items.map(function (a) {
      return { a: a, pts: a.path.filter(function (p) { return p[0] <= xmax; }) };
    }) : [];
    var lo = 0, hi = 0;
    series.forEach(function (s) { s.pts.forEach(function (p) { lo = Math.min(lo, p[1]); hi = Math.max(hi, p[1]); }); });
    analogs.forEach(function (s) { s.pts.forEach(function (p) { lo = Math.min(lo, p[1]); hi = Math.max(hi, p[1]); }); });
    var step = niceStep((hi - lo) || 0.1, 6);
    var y0 = Math.floor((lo - step * 0.15) / step) * step, y1 = Math.max(0, Math.ceil(hi / step) * step);
    var pw = W - mg.l - mg.r, ph = H - mg.t - mg.b;
    var X = function (s) { return mg.l + (s / xmax) * pw; };
    var Y = function (v) { return mg.t + (y1 - v) / (y1 - y0) * ph; };

    box.textContent = '';
    var root = svg('svg', { viewBox: '0 0 ' + W + ' ' + H, width: W, height: H, role: 'img', tabindex: 0,
      'aria-label': 'Percent below the top by trading session: ' + series.map(function (s) {
        var last = s.pts[s.pts.length - 1];
        return s.era.label + ' ' + pct(last[1]) + ' at session ' + last[0];
      }).join('; ') + '. Use the left and right arrow keys to read values.' });
    box.appendChild(root);

    var ax = svg('g', { class: 'axis' }, root);
    for (var v = y0; v <= y1 + 1e-9; v += step) {
      var yy = Y(v), zero = Math.abs(v) < 1e-9;
      svg('line', { x1: mg.l, x2: W - mg.r, y1: yy, y2: yy, stroke: zero ? 'var(--axis)' : 'var(--grid)', 'stroke-width': 1 }, ax);
      stxt(ax, { x: mg.l - 8, y: yy + 4, 'text-anchor': 'end' }, zero ? '0%' : pct(v, 0));
    }
    var xs = niceStep(xmax, Math.max(4, Math.min(10, Math.floor(pw / 70))));
    for (var s = 0; s <= xmax; s += xs) stxt(ax, { x: X(s), y: H - mg.b + 18, 'text-anchor': 'middle' }, String(s));
    stxt(ax, { x: mg.l + pw / 2, y: H - 8, 'text-anchor': 'middle', class: 'title' }, 'Trading sessions from the top');

    // lookalikes behind everything
    analogs.forEach(function (a) {
      svg('path', { d: pathD(a.pts, X, Y, 1), fill: 'none', stroke: 'var(--ghost)', 'stroke-width': 1.25, opacity: 0.55, 'stroke-linejoin': 'round' }, root);
    });

    series.forEach(function (s) {
      svg('path', { d: pathD(s.pts, X, Y, 1), fill: 'none', stroke: COLOR[s.id], 'stroke-width': s.id === 'now' ? 2.5 : 2,
        'stroke-linejoin': 'round', 'stroke-linecap': 'round' }, root);
    });

    // event pins (skip the tops: every line starts there)
    var placed = [];
    var collides = function (r) {
      return placed.some(function (q) { return r.x < q.x + q.w && r.x + r.w > q.x && r.y < q.y + q.h && r.y + r.h > q.y; });
    };
    var pinsAll = [];
    series.slice().reverse().forEach(function (s) {
      NEWS.items.forEach(function (it, idx) {
        if (!it.pin || it.era !== ERA_NEWS[s.id]) return;
        var ss = sessionOf(s.era, it.d);
        if (ss == null || ss === 0 || ss > xmax) return;
        var p = s.era.points[ss];
        pinsAll.push({ s: s, it: it, idx: idx, ss: ss, x: X(ss), y: Y(p[1]) });
      });
    });
    pinsAll.forEach(function (p) {
      svg('rect', { x: p.x - 4, y: p.y - 4, width: 8, height: 8, fill: COLOR[p.s.id], stroke: 'var(--navy)', 'stroke-width': 2,
        transform: 'rotate(45 ' + p.x + ' ' + p.y + ')' }, root);
    });

    // end labels (and lookalike years), pushed apart with leader lines where they would overlap
    var labs = series.map(function (s) {
      var e = s.pts[s.pts.length - 1];
      return { s: s, px: X(e[0]), py: Y(e[1]), v: e[1], x: X(e[0]) + 9, w: 52, y: Y(e[1]) };
    }).concat(analogs.map(function (a) {
      var e = a.pts[a.pts.length - 1];
      return e ? { a: a, px: X(e[0]), py: Y(e[1]), x: X(e[0]) + 6, w: 34, y: Y(e[1]) } : null;
    }).filter(Boolean));
    var dotsAt = labs.filter(function (l) { return l.s; }).map(function (l) { return { fixed: true, x: l.px - 6, w: 12, y: l.py }; });
    dodge(labs.concat(dotsAt), 15, mg.t + 4, H - mg.b - 2);
    labs.forEach(function (l) {
      if (l.a) {
        stxt(root, { x: l.x, y: l.ly + 4, class: 'lbl-sm halo' }, l.a.a.peak.slice(0, 4));
        placed.push({ x: l.x, y: l.ly - 8, w: l.w, h: 15 });
        return;
      }
      svg('circle', { cx: l.px, cy: l.py, r: 4.5, fill: COLOR[l.s.id], stroke: 'var(--navy)', 'stroke-width': 2 }, root);
      var lx = l.x;
      if (Math.abs(l.ly - l.py) > 3) {
        svg('line', { x1: l.px + 5, y1: l.py, x2: lx + 2, y2: l.ly, stroke: 'var(--ink-3)', 'stroke-width': 1 }, root);
        lx += 4;
      }
      stxt(root, { x: lx, y: l.ly + 4.5, class: 'endlbl' }, pct(l.v));
      placed.push({ x: lx, y: l.ly - 9, w: 48, h: 16 });
    });

    // pin labels: today's first, then the others, skipping any that would collide.
    // Too narrow for words on a phone: the diamonds stay and a tap shows the story.
    if (st.range !== 'all' && pw >= 480) {
      pinsAll.slice().sort(function (a, b) { return (a.s.id === 'now' ? 0 : 1) - (b.s.id === 'now' ? 0 : 1); }).forEach(function (p) {
        var txt = p.it.pin, w = txt.length * 6 + 4;
        var tries = [[p.x - w / 2, p.y - 20], [p.x - w / 2, p.y + 10], [p.x + 8, p.y - 6], [p.x - w - 8, p.y - 6]];
        for (var k = 0; k < tries.length; k++) {
          var r = { x: tries[k][0], y: tries[k][1], w: w, h: 13 };
          if (r.x < mg.l || r.x + r.w > W - 4 || r.y < 2 || r.y + r.h > H - mg.b) continue;
          if (collides(r)) continue;
          placed.push(r);
          stxt(root, { x: r.x + 2, y: r.y + 10, class: 'pinlbl' }, txt);
          break;
        }
      });
    }

    // crosshair
    var cross = svg('g', { 'pointer-events': 'none', visibility: 'hidden' }, root);
    var vline = svg('line', { y1: mg.t, y2: H - mg.b, stroke: 'var(--ink-2)', 'stroke-width': 1 }, cross);
    var dots = series.map(function (s) { return svg('circle', { r: 5, fill: COLOR[s.id], stroke: 'var(--navy)', 'stroke-width': 2 }, cross); });
    var hit = svg('rect', { x: mg.l, y: mg.t, width: pw, height: ph, fill: 'transparent' }, root);

    function at(si, cx, cy) {
      si = Math.max(0, Math.min(xmax, si));
      st.cursor = si;
      cross.setAttribute('visibility', 'visible');
      vline.setAttribute('x1', X(si)); vline.setAttribute('x2', X(si));
      var rows = [h('div', { class: 'hd' }, 'Session ' + si + ' after the top')];
      series.forEach(function (s, j) {
        var p = s.era.points[si];
        if (!p || si > s.pts[s.pts.length - 1][0]) { dots[j].setAttribute('visibility', 'hidden'); return; }
        dots[j].setAttribute('visibility', 'visible');
        dots[j].setAttribute('cx', X(si)); dots[j].setAttribute('cy', Y(p[1]));
        rows.push(tipRow(COLOR[s.id], pct(p[1]), s.era.label + ' · ' + fd(p[3], 'short')));
      });
      analogs.forEach(function (a) {
        var p = a.a.path[si];
        if (p && si <= a.pts[a.pts.length - 1][0]) rows.push(tipRow('var(--ghost)', pct(p[1]), 'Lookalike from ' + a.a.peak.slice(0, 4)));
      });
      var evs = pinsAll.filter(function (p) { return p.ss === si; });
      if (evs.length) rows.push(h('div', { class: 'ev' }, evs.map(function (p) { return h('div', null, h('b', null, fd(p.it.d, 'short') + ': '), p.it.t); })));
      if (cx == null) {
        var b = root.getBoundingClientRect();
        cx = b.left + X(si) * (b.width / W); cy = b.top + mg.t + 20;
      }
      showTip(rows, cx, cy);
    }
    function off() { cross.setAttribute('visibility', 'hidden'); hideTip(); }
    bindHover('overlay', hit, function (ev) {
      var b = root.getBoundingClientRect();
      var px = (ev.clientX - b.left) * (W / b.width);
      at(Math.round((px - mg.l) / pw * xmax), ev.clientX, ev.clientY);
    }, off);
    root.addEventListener('blur', off);
    root.addEventListener('keydown', function (ev) {
      var c = st.cursor == null ? eras.now.sessions : st.cursor;
      if (ev.key === 'ArrowLeft') c -= ev.shiftKey ? 10 : 1;
      else if (ev.key === 'ArrowRight') c += ev.shiftKey ? 10 : 1;
      else if (ev.key === 'Home') c = 0;
      else if (ev.key === 'End') c = xmax;
      else if (ev.key === 'Escape') { off(); return; }
      else return;
      ev.preventDefault();
      at(c);
    });
    root.addEventListener('focus', function () { at(st.cursor == null ? eras.now.sessions : st.cursor); });
  }

  function drawOverlayChrome() {
    var eras = M.overlay[st.sym], now = eras.now;
    var hero = $('#ov-hero');
    hero.textContent = '';
    add(hero, [
      h('div', { class: 'big' }, pct(now.dd)),
      h('div', { class: 'meta' },
        h('div', null, h('b', null, 'AI 2026 · ' + st.sym + ' $' + num(now.last)), ' · ' + fd(now.lastDate)),
        h('div', { class: 'dim' }, 'Session ' + now.sessions + ' after the ' + fd(now.peakDate, 'md') + ' top ($' + num(now.peak) + ')'),
        h('div', { class: 'dim' }, 'Low ' + pct(now.lowDd) + ' on ' + fd(now.lowDate, 'md') + ' · best bounce since ' + pct(now.bounce) + ' to ' + fd(now.bounceHighDate, 'md')))
    ]);
    var leg = $('#ov-legend');
    leg.textContent = '';
    ['now', 'dotcom', 'gfc'].forEach(function (id) {
      var cb = h('input', { type: 'checkbox', checked: st.show[id] ? true : null, 'aria-label': 'Show ' + eras[id].label });
      cb.checked = st.show[id];
      cb.addEventListener('change', function () {
        st.show[id] = cb.checked;
        if (!ERAS.some(function (e) { return st.show[e]; })) { st.show.now = true; }
        drawOverlay(); drawOverlayChrome();
      });
      var sub = id === 'now' ? 'top ' + fd(eras[id].peakDate, 'short') : 'top ' + fd(eras[id].peakDate, 'short') + ', bottom ' + pct(eras[id].maxDd, 0);
      leg.appendChild(h('label', null, cb, keyLine(COLOR[id]), eras[id].label, h('span', { class: 'fine', style: 'color:var(--ink-3)' }, ' ' + sub)));
    });
    if (st.analogs && st.sym === 'SPY') leg.appendChild(h('span', null, keyLine('var(--ghost)'), ' Lookalikes (S&P 500)'));
    leg.appendChild(h('span', { class: 'note' }, 'Hover or tap the chart, or use ← →'));
    var s47 = Math.min(now.sessions, eras.dotcom.sessions);
    var p0 = eras.dotcom.points[s47], p1 = eras.gfc.points[s47];
    $('#ov-status').textContent = 'At session ' + now.sessions + ': AI 2026 ' + pct(now.dd) + ' · Dot-com ' + pct(p0 && p0[1]) + ' · 2008 ' + pct(p1 && p1[1]) + ' (' + st.sym + ', closing prices)';
    $('#ov-analogs').disabled = st.sym !== 'SPY';
    $('#ov-analogs').parentElement.style.opacity = st.sym === 'SPY' ? 1 : 0.5;
  }

  // ---------- top-to-bottom chart ----------
  function drawEra() {
    var era = M.overlay[st.sym][st.era], id = st.era;
    $('#era-title').textContent = era.label + ' · ' + st.sym;
    var last = era.points[era.points.length - 1];
    var isNow = id === 'now';
    var head = $('#era-head');
    head.textContent = '';
    add(head, [
      h('div', { class: 'price' }, '$' + num(last[2])),
      h('div', { class: 'chg' }, pct(last[1])),
      h('div', { class: 'when' }, fd(era.peakDate, 'short') + ' → ' + fd(last[3], 'short') + ' · ' + (isNow ? 'TODAY' : 'BOTTOM') + ' · ' + era.sessions + ' sessions')
    ]);

    var box = $('#era-chart');
    var W = Math.max(300, box.clientWidth);
    var H = Math.round(Math.max(230, Math.min(330, W * 0.62)));
    var mg = { l: 50, r: 16, t: 22, b: 30 };
    var pts = era.points, n = pts.length - 1;
    var lo = Infinity, hi = -Infinity;
    pts.forEach(function (p) { lo = Math.min(lo, p[2]); hi = Math.max(hi, p[2]); });
    var step = niceStep(hi - lo || 1, 5);
    var y0 = Math.floor((lo - (hi - lo) * 0.04) / step) * step, y1 = Math.ceil((hi + (hi - lo) * 0.02) / step) * step;
    var pw = W - mg.l - mg.r;
    var X = function (s) { return mg.l + (s / Math.max(1, n)) * pw; };
    // every rally band gets its gain label; crowded ones step up a row
    var rlabs = (era.rallies || []).map(function (r) {
      var txt = pct(r.gain, 0), w = txt.length * 7 + 6;
      var cx = Math.max(mg.l + w / 2, Math.min(W - mg.r - w / 2, (X(r.s0) + X(r.s1)) / 2));
      return { r: r, txt: txt, x: cx - w / 2, w: w, row: 0 };
    });
    rlabs.forEach(function (l, i) {
      while (rlabs.slice(0, i).some(function (q) { return q.row === l.row && l.x < q.x + q.w + 4 && l.x + l.w + 4 > q.x; })) l.row++;
    });
    var nrows = rlabs.reduce(function (m, l) { return Math.max(m, l.row + 1); }, 1);
    mg.t = 8 + nrows * 14;
    var ph = H - mg.t - mg.b;
    var Y = function (v) { return mg.t + (y1 - v) / (y1 - y0) * ph; };
    box.textContent = '';
    var root = svg('svg', { viewBox: '0 0 ' + W + ' ' + H, width: W, height: H, role: 'img',
      'aria-label': era.label + ' ' + st.sym + ' from $' + num(era.peak) + ' on ' + fd(era.peakDate) + ' to $' + num(last[2]) + ' on ' + fd(last[3]) + ', ' + pct(last[1]) + '.' });
    box.appendChild(root);
    var ax = svg('g', { class: 'axis' }, root);
    for (var v = y0; v <= y1 + 1e-9; v += step) {
      svg('line', { x1: mg.l, x2: W - mg.r, y1: Y(v), y2: Y(v), stroke: 'var(--grid)', 'stroke-width': 1 }, ax);
      stxt(ax, { x: mg.l - 7, y: Y(v) + 4, 'text-anchor': 'end' }, '$' + num(v, v < 100 ? 1 : 0));
    }
    var mid = pts[Math.round(n / 2)];
    stxt(ax, { x: mg.l, y: H - 8, 'text-anchor': 'start' }, fd(pts[0][3], 'short'));
    if (n > 20) stxt(ax, { x: X(mid[0]), y: H - 8, 'text-anchor': 'middle' }, fd(mid[3], 'short'));
    stxt(ax, { x: W - mg.r, y: H - 8, 'text-anchor': 'end' }, fd(last[3], 'short'));

    rlabs.forEach(function (l) {
      var x0 = X(l.r.s0), x1 = X(l.r.s1);
      svg('rect', { x: x0, y: mg.t, width: Math.max(2, x1 - x0), height: ph, fill: '#ffffff', opacity: 0.08 }, root);
      stxt(root, { x: l.x + l.w / 2, y: mg.t - 6 - l.row * 14, 'text-anchor': 'middle', class: 'lbl-sm' }, l.txt);
    });
    var line = pathD(pts, X, function (v) { return Y(v); }, 2);
    svg('path', { d: line + 'L' + X(n).toFixed(1) + ',' + (H - mg.b) + 'L' + X(0).toFixed(1) + ',' + (H - mg.b) + 'Z', fill: COLOR[id], opacity: 0.1 }, root);
    svg('path', { d: line, fill: 'none', stroke: COLOR[id], 'stroke-width': 2, 'stroke-linejoin': 'round' }, root);

    pinEls = {};
    var pins = [];
    NEWS.items.forEach(function (it, idx) {
      if (it.era !== ERA_NEWS[id]) return;
      var ss = sessionOf(era, it.d);
      if (ss == null) return;
      var c = svg('circle', { cx: X(ss), cy: Y(pts[ss][2]), r: 3.5, fill: 'var(--ink)', stroke: 'var(--navy)', 'stroke-width': 2 }, root);
      pinEls[idx] = c;
      pins.push({ ss: ss, it: it, idx: idx });
    });
    svg('circle', { cx: X(n), cy: Y(last[2]), r: 4.5, fill: COLOR[id], stroke: 'var(--navy)', 'stroke-width': 2 }, root);
    highlightPin(st.hl);

    var cross = svg('g', { 'pointer-events': 'none', visibility: 'hidden' }, root);
    var vl = svg('line', { y1: mg.t, y2: H - mg.b, stroke: 'var(--ink-2)', 'stroke-width': 1 }, cross);
    var dot = svg('circle', { r: 5, fill: COLOR[id], stroke: 'var(--navy)', 'stroke-width': 2 }, cross);
    var hit = svg('rect', { x: mg.l, y: 0, width: pw, height: H - mg.b, fill: 'transparent' }, root);
    bindHover('era', hit, function (ev) {
      var b = root.getBoundingClientRect();
      var px = (ev.clientX - b.left) * (W / b.width);
      var si = Math.max(0, Math.min(n, Math.round((px - mg.l) / pw * n)));
      var near = pins.filter(function (p) { return Math.abs(X(p.ss) - px) <= 6; });
      if (near.length) si = near[0].ss;
      var p = pts[si];
      cross.setAttribute('visibility', 'visible');
      vl.setAttribute('x1', X(si)); vl.setAttribute('x2', X(si));
      dot.setAttribute('cx', X(si)); dot.setAttribute('cy', Y(p[2]));
      var rows = [h('div', { class: 'hd' }, fd(p[3])), tipRow(COLOR[id], '$' + num(p[2]), pct(p[1]) + ' from the top · session ' + si)];
      var evs = pins.filter(function (q) { return q.ss === si; });
      if (evs.length) rows.push(h('div', { class: 'ev' }, evs.map(function (q) { return h('div', null, '• ' + q.it.t); })));
      showTip(rows, ev.clientX, ev.clientY);
    }, function () { cross.setAttribute('visibility', 'hidden'); hideTip(); });

    var ral = $('#era-rallies');
    ral.textContent = '';
    if (isNow) {
      var txt = 'low ' + pct(era.lowDd) + ' on ' + fd(era.lowDate, 'md');
      if (era.bounce >= 0.10) txt += ', then a ' + pct(era.bounce) + ' rally to ' + fd(era.bounceHighDate, 'md') + ': the 10% bounce has already happened.';
      else txt += ', best bounce ' + pct(era.bounce) + ' (to ' + fd(era.bounceHighDate, 'md') + '). A 10% rally off the low needs $' + num(era.low * 1.10) + '.';
      if (era.lowDd > -0.15) txt += ' −15% is $' + num(era.peak * 0.85) + '.';
      else if (era.lowDd > -0.20) txt += ' −20%, a bear market, is $' + num(era.peak * 0.80) + '.';
      else txt += ' It has already closed 20%+ below its top: a bear market.';
      add(ral, [h('b', null, 'So far: '), txt]);
    } else {
      var rs = era.rallies || [];
      add(ral, [h('b', null, rs.length + ' rallies of 10%+ on the way down, all failed:'),
        h('ol', null, rs.map(function (r) {
          return h('li', null, fd(r.start, 'short') + ' → ' + fd(r.end, 'short') + ': ', h('b', null, pct(r.gain)), ', back to ' + pct(r.ddEnd) + ' from the top');
        }))]);
    }
  }

  function highlightPin(idx) {
    Object.keys(pinEls).forEach(function (k) {
      var on = String(idx) === k;
      pinEls[k].setAttribute('r', on ? 7 : 3.5);
      pinEls[k].setAttribute('fill', on ? 'var(--yellow)' : 'var(--ink)');
    });
    if (idx != null && pinEls[idx]) pinEls[idx].parentNode.appendChild(pinEls[idx]);
  }
  function cycleEra(d) {
    var i = ERAS.indexOf(st.era);
    st.era = ERAS[(i + d + ERAS.length) % ERAS.length];
    st.hl = null;
    drawEra();
  }

  // ---------- odds ----------
  function drawOdds() {
    var o = M.odds;
    // "Like today" only exists while a 10% decline is in progress
    var likeBtn = $('#odds-sample button[data-v="matched"]');
    likeBtn.disabled = !o.state || !o.matched.n;
    likeBtn.title = likeBtn.disabled ? 'No 10% decline in progress, so there is nothing to match' : '';
    if (likeBtn.disabled && st.sample === 'matched') {
      st.sample = 'all';
      $('#odds-sample').querySelectorAll('button').forEach(function (x) { x.setAttribute('aria-pressed', String(x.getAttribute('data-v') === 'all')); });
    }
    var t = o[st.sample];
    var rows = $('#odds-rows');
    rows.textContent = '';
    var labels = { all: 'all ' + o.all.n + ' completed declines since 1928', since1950: 'the ' + o.since1950.n + ' declines since 1950',
      matched: 'the ' + o.matched.n + ' past declines that looked like today ' + (o.state ? o.state.k : '') + ' sessions after their first 10% close' };
    $('#odds-note').textContent = 'Share of ' + labels[st.sample] + '. Bars show the best guess; brackets show a 95% range.';
    OUTCOMES.forEach(function (oc) {
      var c = t[oc.k], share = c.share || 0, ci = wilson(c.count, t.n);
      var bar = h('div', { class: 'progress sunken', role: 'img', 'aria-label': pct(share, 0, false) + ', 95% range ' + pct(ci[0], 0, false) + ' to ' + pct(ci[1], 0, false) },
        h('div', { class: 'fill', style: 'width:' + (share * 100).toFixed(1) + '%' }),
        h('div', { class: 'ci', style: 'left:calc(' + (ci[0] * 100).toFixed(1) + '% + 2px);width:' + ((ci[1] - ci[0]) * 100).toFixed(1) + '%' }));
      rows.appendChild(h('div', { class: 'outcome' },
        h('div', { class: 'name' }, oc.name + ' ', h('small', null, '(' + oc.tag + ')')),
        h('div', { class: 'val' }, pct(share, 0, false), h('small', null, c.count + ' of ' + t.n + ' · range ' + pct(ci[0], 0, false) + '–' + pct(ci[1], 0, false))),
        h('div', { class: 'desc' }, oc.desc),
        bar,
        h('div', { class: 'years' }, c.years.length ? c.years.map(function (y) {
          return h('span', { class: (y === '2000' || y === '2007') ? 'hl' : null }, y === '2007' ? '2007–08' : y);
        }) : h('span', null, 'none'))
      ));
    });

    var b = $('#odds-bear'), rm = t.rallyMedian;
    b.textContent = '';
    add(b, [
      h('h3', null, 'If it turns into a bear market'),
      h('div', { class: 'stat' }, pct(t.bear.share, 0, false)),
      h('p', null, 'of these declines went on to 20% or worse (' + t.bear.count + ' of ' + t.n + ').'),
      h('div', { class: 'stat' }, pct(t.rallyBeforeLowGivenBear, 0, false)),
      h('p', null, 'of those bear markets had a 10%+ rally that failed before the final low. That rally is the "bounce before the bust."'),
      rm ? h('p', null, 'Typical failed rally: ', h('b', null, pct(rm.gain, 0)), ' over about ' + rm.sLowPeak + ' sessions, topping ' + rm.sTePeak +
        ' sessions after the first 10% close and getting back to ', h('b', null, pct(rm.peakDd, 0)), ' from the top. Afterward the index fell a further ',
        h('b', null, pct(rm.after, 0, false).replace('−', '')), ' below where the rally started (medians).') : null
    ]);

    var lv = o.levels, spy = M.overlay.SPY.now, spx = M.spx;
    var spyLow = spy.low, spyPk = spy.peak;
    var lvl = $('#odds-levels');
    lvl.textContent = '';
    $('#odds-rules').textContent = 'Rules: a decline starts when the S&P 500 closes 10% under its 52-week high. A rally = a close 10%+ above the lowest close since. A bigger crash = ending 20%+ below the top and 5%+ under where the rally started.';
    if (!lv) {
      add(lvl, [h('h3', null, 'The lines to watch'),
        h('p', null, 'No 10% decline is in progress: the S&P 500 is ' + pct(spx.dd) + ' from its ' + fd(spx.peakDate, 'md') + ' record close of ' + num(spx.peak, 0) +
          '. These odds start to apply below ' + num(spx.peak * 0.9, 0) + ' (SPY ' + num(spyPk * 0.9) + ').')]);
      return;
    }
    var tbl = h('table', { class: 'levels' },
      h('thead', null, h('tr', null, h('th', null, ''), h('th', null, 'S&P 500'), h('th', null, 'SPY'))),
      h('tbody', null,
        h('tr', null, h('td', null, 'Record close (' + fd(spx.peakDate, 'md') + ')'), h('td', null, num(lv.peak, 0)), h('td', null, num(spyPk))),
        h('tr', null, h('td', null, '10% rally off the ' + fd(spx.lowDate, 'md') + ' low'), h('td', null, num(lv.rally10, 0)), h('td', null, num(spyLow * 1.10))),
        h('tr', { class: 'now' }, h('td', null, 'Now (' + fd(spx.lastDate, 'md') + ')'), h('td', null, num(spx.last, 0) + ' (' + pct(spx.dd) + ')'), h('td', null, num(spy.last) + ' (' + pct(spy.dd) + ')')),
        h('tr', null, h('td', null, 'Low so far'), h('td', null, num(lv.low, 0)), h('td', null, num(spyLow))),
        h('tr', null, h('td', null, '−15%: the 2008 track'), h('td', null, num(lv.deep15, 0)), h('td', null, num(spyPk * 0.85))),
        h('tr', null, h('td', null, '−20%: bear market'), h('td', null, num(lv.bear20, 0)), h('td', null, num(spyPk * 0.80)))));
    add(lvl, [h('h3', null, 'The lines to watch'), tbl,
      h('p', { class: 'fine' }, 'Whichever breaks first tells you the track. A close above the rally line before −15% means the rally came first: usually the end of a correction, sometimes a 2000-style trap. A close below −15% first puts it on the 2008 track.')]);
  }

  // ---------- lookalikes ----------
  function drawLooks() {
    var wrap = $('#looks'), A = M.analogs;
    wrap.textContent = '';
    if (!A || !A.items.length) { wrap.appendChild(h('p', { class: 'empty' }, 'No decline in progress.')); return; }
    $('#look-note').textContent = 'Matched on the first ' + A.n + ' sessions from the top';
    var now = M.overlay.SPY.now.points;
    var clsName = { correction: 'Just a correction', rally_first: 'Rally first, then crash', fall_first: 'Deeper drop, rally, then crash', straight_down: 'Bear, no rally first' };
    A.items.forEach(function (a) {
      var card = h('div', { class: 'look', style: 'background:var(--navy-2);border:1px solid var(--axis)' });
      var W = 240, H = 118, mg = { l: 4, r: 4, t: 6, b: 6 };
      var xmax = a.path[a.path.length - 1][0];
      var lo = 0, hi = 0;
      a.path.forEach(function (p) { lo = Math.min(lo, p[1]); hi = Math.max(hi, p[1]); });
      now.forEach(function (p) { lo = Math.min(lo, p[1]); });
      var X = function (s) { return mg.l + s / xmax * (W - mg.l - mg.r); };
      var Y = function (v) { return mg.t + (hi - v) / ((hi - lo) || 1) * (H - mg.t - mg.b); };
      var s = svg('svg', { viewBox: '0 0 ' + W + ' ' + H, role: 'img', 'aria-label': 'Decline from ' + fd(a.peak) + ' next to today. ' + clsName[a.cls] + ', final low ' + pct(a.maxDd) + '.' });
      svg('line', { x1: mg.l, x2: W - mg.r, y1: Y(0), y2: Y(0), stroke: 'var(--axis)', 'stroke-width': 1 }, s);
      var nx = X(A.n - 1);
      svg('line', { x1: nx, x2: nx, y1: mg.t, y2: H - mg.b, stroke: 'var(--ink-3)', 'stroke-width': 1 }, s);
      svg('path', { d: pathD(a.path, X, Y, 1), fill: 'none', stroke: 'var(--ghost)', 'stroke-width': 1.5, 'stroke-linejoin': 'round' }, s);
      svg('path', { d: pathD(now, X, Y, 1), fill: 'none', stroke: 'var(--s-now)', 'stroke-width': 2, 'stroke-linejoin': 'round' }, s);
      var dl = h('dl', null,
        h('dt', null, '3 months later'), h('dd', null, pct(a.fwd['63'])),
        h('dt', null, '12 months later'), h('dd', null, pct(a.fwd['250'])),
        h('dt', null, 'Low within a year'), h('dd', null, pct(a.worstAhead)),
        h('dt', null, 'Final low'), h('dd', null, pct(a.maxDd) + ' · ' + fd(a.trough, 'my')));
      add(card, [h('h3', null, fd(a.peak, 'my') + ' top', h('small', { title: 'How far apart the two paths were, on average, in percentage points' }, 'gap ' + (a.rmse * 100).toFixed(1) + ' pts')),
        h('div', { class: 'tag' }, clsName[a.cls]), s, dl]);
      wrap.appendChild(card);
    });
    var bear = A.items.filter(function (a) { return a.cls !== 'correction'; }).length;
    wrap.appendChild(h('p', { class: 'fine', style: 'grid-column:1/-1;margin:2px 0 0' },
      bear + ' of these ' + A.items.length + ' became bear markets. Five lookalikes is a tiny sample: treat this as a gut check on the odds above, not a forecast. "Later" returns start from the same session count as today; lows are measured from the top.'));
  }

  // ---------- tiles, marquee, counter, fills ----------
  function drawTiles() {
    var wrap = $('#tiles');
    wrap.textContent = '';
    var badUp = { '^VIX': true, 'BZ=F': true };
    (M.tiles || []).forEach(function (t) {
      var sp = t.spark || [];
      var W = 160, H = 30;
      var lo = Math.min.apply(null, sp), hi = Math.max.apply(null, sp);
      var s = svg('svg', { viewBox: '0 0 ' + W + ' ' + H, preserveAspectRatio: 'none', 'aria-hidden': 'true' });
      if (sp.length > 1) {
        var d = sp.map(function (v, i) { return (i ? 'L' : 'M') + (i / (sp.length - 1) * W).toFixed(1) + ',' + (2 + (hi - v) / ((hi - lo) || 1) * (H - 4)).toFixed(1); }).join('');
        svg('path', { d: d, fill: 'none', stroke: 'var(--s-now)', 'stroke-width': 1.5, 'vector-effect': 'non-scaling-stroke' }, s);
      }
      var good = t.sincePeak == null ? null : ((t.sincePeak >= 0) !== !!badUp[t.sym]);
      var arrow = t.sincePeak == null ? '' : (t.sincePeak >= 0 ? '▲ ' : '▼ ');
      wrap.appendChild(h('div', { class: 'tile screen', title: t.label + ': ' + pct(t.sincePeak) + ' since the ' + fd(M.overlay.SPY.now.peakDate, 'md') + ' top' },
        h('div', { class: 'nm' }, t.sym.replace('^', '').replace('=F', '')),
        h('div', { class: 'ch ' + (good == null ? '' : good ? 'up' : 'down') }, arrow + pct(t.sincePeak)),
        h('div', { class: 'lb' }, t.label),
        h('div', { class: 'px' }, tilePx(t)),
        h('div', { class: 'day', style: 'grid-column:2;text-align:right' }, 'day ' + pct(t.day)),
        s));
    });
    var top = fd(M.overlay.SPY.now.peakDate, 'md');
    wrap.setAttribute('aria-label', 'Prices since the ' + top + ' top');
    $('#tiles-note').textContent = (M.tiles && M.tiles.length) ? 'Colored number: change since the ' + top + ' top (green = good for stocks, so falling oil and VIX show green). Line: the same period. Prices as of ' + fd(M.asOf, 'md') + ' close.' : '';
  }

  function drawMarquee() {
    var pick = NEWS.items.filter(function (it) { return it.pin || it.cat === 'scandal' || it.cat === 'credit' || it.cat === 'circular'; });
    var byEra = { '2000': [], '2008': [], '2026': [] };
    pick.forEach(function (it) { byEra[it.era].push(it); });
    var seq = [];
    var longest = Math.max(byEra['2000'].length, byEra['2008'].length, byEra['2026'].length);
    for (var i = 0; i < longest; i++) ['2026', '2000', '2008'].forEach(function (e) {
      var list = byEra[e];
      if (i < list.length) seq.push(list[list.length - 1 - i]);
    });
    var run = $('#mq');
    run.textContent = '';
    for (var k = 0; k < 2; k++) seq.forEach(function (it) {
      run.appendChild(h('b', null, (it.when || fd(it.d, 'short')).toUpperCase() + ' // '));
      run.appendChild(document.createTextNode(it.t.toUpperCase()));
      run.appendChild(h('span', { class: 'sep', 'aria-hidden': 'true' }, '✦'));
    });
    $('#mq-tag').textContent = fd(M.asOf, 'short').toUpperCase() + ' • HOME.HTM';
  }

  function drawCounter() {
    var c = $('#counter'), n = String(M.overlay.SPY.now.sessions).padStart(6, '0');
    c.textContent = '';
    c.setAttribute('aria-label', M.overlay.SPY.now.sessions + ' trading sessions since the top');
    n.split('').forEach(function (d) { c.appendChild(h('span', { 'aria-hidden': 'true' }, d)); });
  }

  function fills() {
    var spx = M.spx;
    var then = spx.then || {};
    var map = {
      asof: fd(M.asOf),
      peak: fd(M.overlay.SPY.now.peakDate, 'md'),
      'spx.dd': pct(spx.dd),
      'spx.sessions': String(spx.sessions),
      'spx.then.dotcom': pct(then.dotcom),
      'spx.then.gfc': pct(then.gfc),
      'spx.l185': num(spx.peak * (1 - 0.186), 0),
      'spx.l185r': num(spx.peak * (1 - 0.186) * 1.12, 0)
    };
    (M.tiles || []).forEach(function (t) {
      map['t.' + t.sym] = pct(t.sincePeak, 0);
      map['t.' + t.sym + '.px'] = tilePx(t);
      if (t.hi != null) { map['t.' + t.sym + '.hi'] = tilePx(t, t.hi); map['t.' + t.sym + '.hiDate'] = fd(t.hiDate, 'md'); }
    });
    document.querySelectorAll('[data-k]').forEach(function (el) {
      var k = el.getAttribute('data-k');
      if (map[k] != null) el.textContent = map[k];
    });
  }

  // ---------- news ----------
  function drawNews() {
    var chips = $('#news-cats');
    chips.textContent = '';
    var cats = [['', 'All']].concat(Object.keys(NEWS.cats).map(function (k) { return [k, NEWS.cats[k]]; }));
    cats.forEach(function (c) {
      var b = h('button', { type: 'button', class: 'chip', 'aria-pressed': String(st.cat === c[0]) }, c[1]);
      b.addEventListener('click', function () { st.cat = c[0]; drawNews(); });
      chips.appendChild(b);
    });
    var cols = $('#news-cols');
    cols.textContent = '';
    COLS.forEach(function (c) {
      var eraId = NEWS_ERA[c[0]];
      var list = h('div', { class: 'list' });
      var items = NEWS.items.map(function (it, idx) { return { it: it, idx: idx }; })
        .filter(function (o) { return o.it.era === c[0] && (!st.cat || o.it.cat === st.cat); });
      if (c[0] === '2026') items.reverse();
      if (!items.length) list.appendChild(h('p', { class: 'empty' }, 'Nothing in this topic for this era.'));
      items.forEach(function (o) {
        var it = o.it;
        var ss = sessionOf(M.overlay[st.sym][eraId], it.d);
        var btn = null;
        if (ss != null) {
          btn = h('button', { type: 'button', title: 'Show this date on the top-to-bottom chart' }, 'on chart');
          btn.addEventListener('click', function () {
            st.era = eraId; st.hl = o.idx; drawEra();
            $('#charts').scrollIntoView({ block: 'start' });
          });
        }
        var row = h('div', { class: 'item', id: 'n' + o.idx },
          h('div', { class: 'dt' }, it.when || fd(it.d, 'short'), btn),
          h('div', null, h('div', { class: 'cat' }, NEWS.cats[it.cat]), h('div', { class: 'tt' }, it.t)),
          h('div', { class: 'xx' }, it.x),
          h('div', { class: 'ss' }, (it.src || []).map(function (s) { return h('a', { href: s[1], target: '_blank', rel: 'noopener' }, s[0]); })));
        row.addEventListener('pointerenter', function () { if (st.era === eraId) highlightPin(o.idx); });
        row.addEventListener('pointerleave', function () { if (st.era === eraId) highlightPin(st.hl); });
        list.appendChild(row);
      });
      cols.appendChild(h('div', { class: 'col screen' },
        h('h3', null, keyLine(COLOR[eraId]), c[1], h('span', { class: 'fine', style: 'margin-left:auto;font-weight:400' }, items.length + ' items')),
        list));
    });
  }

  function drawChat() {
    var log = $('#chat');
    log.textContent = '';
    CHAT.forEach(function (l) {
      log.appendChild(l[0] === 'sys' ? h('p', { class: 'sys' }, l[1]) : h('p', null, h('b', null, '<' + l[0] + '>'), ' ' + l[1]));
    });
  }

  // ---------- tables (Prices.xls / Events.xls) ----------
  function openTable(title, head, rows, rowClass) {
    $('#dlg-h').textContent = title;
    var body = $('#dlg-body');
    body.textContent = '';
    var tb = h('tbody');
    rows.forEach(function (r, i) { tb.appendChild(h('tr', { class: rowClass ? rowClass(i) : null }, r.map(function (c) { return h('td', null, c); }))); });
    body.appendChild(h('table', null, h('thead', null, h('tr', null, head.map(function (c) { return h('th', { scope: 'col' }, c); }))), tb));
    var d = $('#dlg');
    if (d.showModal) d.showModal(); else d.setAttribute('open', '');
  }
  function overlayTable() {
    var eras = M.overlay[st.sym], xmax = overlayX(), rows = [];
    for (var s = 0; s <= xmax; s++) {
      var r = [String(s)];
      ERAS.slice().reverse().forEach(function (id) {
        var p = eras[id].points[s];
        r.push(p ? p[3] : ''); r.push(p ? num(p[2]) : ''); r.push(p ? pct(p[1], 2) : '');
      });
      rows.push(r);
    }
    var head = ['Session'];
    ERAS.slice().reverse().forEach(function (id) { head.push(ERA_LONG[id] + ' date', st.sym, 'From top'); });
    openTable('Prices.xls: ' + st.sym + ', sessions 0–' + xmax, head, rows);
  }
  function eraTable() {
    var era = M.overlay[st.sym][st.era];
    openTable('Prices.xls: ' + era.label + ' ' + st.sym, ['Session', 'Date', st.sym + ' close', 'From top'],
      era.points.map(function (p) { return [String(p[0]), p[3], num(p[2]), pct(p[1], 2)]; }));
  }
  function eventsTable() {
    var ev = M.odds.events.slice().reverse();
    var name = { correction: 'Correction', rally_first: 'Rally first → crash', fall_first: 'Drop → rally → crash', straight_down: 'Bear, no rally first', ongoing: 'In progress' };
    openTable('Events.xls: every 10% S&P 500 decline since 1928 (• = like today)',
      ['Top', 'First −10% close', 'Deepest', 'Low date', 'First 10% rally', 'Gain', 'Got back to', 'Then fell', 'Path'],
      ev.map(function (e) {
        var r = e.rally;
        return [e.peak, e.te + ' (' + pct(e.teDd) + ')', pct(e.maxDd), e.ongoing ? 'so far ' + e.trough : e.trough,
          r ? r.lowDate + ' → ' + r.peakDate : '–', r ? pct(r.gain) : '–', r ? pct(r.peakDd) : '–',
          r && r.after != null ? pct(r.after) : '–', name[e.cls] || e.cls];
      }),
      function (i) {
        var e = ev[i], y = e.peak.slice(0, 4);
        return [(e.ongoing || y === '2000' || y === '2007') ? 'hl' : '', e.matched ? 'match' : ''].join(' ').trim() || null;
      });
  }

  // ---------- wiring ----------
  function seg(id, key, after) {
    var el = $(id);
    el.addEventListener('click', function (ev) {
      var b = ev.target.closest('button');
      if (!b) return;
      st[key] = b.getAttribute('data-v');
      el.querySelectorAll('button').forEach(function (x) { x.setAttribute('aria-pressed', String(x === b)); });
      after();
    });
  }

  function init() {
    drawCounter(); drawTiles(); drawMarquee(); fills();
    // phone layout of the comparison table: each cell carries its column name
    document.querySelectorAll('table.cmp').forEach(function (t) {
      var heads = [].map.call(t.querySelectorAll('thead th'), function (th) { return th.textContent.trim(); });
      t.querySelectorAll('tbody tr').forEach(function (tr) {
        tr.querySelectorAll('td').forEach(function (td, i) { td.setAttribute('data-l', heads[i + 1] || ''); });
      });
    });
    document.addEventListener('pointerdown', function (ev) {
      var keys = Object.keys(hovers);
      if (keys.some(function (k) { return ev.target === hovers[k].hit; })) return;   // the chart handles its own tap
      keys.forEach(function (k) { hovers[k].off(); });
    });
    drawOverlayChrome(); drawOverlay(); drawEra(); drawOdds(); drawLooks(); drawNews(); drawChat();
    seg('#ov-sym', 'sym', function () { st.cursor = null; drawOverlayChrome(); drawOverlay(); drawEra(); drawNews(); });
    seg('#ov-range', 'range', function () { st.cursor = null; drawOverlay(); });
    seg('#odds-sample', 'sample', drawOdds);
    $('#ov-analogs').addEventListener('change', function (e) { st.analogs = e.target.checked; drawOverlayChrome(); drawOverlay(); });
    $('#era-prev').addEventListener('click', function () { cycleEra(-1); });
    $('#era-next').addEventListener('click', function () { cycleEra(1); });
    $('#ov-table').addEventListener('click', overlayTable);
    $('#era-table').addEventListener('click', eraTable);
    $('#odds-table').addEventListener('click', eventsTable);
    $('#dlg-x').addEventListener('click', function () { $('#dlg').close(); });
    $('#fx').addEventListener('click', function () {
      var crt = $('#crt'); crt.hidden = !crt.hidden;
      $('#fx').setAttribute('aria-pressed', String(!crt.hidden));
    });
    var pending = 0;
    var redraw = function () {
      cancelAnimationFrame(pending);
      pending = requestAnimationFrame(function () { drawOverlay(); drawEra(); drawLooks(); });
    };
    if (window.ResizeObserver) {
      var lastW = 0;
      new ResizeObserver(function (en) {
        var w = Math.round(en[0].contentRect.width);
        if (w !== lastW) { lastW = w; redraw(); }
      }).observe($('#ov-chart'));
    } else window.addEventListener('resize', redraw);
  }

  function fail(err) {
    var m = document.querySelector('main');
    m.insertBefore(h('div', { class: 'win err' }, h('b', null, 'This page could not load its data. '),
      'Serve the repository root (for example: python3 -m http.server) and open /bounce/. ', h('span', { class: 'fine' }, String(err))), m.firstChild);
  }

  Promise.all([
    fetch('../data/bounce/market.json', { cache: 'no-cache' }).then(function (r) { if (!r.ok) throw new Error('market.json ' + r.status); return r.json(); }),
    fetch('news.json', { cache: 'no-cache' }).then(function (r) { if (!r.ok) throw new Error('news.json ' + r.status); return r.json(); })
  ]).then(function (res) { M = res[0]; NEWS = res[1]; init(); }).catch(fail);
})();
