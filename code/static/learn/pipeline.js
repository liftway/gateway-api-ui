/* Gateway API guide: the animated request pipeline (shared by Request flow and Troubleshooting).
   Client -> Gateway -> Listener -> Route -> Backend -> Pod, with a packet that travels along it and back.
   Layout is plain HTML/CSS; the packet is moved with the Web Animations API (transform only, so no layout work per frame).
   A timeline is a list of steps; the player can play, pause, step, replay and change speed at any point. */
(function () {
  'use strict';
  var GL = window.GatewayLearn = window.GatewayLearn || {};

  var STAGES = [
    { id: 'client', icon: 'user-round', name: 'Client' },
    { id: 'gateway', icon: 'door-open', name: 'Gateway' },
    { id: 'listener', icon: 'plug', name: 'Listener' },
    { id: 'route', icon: 'route', name: 'Route' },
    { id: 'backend', icon: 'server', name: 'Backend' },
    { id: 'pod', icon: 'box', name: 'Pod' }
  ];

  GL.Pipeline = { STAGES: STAGES, create: create };

  /* Step kinds:
       { k:'hop', a, b, label, tone:'req'|'res'|'fail'|'warn', ms, drop? }  packet moves from stage a to stage b
       { k:'at', n, ms, tone:'info'|'ok'|'fail'|'warn', pop?, ping?, meter? }  stage n works on the request
       { k:'ghost', ms, text }                                              mirrored copy goes to the mirror target
     Every step may carry text (caption) and log (trace line); the owner renders those in onStep. */
  function create(root, opts) {
    var A = opts.A, h = A.h, icon = A.icon;
    var steps = [], idx = -1, playing = false, speed = 1, token = 0, inflight = false, stopAfter = false, finished = false;
    var curAnims = [], laneAnims = [], nodeEls = [], colEls = [], linkEls = [], laneEls = [];
    var attachments = {};
    var vertical = false;

    /* ---------- DOM ---------- */
    var stage = h('div', { class: 'lg-flow', role: 'group', 'aria-label': opts.label || 'Request pipeline' });
    var packet = h('div', { class: 'lg-packet', 'aria-hidden': 'true' }, h('span', { class: 'lg-dot' }), h('span', { class: 'lg-plabel' }));
    var ghost = h('div', { class: 'lg-packet ghost', 'aria-hidden': 'true' }, h('span', { class: 'lg-dot' }), h('span', { class: 'lg-plabel', text: 'copy' }));
    var meterEls = {};
    var timeline = h('div', { class: 'lg-flow-track' });
    STAGES.forEach(function (s, i) {
      var sub = h('span', { class: 'lg-node-sub mono' });
      var title = h('b', { text: s.name });
      var kind = h('span', { class: 'lg-node-kind mono' });
      var attach = h('ul', { class: 'lg-attach', 'aria-label': s.name + ' configuration' });
      var pop = h('span', { class: 'lg-pop', 'aria-hidden': 'true' });
      var meter = h('div', { class: 'lg-meter', hidden: true }, h('span', { class: 'lg-meter-bar' }), h('span', { class: 'lg-meter-text mono' }));
      var head = h('div', { class: 'lg-node-head' }, h('span', { class: 'lg-node-ico' }, icon(s.icon)), title);
      var node = h('div', { class: 'lg-node', dataset: { stage: s.id } }, head, sub, kind, attach, meter, pop);
      node._p = { title: title, sub: sub, kind: kind, attach: attach, pop: pop, head: head, meter: meter };
      var col = h('div', { class: 'lg-col', dataset: { stage: s.id } }, node);
      nodeEls.push(node); colEls.push(col);
      timeline.appendChild(col);
      if (i < STAGES.length - 1) {
        var req = h('span', { class: 'lg-lane req' }, h('span', { class: 'lg-lane-fill' }));
        var res = h('span', { class: 'lg-lane res' }, h('span', { class: 'lg-lane-fill' }));
        var lock = h('span', { class: 'lg-lock', title: 'Encrypted on this leg' }, icon('lock'), h('span', { class: 'sr-only', text: 'Encrypted' }));
        var link = h('div', { class: 'lg-link', dataset: { link: String(i) } }, req, res, lock);
        linkEls.push(link); laneEls.push({ req: req, res: res });
        timeline.appendChild(link);
      }
    });
    /* Mirror target sits in the Route column, below the route card. */
    var mirrorNode = h('div', { class: 'lg-node lg-mirror', hidden: true, dataset: { stage: 'mirror' } },
      h('div', { class: 'lg-node-head' }, h('span', { class: 'lg-node-ico' }, icon('copy-plus')), h('b', { text: 'Mirror target' })),
      h('span', { class: 'lg-node-sub mono' }),
      h('span', { class: 'lg-pop', 'aria-hidden': 'true' }));
    mirrorNode._p = { sub: mirrorNode.querySelector('.lg-node-sub'), pop: mirrorNode.querySelector('.lg-pop'), head: mirrorNode.querySelector('.lg-node-head') };
    colEls[3].appendChild(mirrorNode);
    stage.appendChild(timeline);
    stage.appendChild(packet);
    stage.appendChild(ghost);
    root.appendChild(stage);

    var scratch = h('span', { class: 'lg-scratch', 'aria-hidden': 'true' });
    stage.appendChild(scratch);

    /* ---------- layout mode ---------- */
    function applyMode() {
      var w = stage.clientWidth;
      var v = w > 0 && w < (opts.compact ? 780 : 900);
      if (v !== vertical || !stage.classList.contains('mode-set')) {
        vertical = v; stage.classList.toggle('lg-vert', v); stage.classList.add('mode-set');
      }
      if (idx >= 0 && !playing && packetPos) placePacket(packetPos);
    }
    var packetPos = null;
    var ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(function () { applyMode(); }) : null;
    if (ro) ro.observe(stage); else window.addEventListener('resize', applyMode);
    applyMode();

    function rel(el) {
      var r = el.getBoundingClientRect(), s = stage.getBoundingClientRect();
      return { l: r.left - s.left, t: r.top - s.top, w: r.width, h: r.height, cx: r.left - s.left + r.width / 2, cy: r.top - s.top + r.height / 2 };
    }
    function lanePoints(i, dir) {
      var r = rel(laneEls[i][dir === 'res' ? 'res' : 'req']);
      var a, b;
      if (vertical) { a = { x: r.cx, y: r.t }; b = { x: r.cx, y: r.t + r.h }; }
      else { a = { x: r.l, y: r.cy }; b = { x: r.l + r.w, y: r.cy }; }
      return dir === 'res' ? { from: b, to: a } : { from: a, to: b };
    }
    function placePacket(p) { packet.style.transform = 'translate(' + p.x + 'px,' + p.y + 'px)'; }

    function setPacketLook(label, tone) {
      packet.querySelector('.lg-plabel').textContent = label || '';
      packet.className = 'lg-packet tone-' + (tone || 'req');
    }

    /* ---------- node content ---------- */
    function setNodes(info) {
      info.forEach(function (n, i) {
        var p = nodeEls[i]._p;
        if (n.title) p.title.textContent = n.title;
        p.sub.textContent = n.sub || '';
        p.kind.textContent = n.kind || '';
        p.kind.hidden = !n.kind;
      });
    }
    function setMirror(on, sub) {
      mirrorNode.hidden = !on;
      if (sub) mirrorNode._p.sub.textContent = sub;
    }
    function setEnc(list) {
      linkEls.forEach(function (l, i) { l.classList.toggle('enc', !!list[i]); });
    }
    /* attachments: the visible marker on the object a setting is configured on */
    function attach(n, id, o) {
      if (attachments[id]) detach(id, true);
      var li = h('li', { class: 'lg-att tone-' + (o.tone || 'plain') + (o.impl ? ' impl' : ''), dataset: { att: id } },
        o.icon ? icon(o.icon) : null, h('span', { class: 'lg-att-t' }, h('b', { text: o.text }), o.sub ? h('small', { class: 'mono', text: o.sub }) : null));
      nodeEls[n]._p.attach.appendChild(li);
      attachments[id] = { el: li, n: n };
      if (!A.reduced() && !o.quiet) li.classList.add('enter');
    }
    function detach(id, quiet) {
      var a = attachments[id]; if (!a) return;
      var el = a.el; delete attachments[id];
      if (quiet || A.reduced()) { el.remove(); return; }
      el.classList.add('leave'); setTimeout(function () { el.remove(); }, 220);
    }
    function clearAttachments() { Object.keys(attachments).forEach(function (id) { detach(id, true); }); }
    function ping(id) {
      var a = attachments[id]; if (!a) return;
      a.el.classList.remove('ping'); void a.el.offsetWidth; a.el.classList.add('ping');
    }


    /* ---------- emphasis: where something was just added or removed ---------- */
    var emph = { n: -1, att: null };
    function clearEmphasis() {
      nodeEls.concat([mirrorNode]).forEach(function (n) { n.classList.remove('just', 'just-removed', 'pulse'); });
      Object.keys(attachments).forEach(function (id) { attachments[id].el.classList.remove('just', 'pulse'); });
      emph = { n: -1, att: null };
    }
    /* o = { n: node index, att: attachment id | null, removed: bool, pulse: bool }. The outline stays until the next call;
       the pulse is a one-off and is skipped under reduced motion. */
    function emphasize(o) {
      clearEmphasis();
      if (!o || o.n === undefined || o.n < 0) return;
      emph = { n: o.n, att: o.att || null };
      var node = nodeEls[o.n];
      node.classList.add(o.removed ? 'just-removed' : 'just');
      var a = o.att && attachments[o.att];
      if (a) a.el.classList.add('just');
      if (o.mirror) mirrorNode.classList.add('just');
      if (o.pulse && !A.reduced()) {
        [node, a && a.el, o.mirror && mirrorNode].forEach(function (el) {
          if (!el) return;
          el.classList.remove('pulse'); void el.offsetWidth; el.classList.add('pulse');
          setTimeout(function () { el.classList.remove('pulse'); }, 1500);
        });
      }
    }

    /* ---------- instant state (used to show a step without playing it) ---------- */
    function applyInstant(s, isLast) {
      var horiz = !vertical;
      if (s.k === 'hop') {
        var pts = lanePoints(Math.min(s.a, s.b), s.a < s.b ? 'req' : 'res');
        var dir = s.a < s.b ? 'req' : 'res', li = Math.min(s.a, s.b);
        var lane = laneEls[li][dir], fillEl = lane.firstChild;
        fillEl.style.transformOrigin = horiz ? (dir === 'req' ? '0 50%' : '100% 50%') : (dir === 'req' ? '50% 0' : '50% 100%');
        var sc = s.drop ? 0.55 : 1;
        lane.classList.toggle('fail', s.tone === 'fail' || !!s.drop);
        lane.classList.toggle('warn', s.tone === 'warn');
        var f = fillEl.animate([{ transform: horiz ? 'scaleX(' + sc + ')' : 'scaleY(' + sc + ')' }, { transform: horiz ? 'scaleX(' + sc + ')' : 'scaleY(' + sc + ')' }], { duration: 1, fill: 'forwards' });
        laneAnims.push(f);
        linkEls[li].classList.add(dir === 'req' ? 'lit-req' : 'lit-res');
        nodeEls[s.a].classList.remove('is-active');
        if (isLast && !s.drop) {
          setPacketLook(s.label, s.tone || (dir === 'req' ? 'req' : 'res'));
          placePacket(pts.to); packetPos = pts.to; packet.style.opacity = '1';
          nodeEls[s.b].classList.add('is-active');
        }
      } else if (s.k === 'at') {
        var el = nodeEls[s.n], p = el._p;
        el.classList.remove('is-done', 'is-ok', 'is-warn', 'is-fail', 'is-active');
        if (isLast) el.classList.add('is-active');
        else el.classList.add(s.tone === 'fail' ? 'is-fail' : s.tone === 'warn' ? 'is-warn' : s.tone === 'ok' ? 'is-ok' : 'is-done');
        if (s.pop) { p.pop.textContent = s.pop; p.pop.className = 'lg-pop show tone-' + (s.tone || 'info'); }
        if (s.meter) {
          p.meter.hidden = false; p.meter.querySelector('.lg-meter-text').textContent = s.meter.text;
          var bar = p.meter.querySelector('.lg-meter-bar'); bar.className = 'lg-meter-bar' + (s.meter.fail ? ' fail' : '');
          bar.style.transform = 'scaleX(' + (s.meter.to || 1) + ')';
        }
      } else if (s.k === 'ghost') {
        mirrorNode._p.pop.textContent = 'reply dropped'; mirrorNode._p.pop.className = 'lg-pop show tone-plain';
      }
    }

    /* ---------- visual reset ---------- */
    function resetVisuals() {
      laneAnims.forEach(function (a) { try { a.cancel(); } catch (e) { /* ignore */ } });
      laneAnims = [];
      curAnims.forEach(function (a) { try { a.cancel(); } catch (e) { /* ignore */ } });
      curAnims = [];
      nodeEls.concat([mirrorNode]).forEach(function (n) {
        n.classList.remove('is-active', 'is-done', 'is-fail', 'is-warn', 'is-ok');
        n._p.pop.textContent = ''; n._p.pop.className = 'lg-pop';
        if (n._p.meter) n._p.meter.hidden = true;
      });
      linkEls.forEach(function (l) { l.classList.remove('lit-req', 'lit-res'); });
      packet.style.opacity = '0'; ghost.style.opacity = '0';
      packetPos = null;
    }

    /* ---------- step execution ---------- */
    function dur(ms) { return Math.max(1, ms); }
    function track(a) { a.playbackRate = speed; curAnims.push(a); return a; }
    function timer(ms) {
      return track(scratch.animate([{ opacity: 0 }, { opacity: 0 }], { duration: dur(ms) }));
    }
    function nodeState(n, cls) {
      var el = nodeEls[n];
      el.classList.remove('is-active');
      if (cls) el.classList.add(cls);
    }

    function execHop(s) {
      var rm = A.reduced();
      var pts = lanePoints(Math.min(s.a, s.b), s.a < s.b ? 'req' : 'res');
      var dir = s.a < s.b ? 'req' : 'res';
      var lane = laneEls[Math.min(s.a, s.b)][dir];
      var linkIdx = Math.min(s.a, s.b);
      setPacketLook(s.label, s.tone || (dir === 'req' ? 'req' : 'res'));
      nodeEls[s.a].classList.remove('is-active');
      var out = [];
      var fillEl = lane.firstChild;
      var horiz = !vertical;
      fillEl.style.transformOrigin = horiz ? (dir === 'req' ? '0 50%' : '100% 50%') : (dir === 'req' ? '50% 0' : '50% 100%');
      var scale0 = horiz ? 'scaleX(0)' : 'scaleY(0)', scale1 = horiz ? 'scaleX(1)' : 'scaleY(1)';
      var to = pts.to;
      if (s.drop) { to = { x: pts.from.x + (pts.to.x - pts.from.x) * 0.55, y: pts.from.y + (pts.to.y - pts.from.y) * 0.55 }; scale1 = horiz ? 'scaleX(.55)' : 'scaleY(.55)'; }
      lane.classList.toggle('fail', s.tone === 'fail' || !!s.drop);
      lane.classList.toggle('warn', s.tone === 'warn');
      if (rm) {
        placePacket(s.drop ? to : pts.to); packetPos = s.drop ? to : pts.to;
        packet.style.opacity = s.drop ? '0' : '1';
        var f0 = fillEl.animate([{ transform: scale1 }, { transform: scale1 }], { duration: 1, fill: 'forwards' }); laneAnims.push(f0);
        out.push(timer(s.rmMs || 700));
      } else {
        placePacket(pts.from); packetPos = pts.to;
        var ms = dur(s.ms || 700);
        var kf = [{ transform: 'translate(' + pts.from.x + 'px,' + pts.from.y + 'px)', opacity: 0 },
          { transform: 'translate(' + pts.from.x + 'px,' + pts.from.y + 'px)', opacity: 1, offset: 0.08 },
          { transform: 'translate(' + to.x + 'px,' + to.y + 'px)', opacity: s.drop ? 0 : 1 }];
        if (s.drop) kf.splice(2, 0, { transform: 'translate(' + (pts.from.x + (to.x - pts.from.x) * 0.9) + 'px,' + (pts.from.y + (to.y - pts.from.y) * 0.9) + 'px)', opacity: 1, offset: 0.9 });
        var pa = packet.animate(kf, { duration: ms, easing: 'cubic-bezier(.45,0,.25,1)', fill: 'forwards' });
        track(pa); out.push(pa);
        var fa = fillEl.animate([{ transform: scale0 }, { transform: scale1 }], { duration: ms, easing: 'cubic-bezier(.45,0,.25,1)', fill: 'forwards' });
        laneAnims.push(fa); fa.playbackRate = speed; curAnims.push(fa);
      }
      linkEls[linkIdx].classList.add(dir === 'req' ? 'lit-req' : 'lit-res');
      return out;
    }

    function execAt(s) {
      var el = nodeEls[s.n], rm = A.reduced();
      el.classList.remove('is-done', 'is-ok', 'is-warn', 'is-fail');
      el.classList.add('is-active');
      if (!rm && packetPos) { var fo = packet.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 180, fill: 'forwards' }); track(fo); }
      else if (packetPos) packet.style.opacity = '0';
      var p = el._p;
      if (s.pop) { p.pop.textContent = s.pop; p.pop.className = 'lg-pop show tone-' + (s.tone || 'info'); }
      if (s.ping) ping(s.ping);
      var ms = s.ms || 900;
      if (s.meter) {
        var m = p.meter; m.hidden = false;
        m.querySelector('.lg-meter-text').textContent = s.meter.text;
        var bar = m.querySelector('.lg-meter-bar');
        bar.className = 'lg-meter-bar' + (s.meter.fail ? ' fail' : '');
        if (!rm) { var ba = bar.animate([{ transform: 'scaleX(0)' }, { transform: 'scaleX(' + (s.meter.to || 1) + ')' }], { duration: dur(ms), easing: 'linear', fill: 'forwards' }); track(ba); laneAnims.push(ba); }
        else bar.style.transform = 'scaleX(' + (s.meter.to || 1) + ')';
      }
      return [timer(rm ? (s.rmMs || 800) : ms)];
    }
    function finishAt(s) {
      var el = nodeEls[s.n];
      el.classList.remove('is-active');
      el.classList.add(s.tone === 'fail' ? 'is-fail' : s.tone === 'warn' ? 'is-warn' : s.tone === 'ok' ? 'is-ok' : 'is-done');
    }

    function execGhost(s) {
      var rm = A.reduced();
      var a = rel(nodeEls[3]._p.head), b = rel(mirrorNode._p.head);
      var p0 = { x: a.cx, y: a.t + a.h }, p1 = { x: b.cx, y: b.t };
      if (!vertical) { p0 = { x: a.cx, y: a.t + a.h }; p1 = { x: b.cx, y: b.t }; }
      mirrorNode.classList.add('is-active');
      mirrorNode._p.pop.textContent = 'reply dropped'; mirrorNode._p.pop.className = 'lg-pop show tone-plain';
      if (rm) { ghost.style.opacity = '0'; return [timer(s.rmMs || 800)]; }
      var ms = dur(s.ms || 900);
      var ga = ghost.animate([{ transform: 'translate(' + p0.x + 'px,' + p0.y + 'px)', opacity: 0 },
        { transform: 'translate(' + p0.x + 'px,' + p0.y + 'px)', opacity: 1, offset: 0.12 },
        { transform: 'translate(' + p1.x + 'px,' + p1.y + 'px)', opacity: 1, offset: 0.7 },
        { transform: 'translate(' + p1.x + 'px,' + p1.y + 'px)', opacity: 0 }], { duration: ms, easing: 'ease-in-out', fill: 'forwards' });
      track(ga);
      return [ga];
    }

    function whenDone(anims) {
      return Promise.all(anims.map(function (a) { return a.finished.catch(function () { return 'cancelled'; }); }));
    }

    function exec(i) {
      var my = token;
      var s = steps[i];
      inflight = true;
      curAnims = curAnims.filter(function (a) { return a.playState === 'running' || a.playState === 'paused'; });
      if (opts.onStep) opts.onStep(s, i, steps.length);
      var anims = s.k === 'hop' ? execHop(s) : s.k === 'ghost' ? execGhost(s) : execAt(s);
      emit();
      return whenDone(anims).then(function () {
        if (my !== token) return;
        if (s.k === 'at') finishAt(s);
        if (s.k === 'ghost') mirrorNode.classList.remove('is-active');
        inflight = false;
        if (s.k === 'hop') nodeEls[s.b].classList.add('is-active');
        if (i === steps.length - 1) { finished = true; playing = false; emit(); if (opts.onEnd) opts.onEnd(); return; }
        if (stopAfter) { stopAfter = false; playing = false; emit(); return; }
        if (playing) { setTimeout(function () { if (my === token && playing && !inflight) next(); }, 0); }
      });
    }
    function next() {
      if (idx + 1 >= steps.length) return;
      idx++;
      exec(idx);
    }

    function emit() { if (opts.onState) opts.onState({ playing: playing, idx: idx, total: steps.length, finished: finished }); }

    var api = {
      el: stage,
      setNodes: setNodes, setMirror: setMirror, setEnc: setEnc, attach: attach, detach: detach, clearAttachments: clearAttachments, ping: ping,
      load: function (list) {
        token++; inflight = false; stopAfter = false; finished = false; playing = false; idx = -1;
        steps = list; resetVisuals(); emit();
      },
      play: function () {
        if (!steps.length) return;
        if (finished) { api.replay(); return; }
        playing = true; stopAfter = false;
        curAnims.forEach(function (a) { try { a.play(); } catch (e) { /* ignore */ } });
        emit();
        if (!inflight) next();
      },
      pause: function () {
        playing = false;
        curAnims.forEach(function (a) { try { a.pause(); } catch (e) { /* ignore */ } });
        emit();
      },
      toggle: function () { if (playing) api.pause(); else api.play(); },
      step: function () {
        if (!steps.length) return;
        if (finished) { api.replay(); api.pause(); return; }
        stopAfter = true;
        if (inflight) { curAnims.forEach(function (a) { try { a.play(); } catch (e) { /* ignore */ } }); }
        else next();
        emit();
      },
      replay: function () {
        var list = steps; token++; inflight = false; finished = false; stopAfter = false; idx = -1;
        resetVisuals(); steps = list; playing = true; emit(); next();
      },
      /* Show the state after step i without animating (i = -1 shows the start). Leaves the player paused. */
      seek: function (i) {
        i = Math.max(-1, Math.min(i, steps.length - 1));
        token++; inflight = false; stopAfter = false; finished = false; playing = false;
        resetVisuals(); idx = -1;
        for (var k = 0; k <= i; k++) {
          idx = k;
          if (opts.onStep) opts.onStep(steps[k], k, steps.length, { instant: true });
          applyInstant(steps[k], k === i);
        }
        if (i >= 0 && i === steps.length - 1) { finished = true; if (opts.onEnd) opts.onEnd({ instant: true }); }
        emit();
      },
      emphasize: emphasize, clearEmphasis: clearEmphasis,
      /* Jump to the last step without playing: used for reduced motion and for a static first paint. */
      showEnd: function () {
        token++; inflight = false; stopAfter = false; resetVisuals(); playing = false; finished = true;
        idx = steps.length - 1; emit();
      },
      setSpeed: function (x) { speed = x; curAnims.forEach(function (a) { try { a.updatePlaybackRate(x); } catch (e) { a.playbackRate = x; } }); },
      get speed() { return speed; },
      get playing() { return playing; },
      get finished() { return finished; },
      get index() { return idx; },
      get total() { return steps.length; },
      destroy: function () { token++; playing = false; if (ro) ro.disconnect(); resetVisuals(); }
    };
    return api;
  }
})();
