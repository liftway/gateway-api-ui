/* Gateway API guide: core.
   Defines window.GatewayLearn = { mount(el, ctx), navigate(topic, anchor), update(ctx), topics }.
   Topic modules (flow.js, objects.js, ...) are loaded on demand from /learn/ and register themselves.
   Everything in the guide is static content written for this page. Nothing here reads or changes the cluster,
   except GET /api/capabilities in the Capabilities topic. */
(function () {
  'use strict';

  var GATEWAY_API = 'v1.7.0';
  var ENVOY_GATEWAY = 'v1.10';

  var TOPICS = [
    { id: 'request-flow', title: 'Request flow', icon: 'route', file: 'flow.js', deps: ['yaml.js', 'cases.js', 'pipeline.js'],
      blurb: 'Follow one request from the client to a Pod, then break each hop on purpose.' },
    { id: 'objects', title: 'Objects and roles', icon: 'layers', file: 'objects.js',
      blurb: 'The resource model, who owns what, and how routes and backends cross namespaces.' },
    { id: 'choosing', title: 'Choosing', icon: 'compass', file: 'choosing.js',
      blurb: 'Which route kind for which traffic, and how Gateway API compares with Ingress.' },
    { id: 'traffic-splitting', title: 'Traffic splitting', icon: 'split', file: 'split.js',
      blurb: 'A lab for weights, canaries, header routing and mirroring, with live YAML.' },
    { id: 'capabilities', title: 'Capabilities', icon: 'list-checks', file: 'capabilities.js',
      blurb: 'Support levels, release channels and what this cluster has installed.' },
    { id: 'troubleshooting', title: 'Troubleshooting', icon: 'bug', file: 'troubleshoot.js', deps: ['yaml.js', 'cases.js', 'pipeline.js'],
      blurb: 'Start from the symptom or the condition reason and find the hop that failed.' }
  ];

  var state = { el: null, ctx: {}, topic: null, view: null, cleanup: null, live: null, token: 0, loaded: {}, registry: {} };

  /* ------------------------------------------------------------------ helpers */

  function h(tag, props) {
    var el = document.createElement(tag);
    if (props) {
      for (var k in props) {
        var v = props[k];
        if (v === null || v === undefined || v === false) continue;
        if (k === 'class') el.className = v;
        else if (k === 'text') el.textContent = v;
        else if (k === 'style' && typeof v === 'object') { for (var s in v) el.style.setProperty(s, v[s]); }
        else if (k === 'dataset') { for (var d in v) el.dataset[d] = v[d]; }
        else if (k.slice(0, 2) === 'on' && typeof v === 'function') el.addEventListener(k.slice(2), v);
        else if (v === true) el.setAttribute(k, '');
        else el.setAttribute(k, v);
      }
    }
    for (var i = 2; i < arguments.length; i++) append(el, arguments[i]);
    return el;
  }
  function append(el, c) {
    if (c === null || c === undefined || c === false) return;
    if (Array.isArray(c)) { c.forEach(function (x) { append(el, x); }); return; }
    el.appendChild(c.nodeType ? c : document.createTextNode(String(c)));
  }
  function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); return el; }

  function icon(name, cls) {
    return h('span', { class: 'icon' + (cls ? ' ' + cls : ''), style: { '--icon': 'url(/icons/' + name + '.svg)' }, 'aria-hidden': 'true' });
  }

  var rmq = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : { matches: false };
  function reduced() { return !!rmq.matches; }

  /* One polite live region for the whole guide. Messages are debounced so a burst of state changes
     reads as one announcement. */
  var liveTimer = null;
  function announce(msg) {
    if (!state.live) return;
    clearTimeout(liveTimer);
    liveTimer = setTimeout(function () { state.live.textContent = ''; setTimeout(function () { state.live.textContent = msg; }, 30); }, 250);
  }

  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).catch(function () { return fallbackCopy(text); });
    }
    return fallbackCopy(text);
  }
  function fallbackCopy(text) {
    return new Promise(function (resolve, reject) {
      var ta = h('textarea', { style: { position: 'fixed', opacity: '0', top: '0' }, 'aria-hidden': 'true' });
      ta.value = text; document.body.appendChild(ta); ta.select();
      var ok = false; try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
      document.body.removeChild(ta);
      ok ? resolve() : reject(new Error('copy failed'));
    });
  }

  /* ------------------------------------------------------------- YAML display */

  var RE_KV = /^(\s*)(- )?((?:"[^"]*"|'[^']*'|[A-Za-z0-9_.\/\-]+)):(?:(\s+)(.*))?$/;
  function valueSpan(v) {
    var cls = 'y-str';
    if (/^(true|false|null|~)$/.test(v)) cls = 'y-bool';
    else if (/^-?\d+(\.\d+)?$/.test(v)) cls = 'y-num';
    else if (/^["']/.test(v)) cls = 'y-str';
    return h('span', { class: cls, text: v });
  }
  function highlightLine(line) {
    var frag = document.createDocumentFragment();
    var cm = /^(\s*)(#.*)$/.exec(line);
    if (cm) { frag.appendChild(document.createTextNode(cm[1])); frag.appendChild(h('span', { class: 'y-com', text: cm[2] })); return frag; }
    var m = RE_KV.exec(line);
    if (m) {
      frag.appendChild(document.createTextNode(m[1]));
      if (m[2]) frag.appendChild(h('span', { class: 'y-dash', text: '- ' }));
      frag.appendChild(h('span', { class: 'y-key', text: m[3] }));
      frag.appendChild(h('span', { class: 'y-dash', text: ':' }));
      if (m[5] !== undefined && m[5] !== '') {
        frag.appendChild(document.createTextNode(m[4]));
        var val = m[5], tail = '';
        var c = /^(.*?)(\s+#.*)$/.exec(val);
        if (c && !/^["']/.test(val)) { val = c[1]; tail = c[2]; }
        frag.appendChild(valueSpan(val));
        if (tail) frag.appendChild(h('span', { class: 'y-com', text: tail }));
      }
      return frag;
    }
    var li = /^(\s*)- (.*)$/.exec(line);
    if (li) {
      frag.appendChild(document.createTextNode(li[1]));
      frag.appendChild(h('span', { class: 'y-dash', text: '- ' }));
      frag.appendChild(valueSpan(li[2]));
      return frag;
    }
    frag.appendChild(document.createTextNode(line));
    return frag;
  }

  /* code(source, opts): the dark log-style panel with a Copy button.
     source is a string or an array of { t: text, f: tag } lines; tagged lines can be highlighted with hot(tag). */
  function code(source, opts) {
    opts = opts || {};
    var lines = Array.isArray(source) ? source : String(source).replace(/\n$/, '').split('\n').map(function (t) { return { t: t }; });
    var plain = lines.map(function (l) { return l.t; }).join('\n');
    var pre = h('pre', { class: 'lg-code-pre', tabindex: '0', 'aria-label': (opts.title || 'Code') + ' (read-only)' });
    var codeEl = h('code');
    var lineEls = lines.map(function (l, i) {
      var row = h('span', { class: 'lg-line' });
      row.appendChild(highlightLine(l.t));
      if (l.f) row.dataset.f = l.f;
      codeEl.appendChild(row);
      return row;
    });
    pre.appendChild(codeEl);
    var btn = h('button', { class: 'lg-copy', type: 'button', 'aria-label': 'Copy ' + (opts.title || 'code') },
      icon('copy'), h('span', { text: 'Copy' }));
    var label = btn.lastChild;
    var timer = null;
    btn.addEventListener('click', function () {
      copyText(plain).then(function () {
        label.textContent = 'Copied'; btn.classList.add('done'); announce('Copied to clipboard');
      }, function () { label.textContent = 'Select and copy'; }).then(function () {
        clearTimeout(timer); timer = setTimeout(function () { label.textContent = 'Copy'; btn.classList.remove('done'); }, 1600);
      });
    });
    var head = h('div', { class: 'lg-code-head' },
      h('span', { class: 'lg-code-title mono', text: opts.title || 'YAML' }),
      opts.badge || null,
      h('span', { class: 'lg-code-actions' }, opts.actions || null, btn));
    // shell commands wrap (hanging indent, copied text is unchanged); YAML keeps its exact columns and scrolls
    var shell = lines.some(function (l) { return /^(kubectl|curl|openssl)\b/.test(l.t); });
    var box = h('figure', { class: 'lg-code' + (opts.compact ? ' compact' : '') + (shell ? ' wrap' : '') }, head, pre);
    /* hot(tag, keep): flash the lines tagged `tag`; with keep they also stay marked until the next call. */
    box.hot = function (tag, keep) {
      lineEls.forEach(function (r) {
        r.classList.remove('hot', 'kept');
        if (tag && r.dataset.f === tag) { void r.offsetWidth; if (!reduced()) r.classList.add('hot'); if (keep) r.classList.add('kept'); }
      });
    };
    box.has = function (tag) { return lineEls.some(function (r) { return r.dataset.f === tag; }); };
    box.plain = plain;
    return box;
  }

  /* badge(kind, text): support-level chips. kinds: std, exp, impl, core, ext, ok, bad, warn, info */
  function badge(kind, text, title) {
    return h('span', { class: 'lg-badge ' + kind, title: title || null, text: text });
  }

  /* An API note: states which API a capability uses and its channel / support level. */
  function apiBadges(a) {
    var out = [];
    if (a.impl) out.push(badge('impl', 'Implementation-specific', 'Defined by the controller, not by the Gateway API. Other controllers use different resources.'));
    else {
      out.push(badge(a.channel === 'Experimental' ? 'exp' : 'std', a.channel === 'Experimental' ? 'Experimental channel' : 'Standard channel',
        a.channel === 'Experimental' ? 'Only in the Experimental release channel. No compatibility guarantees.' : 'In the Standard release channel.'));
      if (a.level) out.push(badge(a.level === 'Core' ? 'core' : 'ext', a.level, a.level === 'Core' ? 'Core: every conformant implementation supports it.' : 'Extended: portable, but support is optional. Check supportedFeatures.'));
    }
    if (a.since) out.push(badge('plain', 'since ' + a.since));
    return out;
  }

  function sampleNote() {
    return h('p', { class: 'lg-sample' }, icon('info'), h('span', { text: 'Sample data. Nothing here changes your cluster.' }));
  }

  /* segmented(): a radio-group style segmented control. */
  function segmented(items, value, onChange, label) {
    var wrap = h('div', { class: 'lg-seg', role: 'radiogroup', 'aria-label': label });
    var btns = items.map(function (it) {
      var b = h('button', { type: 'button', class: 'lg-seg-btn', role: 'radio', 'aria-checked': String(it.id === value), tabindex: it.id === value ? '0' : '-1', dataset: { id: it.id } },
        it.icon ? icon(it.icon) : null, h('span', { text: it.label }));
      if (it.disabled) b.disabled = true;
      b.addEventListener('click', function () { set(it.id, true); });
      return b;
    });
    var current = value;
    function set(id, fire) {
      current = id;
      btns.forEach(function (b) { var on = b.dataset.id === id; b.setAttribute('aria-checked', String(on)); b.tabIndex = on ? 0 : -1; });
      if (fire) onChange(id);
    }
    wrap.addEventListener('keydown', function (e) {
      var k = e.key; if (k !== 'ArrowRight' && k !== 'ArrowLeft' && k !== 'ArrowDown' && k !== 'ArrowUp' && k !== 'Home' && k !== 'End') return;
      var enabled = btns.filter(function (b) { return !b.disabled; });
      var i = enabled.findIndex(function (b) { return b.dataset.id === current; });
      if (k === 'Home') i = 0; else if (k === 'End') i = enabled.length - 1;
      else i = (i + (k === 'ArrowRight' || k === 'ArrowDown' ? 1 : -1) + enabled.length) % enabled.length;
      e.preventDefault(); set(enabled[i].dataset.id, true); enabled[i].focus();
    });
    btns.forEach(function (b) { wrap.appendChild(b); });
    wrap.set = function (id) { set(id, false); };
    return wrap;
  }

  /* Tiny animation clock used by topics: runs fn(dt) per frame until stopped. */
  function ticker(fn) {
    var raf = 0, last = 0, on = false;
    function frame(t) { if (!on) return; var dt = last ? Math.min(t - last, 64) : 16; last = t; fn(dt, t); raf = requestAnimationFrame(frame); }
    return { start: function () { if (on) return; on = true; last = 0; raf = requestAnimationFrame(frame); }, stop: function () { on = false; cancelAnimationFrame(raf); } };
  }

  /* ----------------------------------------------------------------- shell */

  function topicById(id) { for (var i = 0; i < TOPICS.length; i++) if (TOPICS[i].id === id) return TOPICS[i]; return null; }

  function go(topic, anchor) {
    var hash = '#/learn' + (topic ? '/' + topic : '') + (anchor ? '/' + anchor : '');
    if (state.ctx && state.ctx.navigate) state.ctx.navigate(hash);
    else location.hash = hash;
  }

  function buildShell() {
    var el = clear(state.el);
    el.classList.add('learn');
    state.live = h('div', { class: 'sr-only', role: 'status', 'aria-live': 'polite', 'aria-atomic': 'true' });
    var tabs = h('nav', { class: 'lg-tabs', 'aria-label': 'Guide topics' });
    var list = h('div', { class: 'lg-tabs-scroll' });
    TOPICS.forEach(function (t, i) {
      list.appendChild(h('a', { class: 'lg-tab', href: '#/learn/' + t.id, dataset: { topic: t.id } },
        h('span', { class: 'lg-tab-n', text: String(i + 1) }), icon(t.icon), h('span', { text: t.title })));
    });
    tabs.appendChild(list);
    state.tabs = tabs;
    state.head = h('header', { class: 'lg-hero' },
      h('div', { class: 'lg-hero-copy' },
        h('span', { class: 'lg-eyebrow', text: 'Guide · Gateway API ' + GATEWAY_API }),
        h('h1', { text: 'Learn the Gateway API' })),
      sampleNote());
    state.body = h('div', { class: 'lg-body' });
    state.foot = h('footer', { class: 'lg-foot' });
    el.appendChild(state.live);
    el.appendChild(state.head);
    el.appendChild(tabs);
    el.appendChild(state.body);
    el.appendChild(state.foot);
  }

  function buildFooter(topic) {
    var i = TOPICS.indexOf(topic);
    var prev = TOPICS[i - 1], next = TOPICS[i + 1];
    clear(state.foot);
    var pn = h('div', { class: 'lg-pn' });
    pn.appendChild(prev ? h('a', { class: 'lg-pn-link prev', href: '#/learn/' + prev.id }, icon('arrow-right', 'flip'), h('span', null, h('small', { text: 'Previous' }), h('b', { text: prev.title }))) : h('span'));
    pn.appendChild(next ? h('a', { class: 'lg-pn-link next', href: '#/learn/' + next.id }, h('span', null, h('small', { text: 'Next' }), h('b', { text: next.title })), icon('arrow-right')) : h('span'));
    state.foot.appendChild(pn);
    state.foot.appendChild(h('p', { class: 'lg-version' },
      'Written against Gateway API ' + GATEWAY_API + ' and Envoy Gateway ' + ENVOY_GATEWAY + '. Where a feature depends on the version, the text says "since v1.x". Sources: ',
      h('span', { class: 'mono', text: 'gateway-api.sigs.k8s.io' }), ' and ', h('span', { class: 'mono', text: 'gateway.envoyproxy.io' }), '.'));
  }

  function markTabs(id) {
    var links = state.tabs.querySelectorAll('.lg-tab');
    Array.prototype.forEach.call(links, function (a) {
      var on = a.dataset.topic === id;
      if (on) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
      if (on && state.tabs.scrollWidth > state.tabs.clientWidth) {
        var sc = a.parentNode, left = a.offsetLeft - 16;
        if (sc.scrollTo) sc.scrollTo({ left: left, behavior: reduced() ? 'auto' : 'smooth' }); else sc.scrollLeft = left;
      }
    });
  }

  function loadScript(file) {
    if (state.loaded[file]) return state.loaded[file];
    state.loaded[file] = new Promise(function (resolve, reject) {
      var s = document.createElement('script');
      s.src = '/learn/' + file; s.onload = resolve; s.onerror = function () { delete state.loaded[file]; reject(new Error('Could not load ' + file)); };
      document.head.appendChild(s);
    });
    return state.loaded[file];
  }

  function api() {
    return { h: h, icon: icon, code: code, badge: badge, apiBadges: apiBadges, segmented: segmented, announce: announce, reduced: reduced,
      ticker: ticker, go: go, copyText: copyText, sampleNote: sampleNote, ctx: state.ctx, gatewayApi: GATEWAY_API, envoyGateway: ENVOY_GATEWAY,
      yaml: window.GatewayLearn.yaml || {}, clear: clear };
  }

  function showTopic(topic, anchor) {
    var tok = ++state.token;
    var change = state.rendered !== topic.id;
    if (change && state.topic !== topic.id) {
      if (state.cleanup) { try { state.cleanup(); } catch (e) { /* ignore */ } state.cleanup = null; }
      clear(state.body);
      state.body.appendChild(h('div', { class: 'lg-loading', role: 'status' }, 'Loading…'));
      state.topic = topic.id;
      markTabs(topic.id);
      buildFooter(topic);
      document.title = topic.title + ' · Learn · Gateway API';
    }
    var needed = (topic.deps || ['yaml.js']).concat([topic.file]).map(loadScript);
    Promise.all(needed).then(function () {
      if (tok !== state.token) return;
      var mod = state.registry[topic.id];
      if (change) {
        var wrap = h('section', { class: 'lg-topic', 'aria-labelledby': 'lg-topic-h' },
          h('div', { class: 'lg-topic-head' }, h('h2', { id: 'lg-topic-h', text: topic.title }), h('p', { text: topic.blurb })));
        clear(state.body); state.body.appendChild(wrap);
        state.rendered = topic.id;
        var res = mod(wrap, api());
        state.cleanup = (res && res.cleanup) || null;
        state.view = res || {};
        announce(topic.title + ' guide opened');
      }
      scrollToAnchor(anchor, change);
    }, function (err) {
      clear(state.body);
      state.body.appendChild(h('div', { class: 'lg-error', role: 'alert' }, 'Could not load this topic. ' + err.message));
    });
  }

  function scrollToAnchor(anchor, fresh) {
    if (!anchor) { if (fresh) topOfGuide(); return; }
    var view = state.view || {};
    if (view.anchor) { try { view.anchor(anchor); } catch (e) { /* ignore */ } }
    requestAnimationFrame(function () {
      var target = state.body.querySelector('[data-anchor="' + anchor.replace(/"/g, '') + '"]');
      if (!target) { if (fresh) topOfGuide(); return; }
      target.dispatchEvent(new CustomEvent('lg:anchor', { bubbles: false }));
      target.scrollIntoView({ block: 'start', behavior: reduced() ? 'auto' : 'smooth' });
      target.classList.remove('lg-flash'); void target.offsetWidth; target.classList.add('lg-flash');
    });
  }
  function topOfGuide() {
    window.scrollTo({ top: 0, behavior: 'auto' });
  }

  /* ------------------------------------------------------------- public API */

  var GL = window.GatewayLearn = window.GatewayLearn || {};
  GL.topics = TOPICS.map(function (t) { return { id: t.id, title: t.title, blurb: t.blurb, icon: t.icon }; });
  GL.release = GATEWAY_API;
  GL.register = function (id, fn) { state.registry[id] = fn; };
  GL.mount = function (el, ctx) {
    state.ctx = ctx || {}; state.el = el; state.topic = null; state.rendered = null; state.token++;
    buildShell();
  };
  GL.update = function (ctx) { state.ctx = ctx || state.ctx; if (state.view && state.view.ctx) state.view.ctx(state.ctx); };
  GL.navigate = function (topic, anchor) {
    if (!state.el) return;
    var t = topicById(topic) || (state.topic && !topic ? topicById(state.topic) : null) || TOPICS[0];
    showTopic(t, anchor);
  };
  GL.go = go;
})();
