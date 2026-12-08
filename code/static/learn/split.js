/* Gateway API guide: Traffic splitting lab.
   Requests are drawn on a canvas (one dot per request) and counted; the HTTPRoute YAML follows the controls.
   Weights, header matches and RequestMirror are standard HTTPRoute fields: weights and header matches are Core,
   RequestMirror is Extended, and the percent field on it is the Extended feature HTTPRouteRequestPercentageMirror. */
(function () {
  'use strict';
  var GL = window.GatewayLearn;

  GL.register('traffic-splitting', function (root, A) {
    var h = A.h, icon = A.icon, Y = A.yaml;

    var PRESETS = [
      { id: 'canary', label: 'Canary', blurb: 'Send a small share to the new version. Raise it while the numbers look good.' },
      { id: 'bluegreen', label: 'Blue-green', blurb: 'Run both versions, then move all traffic at once. Move back just as fast.' },
      { id: 'three', label: 'Three versions', blurb: 'More than two backends in one rule. Weights are shares of the sum.' },
      { id: 'header', label: 'By header', blurb: 'Only requests with a given header reach the new version. Everyone else stays on the old one.' },
      { id: 'mirror', label: 'Mirror', blurb: 'Real traffic is copied to the new version. Clients only ever see the old one.' }
    ];
    var COLORS = ['--blue', '--accent', '--warn'];
    var NAMES = ['orders-v1', 'orders-v2', 'orders-v3'];

    var S = {
      preset: 'canary',
      w: [90, 10, 0],
      three: [50, 30, 20],
      headerShare: 20,
      mirrorPct: 100,
      rate: 10,
      paused: false,
      green: false
    };
    var tally = [0, 0, 0], mirrored = 0, total = 0;

    function count() { return S.preset === 'three' ? 3 : S.preset === 'header' ? 2 : S.preset === 'mirror' ? 2 : 2; }
    function weights() {
      if (S.preset === 'three') return S.three.slice(0, 3);
      if (S.preset === 'bluegreen') return S.green ? [0, 100] : [100, 0];
      if (S.preset === 'canary') return S.w.slice(0, 2);
      return [100, 0];
    }

    /* ---------------------------------------------------------- UI */
    var presetSeg = A.segmented(PRESETS.map(function (p) { return { id: p.id, label: p.label }; }), S.preset, function (id) { setPreset(id); }, 'Scenario');
    var blurb = h('p', { class: 'lg-lead small', text: '' });
    var rateSeg = A.segmented([{ id: '3', label: '3 / s' }, { id: '10', label: '10 / s' }, { id: '30', label: '30 / s' }], '10', function (id) { S.rate = parseInt(id, 10); }, 'Requests per second');
    rateSeg.classList.add('small');
    var btnPause = h('button', { type: 'button', class: 'lg-btn' }, icon('pause'), h('span', { text: 'Pause' }));
    var btnReset = h('button', { type: 'button', class: 'lg-btn' }, icon('rotate-ccw'), h('span', { text: 'Reset counts' }));
    var controlsHost = h('div', { class: 'lg-split-ctl' });

    root.appendChild(h('section', { class: 'lg-card lg-controls' },
      h('div', { class: 'lg-ctl-row' }, h('div', { class: 'lg-ctl-l' }, h('span', { class: 'lg-lbl', text: 'Scenario' }), h('span', { class: 'lg-sub', text: 'Each one is a different HTTPRoute' })), h('div', { class: 'lg-ctl-r' }, presetSeg, blurb)),
      h('div', { class: 'lg-ctl-row' }, h('div', { class: 'lg-ctl-l' }, h('span', { class: 'lg-lbl', text: 'Tune' }), h('span', { class: 'lg-sub', text: 'The YAML below changes with it' })), controlsHost)));

    /* stage: client | route | backends, canvas behind */
    var canvas = h('canvas', { class: 'lg-canvas', 'aria-hidden': 'true' });
    var clientNode = h('div', { class: 'lg-sn client' }, h('span', { class: 'lg-node-ico' }, icon('user-round')), h('div', null, h('b', { text: 'Clients' }), h('small', { class: 'mono', text: 'shop.example.com' })));
    var routeNode = h('div', { class: 'lg-sn route' }, h('span', { class: 'lg-node-ico' }, icon('route')), h('div', null, h('b', { text: 'HTTPRoute' }), h('small', { class: 'mono', text: 'orders-split' })));
    var backCol = h('div', { class: 'lg-sn-col' });
    var stage = h('div', { class: 'lg-split-stage' }, canvas, clientNode, routeNode, backCol);
    var tallyHost = h('div', { class: 'lg-tally', role: 'group', 'aria-label': 'Requests received by each backend' });
    var status = h('p', { class: 'lg-caption lg-split-cap', 'aria-live': 'off' });
    root.appendChild(h('section', { class: 'lg-card lg-stage' },
      h('div', { class: 'lg-stage-top' }, h('div', { class: 'lg-cap-wrap' }, status), h('div', { class: 'lg-stage-ctl' }, rateSeg, btnPause, btnReset)),
      stage, tallyHost,
      h('p', { class: 'lg-legend' }, 'Each dot is one request. Colours follow the backend that received it. Routing is random by weight, so small samples drift from the target.')));

    var yamlHost = h('section', { class: 'lg-section', 'aria-labelledby': 'lg-sy' });
    root.appendChild(yamlHost);
    root.appendChild(h('section', { class: 'lg-section' },
      h('h3', { text: 'Rules to remember' }),
      h('div', { class: 'lg-rules' },
        h('div', { class: 'lg-rule' }, h('b', { text: 'Weights are shares, not percentages' }), h('p', { text: '90 and 10 is a 90/10 split. 9 and 1 is the same split. The share of a backend is its weight divided by the sum of the weights in that rule.' })),
        h('div', { class: 'lg-rule' }, h('b', { text: 'Omitted weight means 1' }), h('p', { text: 'Two backends with no weights split 50/50. A backend with weight 0 receives nothing but stays configured, which makes a rollback one edit.' })),
        h('div', { class: 'lg-rule' }, h('b', { text: 'One backend gets everything' }), h('p', { text: 'A rule with a single backendRef sends it all the traffic, whatever its weight says.' })),
        h('div', { class: 'lg-rule' }, h('b', { text: 'The most specific rule wins' }), h('p', { text: 'In the header scenario the rule with the header match is more specific than the plain rule, so it is checked first, whatever the order in the file.' })),
        h('div', { class: 'lg-rule' }, h('b', { text: 'Mirrored responses are ignored' }), h('p', { text: 'The Gateway never returns the mirror\'s answer to the client. A copy that fails does not affect the real request. The percent field (Extended) mirrors only part of the traffic.' })))));

    /* ---------------------------------------------------------- controls per preset */
    var sliders = [];
    function slider(label, idx, getter, setter, opts) {
      opts = opts || {};
      var out = h('output', { class: 'lg-slider-v mono' });
      var input = h('input', { type: 'range', min: String(opts.min || 0), max: String(opts.max || 100), step: '1', class: 'lg-range', 'aria-label': label });
      input.value = String(getter());
      function show() {
        var v = parseInt(input.value, 10);
        out.textContent = opts.suffix ? v + opts.suffix : String(v);
        input.setAttribute('aria-valuetext', opts.text ? opts.text(v) : String(v));
        input.style.setProperty('--p', ((v - (opts.min || 0)) / ((opts.max || 100) - (opts.min || 0)) * 100) + '%');
      }
      input.addEventListener('input', function () { setter(parseInt(input.value, 10)); show(); changed(); });
      show();
      var color = idx >= 0 ? 'var(' + COLORS[idx] + ')' : 'var(--subtle)';
      var row = h('div', { class: 'lg-slider', style: { '--c': color } }, h('span', { class: 'lg-slider-l' }, idx >= 0 ? h('i', { class: 'lg-dotc' }) : null, h('span', { class: 'mono', text: label })), input, out);
      row.sync = function () { input.value = String(getter()); show(); };
      sliders.push(row);
      return row;
    }
    function buildControls() {
      A.clear(controlsHost); sliders = [];
      var p = S.preset;
      if (p === 'canary') {
        controlsHost.appendChild(slider('orders-v1 weight', 0, function () { return S.w[0]; }, function (v) { S.w[0] = v; }));
        controlsHost.appendChild(slider('orders-v2 weight', 1, function () { return S.w[1]; }, function (v) { S.w[1] = v; }));
        var steps = h('div', { class: 'lg-steps-row' }, [[90, 10], [50, 50], [10, 90], [0, 100]].map(function (x) {
          var b = h('button', { type: 'button', class: 'lg-btn' }, x[0] + ' / ' + x[1]);
          b.addEventListener('click', function () { S.w = [x[0], x[1], 0]; sliders.forEach(function (s) { s.sync(); }); changed(); });
          return b;
        }));
        controlsHost.appendChild(h('div', { class: 'lg-slider-pre' }, h('span', { class: 'lg-sub', text: 'Rollout steps' }), steps));
      } else if (p === 'bluegreen') {
        var cut = h('button', { type: 'button', class: 'lg-btn primary' }, icon('shuffle'), h('span', { text: S.green ? 'Switch back to blue (v1)' : 'Cut over to green (v2)' }));
        cut.addEventListener('click', function () { S.green = !S.green; buildControls(); changed(); A.announce(S.green ? 'All traffic goes to green, version 2' : 'All traffic goes to blue, version 1'); });
        controlsHost.appendChild(h('div', { class: 'lg-bg' }, cut, h('p', { class: 'lg-muted small', text: 'Both versions keep running. Only the weights change: ' + (S.green ? 'v1 weight 0, v2 weight 100.' : 'v1 weight 100, v2 weight 0.') })));
      } else if (p === 'three') {
        [0, 1, 2].forEach(function (i) { controlsHost.appendChild(slider(NAMES[i] + ' weight', i, function () { return S.three[i]; }, function (v) { S.three[i] = v; })); });
      } else if (p === 'header') {
        controlsHost.appendChild(slider('Requests that carry x-canary: "true"', -1, function () { return S.headerShare; }, function (v) { S.headerShare = v; }, { suffix: '%' }));
        controlsHost.appendChild(h('p', { class: 'lg-muted small', text: 'This is a property of your clients (testers, an internal app). The route does not choose it: it only looks at the header.' }));
      } else if (p === 'mirror') {
        controlsHost.appendChild(slider('Share of requests copied to orders-v2', 1, function () { return S.mirrorPct; }, function (v) { S.mirrorPct = v; }, { suffix: '%', text: function (v) { return v + ' percent'; } }));
      }
    }

    /* ---------------------------------------------------------- backends */
    var backEls = [];
    function buildBackends() {
      A.clear(backCol); backEls = [];
      var n = count();
      for (var i = 0; i < n; i++) {
        var nm = S.preset === 'mirror' && i === 1 ? 'orders-v2 (mirror)' : NAMES[i];
        var el = h('div', { class: 'lg-sn backend' + (S.preset === 'mirror' && i === 1 ? ' mirror' : ''), style: { '--c': 'var(' + COLORS[i] + ')' } },
          h('span', { class: 'lg-node-ico' }, icon('server')), h('div', null, h('b', { text: nm }), h('small', { class: 'mono', text: 'Service :8080' })),
          h('span', { class: 'lg-sn-share mono' }));
        backEls.push(el); backCol.appendChild(el);
      }
      layout();
    }

    /* ---------------------------------------------------------- YAML */
    function model() {
      var b = function (i, w) { return { name: NAMES[i], port: 8080, weight: w }; };
      var p = S.preset, ws = weights();
      if (p === 'canary' || p === 'bluegreen') return { name: 'orders-split', backends: [b(0, ws[0]), b(1, ws[1])] };
      if (p === 'three') return { name: 'orders-split', backends: [b(0, ws[0]), b(1, ws[1]), b(2, ws[2])] };
      if (p === 'header') return { name: 'orders-split', header: { name: 'x-canary', value: '"true"', backends: [b(1, null)] }, backends: [b(0, null)] };
      return { name: 'orders-split', backends: [b(0, null)], mirror: { name: NAMES[1], port: 8080, percent: S.mirrorPct } };
    }
    function renderYaml() {
      A.clear(yamlHost);
      var text = Y.split(model());
      var acts = null;
      if (A.ctx && A.ctx.canWrite && A.ctx.openEditor) acts = h('button', { class: 'lg-copy', type: 'button', onclick: function () { A.ctx.openEditor(text); } }, icon('file-code'), h('span', { text: 'Open in editor' }));
      var api = { channel: 'Standard', level: S.preset === 'mirror' ? 'Extended' : 'Core' };
      yamlHost.appendChild(h('h3', { id: 'lg-sy', text: 'The HTTPRoute for this' }));
      yamlHost.appendChild(h('p', { class: 'lg-muted', text: S.preset === 'mirror' ? 'RequestMirror is a filter on the rule. Support is Extended (HTTPRouteRequestMirror). The percent field is a separate Extended feature (HTTPRouteRequestPercentageMirror).' : 'Weights and header matches are Core: every conformant controller implements them. The Service names are samples: change them before you apply this.' }));
      yamlHost.appendChild(A.code(text, { title: 'HTTPRoute · orders-split', badge: A.apiBadges(api), actions: acts }));
      if (A.ctx && !A.ctx.canWrite) yamlHost.appendChild(h('p', { class: 'lg-muted small', text: 'The dashboard is read-only here, so Open in editor is not offered. Copy the YAML and apply it with kubectl.' }));
    }

    /* ---------------------------------------------------------- simulation */
    var parts = [], acc = 0, dpr = 1, W = 0, H = 0, geo = null, colors = [], ink = '', rm = A.reduced();
    var ctx2d = canvas.getContext('2d');
    function readColors() {
      var cs = getComputedStyle(root);
      colors = COLORS.map(function (c) { return cs.getPropertyValue(c).trim() || '#888'; });
      ink = cs.getPropertyValue('--line-strong').trim() || '#ccc';
    }
    function rect(el) { var r = el.getBoundingClientRect(), s = stage.getBoundingClientRect(); return { l: r.left - s.left, r: r.right - s.left, t: r.top - s.top, b: r.bottom - s.top, cy: (r.top + r.bottom) / 2 - s.top, cx: (r.left + r.right) / 2 - s.left }; }
    function layout() {
      var s = stage.getBoundingClientRect(); W = Math.round(s.width); H = Math.round(s.height);
      dpr = Math.min(2, window.devicePixelRatio || 1);
      canvas.width = Math.max(1, W * dpr); canvas.height = Math.max(1, H * dpr); canvas.style.width = W + 'px'; canvas.style.height = H + 'px';
      if (!W) return;
      var vertical = stage.classList.contains('stacked');
      var c = rect(clientNode), r = rect(routeNode);
      geo = { c: c, r: r, b: backEls.map(rect), vertical: vertical };
      readColors(); drawStatic();
    }
    function bez(t, p0, p1, p2, p3) { var u = 1 - t; return { x: u * u * u * p0.x + 3 * u * u * t * p1.x + 3 * u * t * t * p2.x + t * t * t * p3.x, y: u * u * u * p0.y + 3 * u * u * t * p1.y + 3 * u * t * t * p2.y + t * t * t * p3.y }; }
    function path(i) {
      var g = geo, v = g.vertical;
      return { a: v ? { x: g.c.cx, y: g.c.b } : { x: g.c.r, y: g.c.cy }, m1: v ? { x: g.r.cx, y: g.r.t } : { x: g.r.l, y: g.r.cy },
        m2: { x: g.r.r, y: g.r.cy }, e: { x: g.b[i].l, y: g.b[i].cy }, vertical: v };
    }
    function drawStatic() {
      ctx2d.setTransform(dpr, 0, 0, dpr, 0, 0); ctx2d.clearRect(0, 0, W, H);
      if (!geo) return;
      ctx2d.lineWidth = 2; ctx2d.strokeStyle = ink; ctx2d.lineCap = 'round';
      var ws = weights(), sum = ws.reduce(function (a, b) { return a + b; }, 0) || 1;
      backEls.forEach(function (el, i) {
        var p = path(i);
        ctx2d.beginPath();
        ctx2d.moveTo(p.a.x, p.a.y); ctx2d.lineTo(p.m1.x, p.m1.y);
        ctx2d.moveTo(p.m2.x, p.m2.y);
        var dx = Math.max(30, (p.e.x - p.m2.x) / 2);
        ctx2d.bezierCurveTo(p.m2.x + dx, p.m2.y, p.e.x - dx, p.e.y, p.e.x, p.e.y);
        var share = S.preset === 'mirror' ? (i === 0 ? 1 : S.mirrorPct / 100) : S.preset === 'header' ? (i === 1 ? S.headerShare / 100 : 1 - S.headerShare / 100) : ws[i] / sum;
        ctx2d.globalAlpha = share === 0 ? 0.25 : 0.55 + 0.45 * share; ctx2d.strokeStyle = share === 0 ? ink : colors[i]; ctx2d.lineWidth = 1.5 + share * 4;
        if (S.preset === 'mirror' && i === 1) ctx2d.setLineDash([5, 5]); else ctx2d.setLineDash([]);
        ctx2d.stroke(); ctx2d.globalAlpha = 1; ctx2d.setLineDash([]);
      });
    }
    function pointOn(pt) {
      var p = path(pt.i);
      if (pt.t < 0.3) { var k = pt.t / 0.3; return { x: p.a.x + (p.m1.x - p.a.x) * k, y: p.a.y + (p.m1.y - p.a.y) * k }; }
      if (pt.t < 0.4) { var k2 = (pt.t - 0.3) / 0.1; return { x: p.m1.x + (p.m2.x - p.m1.x) * k2, y: p.m1.y + (p.m2.y - p.m1.y) * k2 }; }
      var k3 = (pt.t - 0.4) / 0.6, dx = Math.max(30, (p.e.x - p.m2.x) / 2);
      return bez(k3, p.m2, { x: p.m2.x + dx, y: p.m2.y }, { x: p.e.x - dx, y: p.e.y }, p.e);
    }
    function pick(ws) {
      var sum = ws.reduce(function (a, b) { return a + b; }, 0); if (sum <= 0) return 0;
      var r = Math.random() * sum;
      for (var i = 0; i < ws.length; i++) { r -= ws[i]; if (r < 0) return i; }
      return ws.length - 1;
    }
    function spawn() {
      var p = S.preset, i;
      if (p === 'header') i = Math.random() * 100 < S.headerShare ? 1 : 0;
      else i = pick(weights());
      parts.push({ i: i, t: 0, ghost: false, hdr: p === 'header' && i === 1 });
      if (p === 'mirror' && Math.random() * 100 < S.mirrorPct) parts.push({ i: 1, t: 0, ghost: true });
    }
    function arrive(pt) {
      if (pt.ghost) mirrored++; else { tally[pt.i]++; total++; }
      var el = backEls[pt.i]; if (el && !rm) { el.classList.remove('hit'); void el.offsetWidth; el.classList.add('hit'); }
    }
    var lastTally = 0;
    function frame(dt) {
      if (S.paused || !geo || !W) return;
      acc += dt / 1000 * S.rate;
      while (acc >= 1) { acc -= 1; if (parts.length < 120) spawn(); }
      var v = dt / 1500;
      for (var i = parts.length - 1; i >= 0; i--) { var pt = parts[i]; pt.t += v; if (pt.t >= 1) { arrive(pt); parts.splice(i, 1); } }
      drawStatic();
      parts.forEach(function (pt) {
        var q = pointOn(pt); ctx2d.beginPath(); ctx2d.arc(q.x, q.y, pt.ghost ? 3.5 : 4.5, 0, 6.283);
        if (pt.ghost) { ctx2d.strokeStyle = colors[1]; ctx2d.lineWidth = 1.5; ctx2d.globalAlpha = 0.9; ctx2d.stroke(); ctx2d.globalAlpha = 1; }
        else { ctx2d.fillStyle = colors[pt.i]; ctx2d.fill(); if (pt.hdr) { ctx2d.strokeStyle = ink; ctx2d.lineWidth = 1.5; ctx2d.stroke(); } }
      });
      lastTally += dt; if (lastTally > 150) { lastTally = 0; renderTally(); }
    }
    /* reduced motion: no dots, the counts advance in batches */
    var batchTimer = null;
    function batch() {
      if (S.paused) return;
      var n = Math.max(1, Math.round(S.rate / 2));
      for (var k = 0; k < n; k++) {
        var p = S.preset, i = p === 'header' ? (Math.random() * 100 < S.headerShare ? 1 : 0) : pick(weights());
        tally[i]++; total++;
        if (p === 'mirror' && Math.random() * 100 < S.mirrorPct) mirrored++;
      }
      renderTally();
    }

    function renderTally() {
      var ws = weights(), sum = ws.reduce(function (a, b) { return a + b; }, 0) || 1;
      var n = count();
      if (tallyHost.children.length !== n) {
        A.clear(tallyHost);
        for (var i = 0; i < n; i++) {
          tallyHost.appendChild(h('div', { class: 'lg-tl', style: { '--c': 'var(' + COLORS[i] + ')' } },
            h('div', { class: 'lg-tl-h' }, h('span', { class: 'lg-slider-l' }, h('i', { class: 'lg-dotc' }), h('b', { class: 'mono', text: S.preset === 'mirror' && i === 1 ? 'orders-v2 (copies)' : NAMES[i] })), h('span', { class: 'lg-tl-n mono' })),
            h('div', { class: 'lg-tl-bar' }, h('span', { class: 'lg-tl-fill' }), h('span', { class: 'lg-tl-target' })),
            h('div', { class: 'lg-tl-t mono' })));
        }
      }
      for (var j = 0; j < n; j++) {
        var el = tallyHost.children[j];
        var got = S.preset === 'mirror' && j === 1 ? mirrored : tally[j];
        var denom = S.preset === 'mirror' ? Math.max(total, 1) : Math.max(total, 1);
        var obs = got / denom * 100;
        var target = S.preset === 'mirror' ? (j === 0 ? 100 : S.mirrorPct) : S.preset === 'header' ? (j === 1 ? S.headerShare : 100 - S.headerShare) : ws[j] / sum * 100;
        el.querySelector('.lg-tl-n').textContent = got + ' requests';
        el.querySelector('.lg-tl-fill').style.transform = 'scaleX(' + Math.min(1, obs / 100) + ')';
        el.querySelector('.lg-tl-target').style.left = target + '%';
        el.querySelector('.lg-tl-t').textContent = total ? obs.toFixed(1) + '% observed · target ' + (Math.round(target * 10) / 10) + '%' : 'target ' + (Math.round(target * 10) / 10) + '%';
        if (backEls[j]) backEls[j].querySelector('.lg-sn-share').textContent = Math.round(target) + '%';
      }
    }

    function describe() {
      var p = S.preset, ws = weights();
      if (p === 'header') return 'Requests with x-canary: "true" go to orders-v2. All others go to orders-v1. Today ' + S.headerShare + '% of requests carry the header.';
      if (p === 'mirror') return 'All real traffic goes to orders-v1. ' + (S.mirrorPct === 100 ? 'Every request' : S.mirrorPct + '% of requests') + ' is also copied to orders-v2, and the copy\'s answer is dropped.';
      return ws.map(function (w, i) { return NAMES[i] + ' weight ' + w; }).join(', ') + '.';
    }
    function changed() {
      tally = [0, 0, 0]; mirrored = 0; total = 0; parts = [];
      renderYaml(); drawStatic(); renderTally(); status.textContent = describe();
      clearTimeout(changed._t); changed._t = setTimeout(function () { A.announce(describe()); }, 700);
    }
    function setPreset(id) {
      S.preset = id; var p = PRESETS.filter(function (x) { return x.id === id; })[0];
      blurb.textContent = p.blurb;
      buildControls(); buildBackends(); changed();
      A.announce(p.label + ' scenario');
    }

    btnPause.addEventListener('click', function () {
      S.paused = !S.paused; A.clear(btnPause); btnPause.appendChild(icon(S.paused ? 'play' : 'pause')); btnPause.appendChild(h('span', { text: S.paused ? 'Resume' : 'Pause' }));
    });
    btnReset.addEventListener('click', function () { tally = [0, 0, 0]; mirrored = 0; total = 0; parts = []; renderTally(); });

    /* responsive: stack the stage on narrow widths */
    function fit() { stage.classList.toggle('stacked', stage.clientWidth < 620); layout(); }
    var ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(function () { fit(); }) : null;
    if (ro) ro.observe(stage);
    var themeObs = typeof MutationObserver !== 'undefined' ? new MutationObserver(function () { readColors(); drawStatic(); }) : null;
    if (themeObs) themeObs.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    var tk = A.ticker(frame);
    var io = null;
    if ('IntersectionObserver' in window) {
      io = new IntersectionObserver(function (es) { es.forEach(function (e) { if (e.isIntersecting) { if (rm) { clearInterval(batchTimer); batchTimer = setInterval(batch, 1000); } else tk.start(); } else { tk.stop(); clearInterval(batchTimer); } }); }, { threshold: 0.1 });
      io.observe(stage);
    } else if (rm) batchTimer = setInterval(batch, 1000); else tk.start();

    setPreset('canary');
    setTimeout(fit, 60);

    return { cleanup: function () { if (themeObs) themeObs.disconnect(); tk.stop(); clearInterval(batchTimer); if (io) io.disconnect(); if (ro) ro.disconnect(); } };
  });
})();
