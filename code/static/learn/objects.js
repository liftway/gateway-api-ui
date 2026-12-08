/* Gateway API guide: Objects and roles.
   An interactive map of the resource model, a role view, and two animated cross-namespace handshakes. */
(function () {
  'use strict';
  var GL = window.GatewayLearn;

  GL.register('objects', function (root, A) {
    var h = A.h, icon = A.icon, Y = A.yaml;
    var SVGNS = 'http://www.w3.org/2000/svg';

    var ROLES = [
      { id: 'all', label: 'All objects' },
      { id: 'provider', label: 'Infrastructure provider', who: 'Ian in the docs',
        text: 'Runs the infrastructure that supports many clusters and tenants. Ships the controller and the GatewayClass that says which controller handles Gateways of that class.' },
      { id: 'operator', label: 'Cluster operator', who: 'Chihiro in the docs',
        text: 'Runs the cluster for many teams. Decides which addresses, ports, hostnames and certificates exist, and which namespaces may attach routes. Owns the Gateway and policies that apply to all traffic.' },
      { id: 'developer', label: 'Application developer', who: 'Ana in the docs',
        text: 'Owns an application and its routes: matching, filters, timeouts, weights. Attaches routes to a Gateway the operator exposed. The final decision to expose a route is hers.' }
    ];

    /* col: map column, row: order. count: key of ctx.counts. */
    var OBJECTS = [
      { id: 'GatewayClass', kind: 'GatewayClass', col: 0, scope: 'Cluster-scoped', role: 'provider', api: { channel: 'Standard', since: 'v1.0 (v1)' }, count: 'classes', href: '#/gatewayclasses',
        purpose: 'Names a controller and a set of Gateways that share its configuration, like an IngressClass or a StorageClass. A class must be accepted by its controller before any Gateway can use it.',
        status: ['Accepted: True when the controller has taken the class. Reasons: Accepted, InvalidParameters, Unsupported, Pending.', 'SupportedVersion: whether the installed Gateway API CRDs are a version the controller supports.', 'status.supportedFeatures: the optional features the controller says it supports.'],
        edges: [['Gateway', 'GatewayClass', 'gatewayClassName']] },
      { id: 'Gateway', kind: 'Gateway', col: 1, scope: 'Namespaced', role: 'operator', api: { channel: 'Standard', since: 'v1.0 (v1)' }, count: 'gateways', href: '#/gateways',
        purpose: 'Asks for a load balancer or proxy with addresses and listeners. Each listener has a port, a protocol, an optional hostname, TLS settings, and allowedRoutes that say which routes may attach.',
        status: ['Accepted and Programmed on the Gateway: the class was found and the configuration reached the data plane.', 'Per listener: Accepted, Programmed, ResolvedRefs (certificates), Conflicted, and attachedRoutes.'],
        edges: [['Gateway', 'GatewayClass', 'gatewayClassName'], ['ListenerSet', 'Gateway', 'parentRef'], ['HTTPRoute', 'Gateway', 'parentRefs'], ['SecurityPolicy', 'Gateway', 'targetRefs'], ['ClientTrafficPolicy', 'Gateway', 'targetRefs']] },
      { id: 'ListenerSet', kind: 'ListenerSet', col: 1, scope: 'Namespaced', role: 'developer', api: { channel: 'Standard', since: 'v1.5 (v1)', level: 'Extended' },
        purpose: 'Lets a team define listeners in its own namespace and attach them to a shared Gateway, so the Gateway does not have to list every hostname. The Gateway must opt in with allowedListeners.',
        status: ['Accepted and Programmed on the ListenerSet and on each of its listeners.', 'Conflicts are resolved in order: Gateway listeners, then the oldest ListenerSet. The loser gets Accepted=False and Conflicted=True.', 'A Gateway can hold at most 64 listeners of its own: ListenerSets are the way past that.'],
        edges: [['ListenerSet', 'Gateway', 'parentRef'], ['HTTPRoute', 'ListenerSet', 'parentRefs']] },
      { id: 'HTTPRoute', kind: 'HTTPRoute', col: 2, scope: 'Namespaced', role: 'developer', api: { channel: 'Standard', since: 'v1.0 (v1)' }, count: 'routes', href: '#/routes',
        purpose: 'Routes HTTP and terminated HTTPS traffic. Rules match on hostname, path, headers, query parameters and method, then apply filters (redirect, rewrite, headers, mirror) and send to weighted backends.',
        status: ['status.parents[] has one entry per parent Gateway.', 'Accepted: the Gateway attached the route (NoMatchingListenerHostname, NotAllowedByListeners, NoMatchingParent explain a False).', 'ResolvedRefs: every backendRef and filter reference resolves (BackendNotFound, RefNotPermitted, InvalidKind).'],
        edges: [['HTTPRoute', 'Gateway', 'parentRefs'], ['HTTPRoute', 'Service', 'backendRefs'], ['SecurityPolicy', 'HTTPRoute', 'targetRefs'], ['BackendTrafficPolicy', 'HTTPRoute', 'targetRefs']] },
      { id: 'GRPCRoute', kind: 'GRPCRoute', col: 2, scope: 'Namespaced', role: 'developer', api: { channel: 'Standard', since: 'v1.1 (v1)' }, count: 'routes', href: '#/routes?kind=GRPCRoute',
        purpose: 'Routes gRPC by service and method. It is the portable way to route gRPC: the docs recommend GRPCRoute over an HTTPRoute for gRPC traffic.',
        status: ['Same status shape as HTTPRoute: status.parents[] with Accepted and ResolvedRefs.'],
        edges: [['GRPCRoute', 'Gateway', 'parentRefs'], ['GRPCRoute', 'Service', 'backendRefs']] },
      { id: 'TLSRoute', kind: 'TLSRoute', col: 2, scope: 'Namespaced', role: 'developer', api: { channel: 'Standard', since: 'v1.5 (v1)' }, count: 'routes', href: '#/routes?kind=TLSRoute',
        purpose: 'Routes TLS connections by SNI name without reading the traffic (listener mode Passthrough), or after terminating TLS (mode Terminate, Extended support).',
        status: ['Same status shape as HTTPRoute. The listener must use protocol TLS.'],
        edges: [['TLSRoute', 'Gateway', 'parentRefs'], ['TLSRoute', 'Service', 'backendRefs']] },
      { id: 'TCPRoute', kind: 'TCPRoute', col: 2, scope: 'Namespaced', role: 'developer', api: { channel: 'Standard', since: 'v1.6 (v1)' }, count: 'routes', href: '#/routes?kind=TCPRoute',
        purpose: 'Forwards a TCP port to a backend. There is nothing to match on, so the listener port is the only selector. It attaches to TCP listeners only.',
        status: ['Same status shape as HTTPRoute. A TCPRoute on an HTTP or HTTPS listener is not accepted.'],
        edges: [['TCPRoute', 'Gateway', 'parentRefs'], ['TCPRoute', 'Service', 'backendRefs']] },
      { id: 'UDPRoute', kind: 'UDPRoute', col: 2, scope: 'Namespaced', role: 'developer', api: { channel: 'Standard', since: 'v1.6 (v1)' }, count: 'routes', href: '#/routes',
        purpose: 'Forwards a UDP port to a backend, for example DNS. Like TCPRoute it has no match fields and attaches to UDP listeners only.',
        status: ['Same status shape as HTTPRoute.'],
        edges: [['UDPRoute', 'Gateway', 'parentRefs'], ['UDPRoute', 'Service', 'backendRefs']] },
      { id: 'Service', kind: 'Service', col: 3, scope: 'Namespaced (core)', role: 'developer', core: true, api: { core: true },
        purpose: 'A normal Kubernetes Service is the default backend. A route sends traffic to the Service ports and the Gateway picks a ready Pod from its EndpointSlices. Other backend kinds are implementation-specific.',
        status: ['A Service has no Gateway API status. If it does not exist, the route reports ResolvedRefs=False with BackendNotFound. If no Pod is ready, requests fail with 503.'],
        edges: [['HTTPRoute', 'Service', 'backendRefs'], ['BackendTLSPolicy', 'Service', 'targetRefs'], ['ReferenceGrant', 'Service', 'to']] },
      { id: 'BackendTLSPolicy', kind: 'BackendTLSPolicy', col: 3, scope: 'Namespaced', role: 'developer', api: { channel: 'Standard', since: 'v1.4', level: 'Extended' },
        purpose: 'Tells the Gateway to use TLS to reach a Service and how to verify it: a CA bundle and the hostname the Pod certificate must carry. It is the standard way to re-encrypt the last hop.',
        status: ['status.ancestors[] with Accepted and ResolvedRefs (for example InvalidCACertificateRef when the ConfigMap is missing).'],
        edges: [['BackendTLSPolicy', 'Service', 'targetRefs']] },
      { id: 'ReferenceGrant', kind: 'ReferenceGrant', col: 3, scope: 'Namespaced (target)', role: 'developer', api: { channel: 'Standard', since: 'v1.5 (v1)' },
        purpose: 'Lets objects in other namespaces point at objects in its own namespace. It lives in the namespace of the target and lists who may reference what. Without it, a cross-namespace reference is refused.',
        status: ['ReferenceGrant has no status. The referencing object reports the result: RefNotPermitted when no grant allows it.'],
        edges: [['ReferenceGrant', 'Service', 'to']] },
      { id: 'SecurityPolicy', kind: 'SecurityPolicy', col: 1, row: 'policy', scope: 'Namespaced', role: 'operator', impl: true, api: { impl: true }, count: 'policies', href: '#/policies',
        purpose: 'Envoy Gateway resource for authentication and authorization: JWT, OIDC, basic auth, API keys, external authorization, CORS, IP rules. It attaches to a Gateway or a route through targetRefs. Other controllers use other resources for this.',
        status: ['status.ancestors[] with Accepted. Policy attachment reports on each target it applies to.'],
        edges: [['SecurityPolicy', 'Gateway', 'targetRefs'], ['SecurityPolicy', 'HTTPRoute', 'targetRefs']] },
      { id: 'BackendTrafficPolicy', kind: 'BackendTrafficPolicy', col: 2, row: 'policy', scope: 'Namespaced', role: 'developer', impl: true, api: { impl: true }, count: 'policies', href: '#/policies?kind=BackendTrafficPolicy',
        purpose: 'Envoy Gateway resource for how the proxy talks to backends: rate limits, retries, timeouts, circuit breakers, load balancing. It targets a Gateway or a route.',
        status: ['status.ancestors[] with Accepted.'],
        edges: [['BackendTrafficPolicy', 'HTTPRoute', 'targetRefs']] },
      { id: 'ClientTrafficPolicy', kind: 'ClientTrafficPolicy', col: 1, row: 'policy', scope: 'Namespaced', role: 'operator', impl: true, api: { impl: true }, count: 'policies', href: '#/policies?kind=ClientTrafficPolicy',
        purpose: 'Envoy Gateway resource for how the proxy treats clients: client IP detection, TCP keepalive, timeouts, TLS options, client certificates. It targets a Gateway only.',
        status: ['status.ancestors[] with Accepted.'],
        edges: [['ClientTrafficPolicy', 'Gateway', 'targetRefs']] }
    ];
    var BY = {}; OBJECTS.forEach(function (o) { BY[o.id] = o; });
    var COLS = [{ name: 'Infrastructure', sub: 'cluster-scoped' }, { name: 'Entry point', sub: 'listeners and policies' }, { name: 'Routes', sub: 'one kind per protocol' }, { name: 'Backends', sub: 'where traffic ends' }];
    var KIND_ICON = { GatewayClass: 'box', Gateway: 'door-open', ListenerSet: 'plug', HTTPRoute: 'route', GRPCRoute: 'route', TLSRoute: 'route', TCPRoute: 'route', UDPRoute: 'route', Service: 'server', BackendTLSPolicy: 'shield-check', ReferenceGrant: 'key-round', SecurityPolicy: 'shield-check', BackendTrafficPolicy: 'gauge', ClientTrafficPolicy: 'timer' };

    var sel = 'HTTPRoute', roleView = 'all';

    /* ---------- role view ---------- */
    var roleSeg = A.segmented(ROLES.map(function (r) { return { id: r.id, label: r.label }; }), roleView, function (id) { roleView = id; applyRole(); }, 'Role');
    var roleText = h('p', { class: 'lg-role-text' });
    root.appendChild(h('section', { class: 'lg-card lg-roles', 'aria-label': 'Role view' },
      h('div', { class: 'lg-ctl-row' }, h('div', { class: 'lg-ctl-l' }, h('span', { class: 'lg-lbl', text: 'Who owns what' }), h('span', { class: 'lg-sub', text: 'Pick a role to highlight its objects' })), h('div', { class: 'lg-ctl-r' }, roleSeg, roleText))));

    /* ---------- the map ---------- */
    var map = h('div', { class: 'lg-map', role: 'group', 'aria-label': 'Gateway API resource model' });
    var svg = document.createElementNS(SVGNS, 'svg'); svg.setAttribute('class', 'lg-edges'); svg.setAttribute('aria-hidden', 'true');
    var defs = document.createElementNS(SVGNS, 'defs');
    function marker(id, cls) {
      var m = document.createElementNS(SVGNS, 'marker'); m.setAttribute('id', id); m.setAttribute('viewBox', '0 0 8 8'); m.setAttribute('refX', '7'); m.setAttribute('refY', '4'); m.setAttribute('markerWidth', '7'); m.setAttribute('markerHeight', '7'); m.setAttribute('orient', 'auto');
      var p = document.createElementNS(SVGNS, 'path'); p.setAttribute('d', 'M0,0 L8,4 L0,8 z'); p.setAttribute('class', cls); m.appendChild(p); defs.appendChild(m);
    }
    marker('lg-ah', 'lg-ah'); marker('lg-ah-on', 'lg-ah-on');
    svg.appendChild(defs);
    var edgeLayer = document.createElementNS(SVGNS, 'g'); svg.appendChild(edgeLayer);
    map.appendChild(svg);
    var lsvg = document.createElementNS(SVGNS, 'svg'); lsvg.setAttribute('class', 'lg-labels'); lsvg.setAttribute('aria-hidden', 'true');
    var labelLayer = document.createElementNS(SVGNS, 'g'); lsvg.appendChild(labelLayer);
    var grid = h('div', { class: 'lg-map-grid' });
    var nodeEls = {};
    COLS.forEach(function (c, ci) {
      var col = h('div', { class: 'lg-map-col', dataset: { col: String(ci) } }, h('div', { class: 'lg-map-colh' }, h('b', { text: c.name }), h('span', { text: c.sub })));
      OBJECTS.filter(function (o) { return o.col === ci; }).forEach(function (o) {
        var n = h('button', { type: 'button', class: 'lg-obj' + (o.impl ? ' impl' : '') + (o.core ? ' coreobj' : ''), dataset: { id: o.id, role: o.role }, 'aria-pressed': 'false' },
          h('span', { class: 'lg-obj-ico' }, icon(KIND_ICON[o.id] || 'box')), h('span', { class: 'lg-obj-t' }, h('b', { text: o.kind }), h('small', { class: 'mono', text: o.impl ? 'Envoy Gateway' : o.core ? 'Kubernetes' : o.scope.split(' ')[0] })));
        n.addEventListener('click', function () { select(o.id, true); });
        nodeEls[o.id] = n; col.appendChild(n);
      });
      grid.appendChild(col);
    });
    map.appendChild(grid);
    map.appendChild(lsvg);
    var mapCard = h('section', { class: 'lg-card lg-mapcard', 'aria-label': 'Resource map' },
      h('div', { class: 'lg-map-legend' },
        h('span', { class: 'lg-legend-i' }, h('i', { class: 'lg-chip-sample' }), ' defined by the Gateway API'),
        h('span', { class: 'lg-legend-i' }, h('i', { class: 'lg-chip-sample impl' }), ' implementation-specific (Envoy Gateway)'),
        h('span', { class: 'lg-legend-i' }, h('i', { class: 'lg-chip-sample core' }), ' Kubernetes core'),
        h('span', { class: 'lg-legend-i', text: 'Select an object to see how it connects.' })), map);

    /* ---------- detail ---------- */
    var detail = h('section', { class: 'lg-detail', 'aria-live': 'off', 'aria-label': 'Selected object' });
    root.appendChild(h('div', { class: 'lg-obj-layout' }, mapCard, detail));

    function relatedLinks(o) {
      var seen = {};
      var list = [];
      OBJECTS.forEach(function (x) { x.edges.forEach(function (e) { if ((e[0] === o.id || e[1] === o.id)) { var other = e[0] === o.id ? e[1] : e[0]; if (!seen[other + e[2]]) { seen[other + e[2]] = 1; list.push({ other: other, label: e[2], dir: e[0] === o.id ? 'to' : 'from' }); } } }); });
      return list;
    }
    function renderDetail() {
      var o = BY[sel]; A.clear(detail);
      var ctx = A.ctx || {}, counts = ctx.counts;
      var head = h('div', { class: 'lg-detail-h' }, h('span', { class: 'lg-obj-ico big' }, icon(KIND_ICON[o.id] || 'box')),
        h('div', null, h('h3', { text: o.kind }), h('p', { class: 'mono lg-detail-api', text: o.impl ? 'gateway.envoyproxy.io/v1alpha1' : o.core ? 'v1 (core)' : 'gateway.networking.k8s.io/v1' })),
        h('div', { class: 'lg-detail-b' }, o.core ? A.badge('plain', 'Kubernetes core') : A.apiBadges(o.api), A.badge('plain', o.scope)));
      detail.appendChild(head);
      detail.appendChild(h('p', { class: 'lg-purpose', text: o.purpose }));
      var meta = h('div', { class: 'lg-detail-meta' });
      var roleName = (ROLES.filter(function (r) { return r.id === o.role; })[0] || {}).label;
      meta.appendChild(h('div', null, h('span', { class: 'lg-lbl', text: 'Usually owned by' }), h('p', { text: roleName })));
      if (counts && o.count && counts[o.count] !== undefined) {
        meta.appendChild(h('div', null, h('span', { class: 'lg-lbl', text: 'In this cluster' }), h('p', null, h('a', { class: 'text-link lg-count', href: o.href }, String(counts[o.count]) + (o.id === 'GatewayClass' ? ' classes' : o.id === 'Gateway' ? ' gateways' : o.count === 'policies' ? ' policies' : ' routes (all kinds)') + ' →'))));
      }
      var rel = relatedLinks(o);
      if (rel.length) {
        var rl = h('div', { class: 'lg-rel' });
        rel.forEach(function (r) {
          var b = h('button', { type: 'button', class: 'lg-rel-i' }, h('span', { class: 'mono', text: r.dir === 'to' ? o.id + ' → ' + r.other : r.other + ' → ' + o.id }), h('small', { class: 'mono', text: r.label }));
          b.addEventListener('click', function () { select(r.other, true); });
          rl.appendChild(b);
        });
        meta.appendChild(h('div', { class: 'lg-meta-wide' }, h('span', { class: 'lg-lbl', text: 'Connected to' }), rl));
      }
      detail.appendChild(meta);
      var side = h('div', { class: 'lg-side' });
      side.appendChild(h('span', { class: 'lg-lbl', text: 'Minimal YAML' }));
      var lines = o.id === 'Service' ? ['apiVersion: v1', 'kind: Service', 'metadata:', '  name: orders', '  namespace: shop', 'spec:', '  selector:', '    app: orders', '  ports:', '  - port: 8080', '    targetPort: 8080'] : Y.objects[o.id];
      side.appendChild(A.code(lines.join('\n'), { title: o.kind, compact: true, badge: o.impl ? A.badge('impl', 'Envoy Gateway') : null }));
      side.appendChild(h('span', { class: 'lg-lbl lg-gap', text: 'Key status' }));
      side.appendChild(h('ul', { class: 'lg-status-list' }, o.status.map(function (s) { return h('li', { text: s }); })));
      detail.appendChild(side);
    }

    /* ---------- edges ---------- */
    function rel(el) { var r = el.getBoundingClientRect(), m = map.getBoundingClientRect(); return { l: r.left - m.left, t: r.top - m.top, r: r.right - m.left, b: r.bottom - m.top, w: r.width, h: r.height }; }
    function drawEdges() {
      while (edgeLayer.firstChild) edgeLayer.removeChild(edgeLayer.firstChild);
      while (labelLayer.firstChild) labelLayer.removeChild(labelLayer.firstChild);
      var narrow = map.clientWidth < 880; map.classList.toggle('narrow', narrow); map.classList.toggle('tight', !narrow && map.clientWidth < 1000);
      if (narrow) return;
      [svg, lsvg].forEach(function (s) { s.setAttribute('width', map.clientWidth); s.setAttribute('height', map.clientHeight); });
      var base = [['Gateway', 'GatewayClass', 'gatewayClassName'], ['HTTPRoute', 'Gateway', 'parentRefs'], ['HTTPRoute', 'Service', 'backendRefs']];
      var edges = []; var seen = {};
      BY[sel].edges.forEach(function (e) { edges.push({ e: e, on: true }); seen[e.join('|')] = 1; });
      base.forEach(function (e) { if (!seen[e.join('|')]) edges.push({ e: e, on: false }); });
      edges.sort(function (a, b) { return (a.on ? 1 : 0) - (b.on ? 1 : 0); });
      var gap = parseFloat(getComputedStyle(grid).columnGap) || 120;
      var nodeRects = Object.keys(nodeEls).map(function (k) { return rel(nodeEls[k]); });
      var placed = [];
      var labels = [];
      edges.forEach(function (x) {
        var a = nodeEls[x.e[0]], b = nodeEls[x.e[1]]; if (!a || !b) return;
        if (BY[x.e[0]].impl || BY[x.e[1]].impl) return; // policies are shown by highlight, not by line
        var ra = rel(a), rb = rel(b);
        var x1, y1, x2, y2, d, lx, ly;
        var ca = (ra.l + ra.r) / 2, cb = (rb.l + rb.r) / 2;
        if (Math.abs(ca - cb) < 24) {
          // same column: bulge into the gap beside the column (left for the last column) so the line never
          // runs behind a node in between
          var s = ca > map.clientWidth * 0.7 ? -1 : 1, k = gap * 0.6;
          x1 = s > 0 ? ra.r : ra.l; x2 = s > 0 ? rb.r : rb.l; y1 = (ra.t + ra.b) / 2; y2 = (rb.t + rb.b) / 2;
          d = 'M' + x1 + ',' + y1 + ' C' + (x1 + s * k) + ',' + y1 + ' ' + (x2 + s * k) + ',' + y2 + ' ' + x2 + ',' + y2;
          lx = x1 + s * k * 0.75; ly = (y1 + y2) / 2;
        } else if (ca < cb) {
          x1 = ra.r; y1 = (ra.t + ra.b) / 2; x2 = rb.l; y2 = (rb.t + rb.b) / 2; var dx = Math.max(24, (x2 - x1) / 2);
          d = 'M' + x1 + ',' + y1 + ' C' + (x1 + dx) + ',' + y1 + ' ' + (x2 - dx) + ',' + y2 + ' ' + x2 + ',' + y2;
          lx = (x1 + x2) / 2; ly = (y1 + y2) / 2;
        } else {
          x1 = ra.l; y1 = (ra.t + ra.b) / 2; x2 = rb.r; y2 = (rb.t + rb.b) / 2; var dx2 = Math.max(24, (x1 - x2) / 2);
          d = 'M' + x1 + ',' + y1 + ' C' + (x1 - dx2) + ',' + y1 + ' ' + (x2 + dx2) + ',' + y2 + ' ' + x2 + ',' + y2;
          lx = (x1 + x2) / 2; ly = (y1 + y2) / 2;
        }
        var p = document.createElementNS(SVGNS, 'path'); p.setAttribute('d', d); p.setAttribute('class', 'lg-edge' + (x.on ? ' on' : '')); p.setAttribute('marker-end', 'url(#' + (x.on ? 'lg-ah-on' : 'lg-ah') + ')');
        edgeLayer.appendChild(p);
        if (x.on) labels.push({ text: x.e[2], x: lx, y: ly });
      });
      // labels sit on the edge in a small box above everything, nudged so they never overlap a node or each other
      function hit(r, list) { return list.some(function (n) { return r.l < n.r && r.r > n.l && r.t < n.b && r.b > n.t; }); }
      labels.forEach(function (lb) {
        var t = document.createElementNS(SVGNS, 'text'); t.setAttribute('class', 'lg-edge-l'); t.setAttribute('text-anchor', 'middle'); t.setAttribute('dominant-baseline', 'central'); t.textContent = lb.text;
        t.setAttribute('x', lb.x); t.setAttribute('y', lb.y); labelLayer.appendChild(t);
        var bb = t.getBBox(), pw = 4, ph = 3;
        var w = bb.width + pw * 2, hgt = bb.height + ph * 2;
        var ty = lb.y, rect;
        for (var i = 0; i < 12; i++) {
          var off = i === 0 ? 0 : (i % 2 ? 1 : -1) * Math.ceil(i / 2) * 16;
          rect = { l: lb.x - w / 2, r: lb.x + w / 2, t: lb.y + off - hgt / 2, b: lb.y + off + hgt / 2 };
          if (!hit(rect, nodeRects) && !hit(rect, placed)) { ty = lb.y + off; break; }
        }
        placed.push(rect);
        t.setAttribute('y', ty);
        var bg = document.createElementNS(SVGNS, 'rect'); bg.setAttribute('class', 'lg-edge-bg'); bg.setAttribute('rx', 5);
        bg.setAttribute('x', lb.x - w / 2); bg.setAttribute('y', ty - hgt / 2); bg.setAttribute('width', w); bg.setAttribute('height', hgt);
        labelLayer.insertBefore(bg, t);
      });
    }

    function select(id, user) {
      sel = id;
      Object.keys(nodeEls).forEach(function (k) {
        nodeEls[k].setAttribute('aria-pressed', String(k === id));
        var linked = BY[id].edges.some(function (e) { return e[0] === k || e[1] === k; });
        nodeEls[k].classList.toggle('linked', linked && k !== id);
      });
      renderDetail(); drawEdges();
      if (user) A.announce(BY[id].kind + ' selected');
    }
    function applyRole() {
      map.dataset.roleView = roleView;
      var r = ROLES.filter(function (x) { return x.id === roleView; })[0];
      roleText.textContent = r.text ? r.who + '. ' + r.text : 'Each role owns a layer. The split is what lets platform teams and application teams work without editing the same file.';
      roleText.hidden = false;
      A.announce(r.label + ' view');
    }

    /* ---------- cross-namespace handshakes ---------- */
    function handshake(cfg) {
      var on = cfg.initial, running = false;
      var tok = h('span', { class: 'lg-hs-tok', 'aria-hidden': 'true' });
      var result = h('div', { class: 'lg-hs-res', role: 'status' });
      var left = h('div', { class: 'lg-hs-node' }, h('span', { class: 'lg-hs-ns mono', text: cfg.leftNs }), h('b', { text: cfg.leftKind }), h('small', { class: 'mono', text: cfg.leftName }));
      var right = h('div', { class: 'lg-hs-node' }, h('span', { class: 'lg-hs-ns mono', text: cfg.rightNs }), h('b', { text: cfg.rightKind }), h('small', { class: 'mono', text: cfg.rightName }));
      var gate = h('div', { class: 'lg-hs-gate' }, icon('lock'), h('span', { class: 'mono', text: cfg.gate }));
      var lane = h('div', { class: 'lg-hs-lane' }, h('div', { class: 'lg-hs-line' }), gate, tok);
      var sw = h('button', { type: 'button', class: 'lg-switch ok', role: 'switch', 'aria-checked': String(on) }, h('span', { class: 'lg-switch-knob' }), h('span', { class: 'lg-switch-l', text: cfg.toggle }));
      var codeHost = h('div');
      var replay = h('button', { type: 'button', class: 'lg-btn' }, icon('rotate-ccw'), h('span', { text: 'Try the request' }));
      var wrap = h('article', { class: 'lg-card lg-hs' },
        h('div', { class: 'lg-hs-head' }, h('div', null, h('h3', { text: cfg.title }), h('p', { class: 'lg-muted', text: cfg.lead })), h('div', { class: 'lg-hs-ctl' }, sw, replay)),
        h('div', { class: 'lg-hs-stage' }, left, lane, right), result, codeHost);
      function render() {
        A.clear(codeHost);
        codeHost.appendChild(A.code((on ? cfg.yamlOn : cfg.yamlOff).join('\n'), { title: cfg.yamlTitle, compact: true }));
        sw.setAttribute('aria-checked', String(on));
        gate.classList.toggle('open', on);
      }
      function play() {
        if (running) return; running = true;
        result.className = 'lg-hs-res'; result.textContent = '';
        var w = lane.clientWidth - 24, gx = w / 2 - 12;
        tok.style.opacity = '1';
        var rm = A.reduced();
        var finish = function () {
          running = false;
          var good = on;
          result.className = 'lg-hs-res show ' + (good ? 'ok' : 'bad');
          A.clear(result);
          result.appendChild(icon(good ? 'check' : 'circle-alert'));
          result.appendChild(h('div', null, h('b', { text: good ? cfg.okTitle : cfg.badTitle }), h('div', { class: 'lg-cond-main' }, h('span', { class: 'lg-cond-type mono', text: cfg.condType }), h('span', { class: 'lg-badge ' + (good ? 'ok' : 'bad'), text: good ? 'True' : 'False' }), h('b', { class: 'mono', text: good ? cfg.okReason : cfg.badReason })), h('p', { text: good ? cfg.okText : cfg.badText })));
          A.announce((good ? cfg.okTitle : cfg.badTitle));
        };
        if (rm) { tok.style.transform = 'translateX(' + (on ? w : gx) + 'px)'; finish(); return; }
        var a1 = tok.animate([{ transform: 'translateX(0)' }, { transform: 'translateX(' + gx + 'px)' }], { duration: 700, easing: 'ease-in-out', fill: 'forwards' });
        a1.finished.then(function () {
          if (on) {
            gate.classList.add('pass');
            return tok.animate([{ transform: 'translateX(' + gx + 'px)' }, { transform: 'translateX(' + w + 'px)' }], { duration: 600, easing: 'ease-in-out', fill: 'forwards' }).finished.then(function () { gate.classList.remove('pass'); });
          }
          gate.classList.add('block');
          return tok.animate([{ transform: 'translateX(' + gx + 'px)' }, { transform: 'translateX(' + (gx - 18) + 'px)' }, { transform: 'translateX(' + (gx - 8) + 'px)' }, { transform: 'translateX(' + (gx - 60) + 'px)', opacity: 0 }], { duration: 800, fill: 'forwards' }).finished.then(function () { gate.classList.remove('block'); });
        }).then(finish, function () { running = false; });
      }
      sw.addEventListener('click', function () { if (running) return; on = !on; tok.getAnimations().forEach(function (a) { a.cancel(); }); tok.style.opacity = '0'; tok.style.transform = ''; render(); result.className = 'lg-hs-res'; A.clear(result); play(); });
      replay.addEventListener('click', function () { tok.getAnimations().forEach(function (a) { a.cancel(); }); tok.style.opacity = '0'; tok.style.transform = ''; play(); });
      render();
      wrap.play = play;
      return wrap;
    }

    root.appendChild(h('section', { class: 'lg-section', 'aria-labelledby': 'lg-x-h' },
      h('h3', { id: 'lg-x-h', text: 'Crossing namespaces: two handshakes' }),
      h('p', { class: 'lg-muted', text: 'A reference between namespaces needs agreement from both sides, and the side that owns the target decides. Flip each switch and try the request.' }),
      h('div', { class: 'lg-hs-grid' },
        handshake({
          title: 'Routes reach a Gateway: allowedRoutes', lead: 'The route names the Gateway in parentRefs. The listener decides whether it accepts routes from that namespace. The default is Same: only its own namespace.',
          leftNs: 'ns shop', leftKind: 'HTTPRoute', leftName: 'orders', rightNs: 'ns gateway-system', rightKind: 'Gateway listener', rightName: 'edge / http',
          gate: 'allowedRoutes', toggle: 'Listener allows namespace shop', initial: false,
          yamlTitle: 'Gateway listener', yamlOff: ['apiVersion: gateway.networking.k8s.io/v1', 'kind: Gateway', 'metadata:', '  name: edge', '  namespace: gateway-system', 'spec:', '  gatewayClassName: envoy', '  listeners:', '  - name: http', '    protocol: HTTP', '    port: 80', '    # allowedRoutes is omitted: the default is namespaces.from: Same'],
          yamlOn: Y.troubleshooting.allowSelector.slice(0, 11).concat(['    allowedRoutes:', '      namespaces:', '        from: Selector', '        selector:', '          matchExpressions:', '          - key: kubernetes.io/metadata.name', '            operator: In', '            values: ["shop"]']),
          condType: 'Accepted', okReason: 'Accepted', badReason: 'NotAllowedByListeners', okTitle: 'The route is attached', badTitle: 'The route is not attached',
          okText: 'The listener allows routes from namespace shop and the hostnames overlap, so the Gateway accepts the route. Traffic reaches it.', badText: 'No listener allows routes from this namespace. The route stays unattached, and requests for its hostnames get a 404.'
        }),
        handshake({
          title: 'Routes reach a Service: ReferenceGrant', lead: 'A backendRef may name a Service in another namespace only if that namespace has a ReferenceGrant for it. The Gateway owner cannot grant it on behalf of the Service owner.',
          leftNs: 'ns shop', leftKind: 'HTTPRoute', leftName: 'checkout', rightNs: 'ns payments', rightKind: 'Service', rightName: 'ledger:8080',
          gate: 'ReferenceGrant', toggle: 'ReferenceGrant exists in payments', initial: false,
          yamlTitle: 'In namespace payments', yamlOff: ['# namespace payments has no ReferenceGrant for namespace shop', '# kubectl -n payments get referencegrant', '# No resources found in payments namespace.'], yamlOn: Y.objects.ReferenceGrant,
          condType: 'ResolvedRefs', okReason: 'ResolvedRefs', badReason: 'RefNotPermitted', okTitle: 'The reference is permitted', badTitle: 'The reference is refused',
          okText: 'The grant lists HTTPRoutes from shop as allowed to reference the Service ledger. The backend resolves.', badText: 'Nothing in payments allows it. The backendRef is invalid and requests for it get a 500.'
        }))));

    /* ---------- boot ---------- */
    applyRole();
    select('HTTPRoute', false);
    var ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(function () { drawEdges(); }) : null;
    if (ro) ro.observe(map);
    /* the diagram draws once when it first becomes visible, so fonts and layout have settled */
    setTimeout(drawEdges, 200);
    var refreshTimer = setTimeout(drawEdges, 900);

    return {
      ctx: function () { renderDetail(); },
      anchor: function (a) { if (BY[a]) select(a, false); },
      cleanup: function () { if (ro) ro.disconnect(); clearTimeout(refreshTimer); }
    };
  });
})();
