/* Gateway API guide: Troubleshooting ("Why is my route broken?").
   Cases come from cases.js. Each card replays the same pipeline as Request flow and stops at the failing hop. */
(function () {
  'use strict';
  var GL = window.GatewayLearn;

  GL.register('troubleshooting', function (root, A) {
    var h = A.h, icon = A.icon, Y = A.yaml, C = GL.cases;
    var STAGE_NAME = ['Client', 'Gateway', 'Listener', 'Route', 'Backend', 'Pod'];
    var cases = C.list.filter(function (c) { return !c.hidden; });
    var filter = 'all';
    var openId = null, pipe = null, openCard = null;

    /* ---------- how to read status ---------- */
    var basics = h('section', { class: 'lg-card lg-basics', 'aria-labelledby': 'lg-tb-h' },
      h('h3', { id: 'lg-tb-h', text: 'Read the status first' }),
      h('p', { class: 'lg-muted', text: 'Every Gateway API object reports what the controller did with it in status.conditions. Each condition has a type, a status (True, False or Unknown), a reason in CamelCase, a message and an observedGeneration. If observedGeneration is lower than metadata.generation, the status is out of date: the controller has not seen your last change.' }),
      h('div', { class: 'lg-trio' },
        h('div', { class: 'lg-trio-i' }, h('b', { class: 'mono', text: 'Accepted' }), h('p', { text: 'The object is valid and a controller took it. For a route this is per parent: it says whether the Gateway attached it.' })),
        h('div', { class: 'lg-trio-i' }, h('b', { class: 'mono', text: 'ResolvedRefs' }), h('p', { text: 'Everything it points to exists and may be used: Services, Secrets, ConfigMaps. Cross-namespace references need a ReferenceGrant.' })),
        h('div', { class: 'lg-trio-i' }, h('b', { class: 'mono', text: 'Programmed' }), h('p', { text: 'The configuration was pushed to the data plane. Gateways and listeners report it. Without it, nothing serves traffic yet.' }))),
      h('div', { class: 'lg-basics-code' },
        A.code(['# Gateway: its own conditions, then one set per listener',
          'kubectl -n gateway-system get gateway edge -o jsonpath=\'{range .status.conditions[*]}{.type}={.status} {.reason}{"\\n"}{end}\'',
          'kubectl -n gateway-system get gateway edge -o jsonpath=\'{range .status.listeners[*]}{.name}: attached={.attachedRoutes}{"\\n"}{range .conditions[*]}  {.type}={.status} {.reason}{"\\n"}{end}{end}\'',
          '',
          '# Route: one entry per parent Gateway, listed in status.parents',
          'kubectl -n shop get httproute orders -o jsonpath=\'{range .status.parents[*].conditions[*]}{.type}={.status} {.reason}: {.message}{"\\n"}{end}\'',
          '',
          '# Policy: status.ancestors',
          'kubectl -n shop get securitypolicy orders-jwt -o jsonpath=\'{range .status.ancestors[*].conditions[*]}{.type}={.status} {.reason}{"\\n"}{end}\''].join('\n'), { title: 'kubectl', compact: true })));
    root.appendChild(basics);

    /* ---------- symptom picker ---------- */
    var picker = h('div', { class: 'lg-symptoms', role: 'radiogroup', 'aria-label': 'Symptom' });
    var all = [{ id: 'all', label: 'Show all', hint: 'Every case, by hop' }].concat(C.symptoms);
    var symBtns = all.map(function (s) {
      var b = h('button', { type: 'button', class: 'lg-symptom', role: 'radio', 'aria-checked': String(s.id === filter), dataset: { id: s.id } },
        h('b', { text: s.label }), h('span', { text: s.hint }));
      b.addEventListener('click', function () { filter = s.id; renderList(); symBtns.forEach(function (x) { x.setAttribute('aria-checked', String(x.dataset.id === filter)); }); A.announce(visible().length + ' cases shown'); });
      return b;
    });
    symBtns.forEach(function (b) { picker.appendChild(b); });
    root.appendChild(h('section', { class: 'lg-section', 'aria-labelledby': 'lg-sym-h' },
      h('h3', { id: 'lg-sym-h', text: 'What do you see?' }), picker));

    /* ---------- reason index ---------- */
    var reasons = {};
    cases.forEach(function (c) { if (c.reason && !/^No condition|^status\./.test(c.reason)) reasons[c.reason] = reasons[c.reason] || c.id; });
    var idx = h('div', { class: 'lg-reasons' });
    Object.keys(reasons).sort().forEach(function (r) {
      idx.appendChild(h('a', { class: 'lg-reason mono', href: '#/learn/troubleshooting/' + reasons[r] }, r));
    });
    root.appendChild(h('section', { class: 'lg-section', 'aria-labelledby': 'lg-rs-h' },
      h('h3', { id: 'lg-rs-h', text: 'Or start from a condition reason' }),
      h('p', { class: 'lg-muted', text: 'The dashboard links the reason shown on a resource here.' }), idx));

    /* ---------- cases ---------- */
    var listHost = h('div', { class: 'lg-cases' });
    var countEl = h('p', { class: 'lg-muted small', 'aria-live': 'off' });
    root.appendChild(h('section', { class: 'lg-section', 'aria-labelledby': 'lg-cs-h' }, h('h3', { id: 'lg-cs-h', text: 'Cases' }), countEl, listHost));

    function visible() {
      if (filter === 'all') return cases;
      return cases.filter(function (c) { return c.symptoms && c.symptoms.indexOf(filter) >= 0; });
    }

    var cardEls = {};
    function stageStrip(c) {
      var strip = h('span', { class: 'lg-strip', 'aria-hidden': 'true' });
      for (var i = 0; i < 6; i++) strip.appendChild(h('i', { class: i < c.stage ? 'ok' : i === c.stage ? 'bad' : '' }));
      return strip;
    }
    function buildCard(c) {
      var head = h('button', { type: 'button', class: 'lg-case-h', 'aria-expanded': 'false', 'aria-controls': 'lg-case-' + c.id },
        stageStrip(c),
        h('span', { class: 'lg-case-t' }, h('b', { text: c.title }), h('span', { class: 'mono', text: STAGE_NAME[c.stage] + ' · ' + (c.reason.indexOf('No condition') === 0 || c.reason.indexOf('status.') === 0 ? c.reason : c.reason) })),
        h('span', { class: 'lg-case-meta' }, c.kind === 'impl' ? A.badge('impl', 'Envoy Gateway') : A.badge('std', 'Gateway API'), h('span', { class: 'lg-sees mono', text: c.sees.code ? String(c.sees.code) : (c.sees.tls ? 'TLS' : 'conn') })),
        icon('arrow-right', 'lg-chev'));
      var body = h('div', { class: 'lg-case-b', id: 'lg-case-' + c.id, hidden: true });
      var card = h('article', { class: 'lg-case', dataset: { anchor: c.id } }, head, body);
      card._built = false; card._case = c; card._body = body; card._head = head;
      head.addEventListener('click', function () { toggle(c.id); });
      card.addEventListener('lg:anchor', function () { if (openId !== c.id) toggle(c.id, true); });
      cardEls[c.id] = card;
      return card;
    }

    function fill(card) {
      var c = card._case, body = card._body;
      var pipeHost = h('div', { class: 'lg-case-pipe' });
      var cap = h('p', { class: 'lg-caption' }, 'The request stops at the ' + STAGE_NAME[c.stage].toLowerCase() + '.');
      var bPlay = h('button', { type: 'button', class: 'lg-btn icon-only primary', 'aria-label': 'Pause' }, icon('pause'));
      var bRe = h('button', { type: 'button', class: 'lg-btn icon-only', 'aria-label': 'Replay', title: 'Replay' }, icon('rotate-ccw'));
      var top = h('div', { class: 'lg-case-top' }, cap, h('div', { class: 'lg-transport' }, bRe, bPlay));
      body.appendChild(h('div', { class: 'lg-case-stage' }, top, pipeHost));

      var cols = h('div', { class: 'lg-case-cols' });
      var left = h('div');
      left.appendChild(h('div', { class: 'lg-res-sec' }, h('span', { class: 'lg-lbl', text: 'The client sees' }), h('p', null, h('b', { text: c.sees.text }))));
      left.appendChild(h('div', { class: 'lg-res-sec' }, h('span', { class: 'lg-lbl', text: 'Usual cause' }), h('p', { text: c.why })));
      left.appendChild(h('div', { class: 'lg-res-sec' }, h('span', { class: 'lg-lbl', text: 'Fix' }), h('ol', { class: 'lg-steps' }, c.fix.map(function (f) { return h('li', { text: f }); }))));
      if (c.note) left.appendChild(h('p', { class: 'lg-note' }, icon('info'), h('span', { text: c.note })));
      var right = h('div');
      var extras = c.id === 'ref-not-permitted' ? [c, C.byId['ref-not-permitted-listener']] : [c];
      right.appendChild(h('span', { class: 'lg-lbl', text: 'What status says' }));
      extras.forEach(function (x, i) {
        if (i === 1) right.appendChild(h('p', { class: 'lg-muted small', text: 'The same reason on a Gateway listener (a certificate in another namespace):' }));
        if (!x.cond.length) right.appendChild(h('p', { class: 'lg-muted', text: 'No condition reports this. Everything the Gateway API tracks is healthy, so the cause is outside the API objects.' }));
        x.cond.forEach(function (k) {
          right.appendChild(h('div', { class: 'lg-cond' },
            h('div', { class: 'lg-cond-obj mono', text: k.obj }),
            h('div', { class: 'lg-cond-main' }, h('span', { class: 'lg-cond-type mono', text: k.type }), h('span', { class: 'lg-badge ' + (k.status === 'True' ? 'ok' : k.status === 'False' ? 'bad' : 'warn'), text: k.status }), h('b', { class: 'mono', text: k.reason })),
            h('div', { class: 'lg-cond-msg mono', text: k.message }),
            h('span', { class: 'lg-cond-src', text: k.real ? 'Message from Envoy Gateway on the dev cluster' : 'Example message: wording differs between controllers' })));
        });
      });
      right.appendChild(h('span', { class: 'lg-lbl lg-gap', text: 'Confirm with' }));
      right.appendChild(A.code(c.confirm.join('\n'), { title: 'kubectl', compact: true }));
      extras.forEach(function (x) {
        (x.yaml || []).forEach(function (y) {
          right.appendChild(h('span', { class: 'lg-lbl lg-gap', text: y.title }));
          right.appendChild(A.code(Y.troubleshooting[y.lines].join('\n'), { title: 'YAML', compact: true }));
        });
      });
      cols.appendChild(left); cols.appendChild(right);
      body.appendChild(cols);

      /* pipeline */
      var info = [{ sub: 'curl' }, { sub: 'edge · envoy', kind: 'Gateway' }, { sub: c.stage === 2 && c.sees.tls ? ':443 · HTTPS' : ':80 · HTTP', kind: 'listeners[]' }, { sub: 'shop.example.com /orders', kind: 'HTTPRoute' }, { sub: 'Service orders:8080', kind: 'backendRefs[]' }, { sub: '×3 ready' }];
      pipe = GL.Pipeline.create(pipeHost, {
        A: A, compact: true, label: 'Where the request stops',
        onStep: function (s) { if (s.text) cap.textContent = s.text; },
        onState: function (st) {
          bPlay.replaceChildren(icon(st.playing ? 'pause' : (st.finished ? 'rotate-ccw' : 'play')));
          bPlay.setAttribute('aria-label', st.playing ? 'Pause' : (st.finished ? 'Play again' : 'Play'));
        }
      });
      pipe.setNodes(['Client', 'Gateway', 'Listener', 'Route', 'Backend', 'Pod'].map(function (n, i) { return Object.assign({ title: n }, info[i]); }));
      var enc = c.stage === 2 && c.sees.tls;
      pipe.setEnc([false, false, false, false, false]);
      pipe.load(timeline(c));
      bPlay.addEventListener('click', function () { if (pipe.finished) pipe.replay(); else pipe.toggle(); });
      bRe.addEventListener('click', function () { pipe.replay(); });
      if (A.reduced()) { cap.textContent = 'Reduced motion is on. Press Play to step through.'; pipe.pause(); }
      else pipe.replay();
    }

    function timeline(c) {
      var T = [], st = c.stage, code = c.sees.code ? String(c.sees.code) : (c.sees.tls ? 'TLS' : 'RST');
      function hop(a, b, label, tone, text, extra) { var s = { k: 'hop', a: a, b: b, label: label, tone: tone, ms: a < b ? 520 : 380, text: text }; if (extra) for (var k in extra) s[k] = extra[k]; T.push(s); }
      function at(n, text, o) { var s = { k: 'at', n: n, ms: 650, tone: 'info', text: text }; if (o) for (var k in o) s[k] = o[k]; T.push(s); }
      var names = ['The client', 'The Gateway proxy', 'The listener', 'The route', 'The backend Service', 'The Pod'];
      if (st === 1 && c.sees.drop) {
        hop(0, 1, 'GET', 'req', 'The client sends a request to the Gateway address.', { drop: true, ms: 800 });
        at(1, 'Nothing answers here. ' + c.title + '.', { tone: 'fail', pop: '✗', ms: 900 });
        at(0, 'The client sees: ' + c.sees.text + '.', { tone: 'fail', pop: 'timeout', ms: 1000 });
        return T;
      }
      for (var i = 0; i < st; i++) {
        hop(i, i + 1, i === 0 ? 'GET' : 'GET', 'req', i === 0 ? 'The client sends the request.' : null);
        if (i + 1 < st) at(i + 1, names[i + 1] + ' passes the request on.', { ms: 380 });
      }
      at(st, c.title + '. ' + c.why.split('. ')[0] + '.', { tone: 'fail', pop: code === 'RST' ? 'reset' : code === 'TLS' ? 'TLS alert' : code, ms: 1400 });
      for (var j = st; j > 0; j--) hop(j, j - 1, code, 'fail', j === st ? 'The error goes back to the client.' : null);
      at(0, 'The client sees: ' + c.sees.text + '.', { tone: 'fail', pop: code, ms: 1100 });
      return T;
    }

    function toggle(id, force) {
      var card = cardEls[id]; if (!card) return;
      if (openId === id && !force) { closeCard(); return; }
      closeCard();
      openId = id; openCard = card;
      card.classList.add('open');
      card._head.setAttribute('aria-expanded', 'true');
      card._body.hidden = false;
      if (!card._built) { A.clear(card._body); }
      fill(card);
      A.announce(card._case.title + ' opened');
    }
    function closeCard() {
      if (!openCard) return;
      if (pipe) { pipe.destroy(); pipe = null; }
      openCard.classList.remove('open');
      openCard._head.setAttribute('aria-expanded', 'false');
      A.clear(openCard._body); openCard._body.hidden = true;
      openCard = null; openId = null;
    }

    function renderList() {
      closeCard();
      A.clear(listHost);
      var v = visible();
      countEl.textContent = filter === 'all' ? v.length + ' cases, ordered by the hop where the request stops.' : v.length + ' case' + (v.length === 1 ? '' : 's') + ' can produce this symptom. Open one to see where the request stops.';
      v.forEach(function (c) { listHost.appendChild(cardEls[c.id] || buildCard(c)); });
    }
    cases.forEach(buildCard);
    renderList();

    return {
      anchor: function (a) {
        var id = a === 'ref-not-permitted-listener' ? 'ref-not-permitted' : a;
        if (!cardEls[id]) return;
        if (visible().indexOf(cardEls[id]._case) < 0) { filter = 'all'; symBtns.forEach(function (x) { x.setAttribute('aria-checked', String(x.dataset.id === 'all')); }); renderList(); }
      },
      cleanup: function () { closeCard(); }
    };
  });
})();
