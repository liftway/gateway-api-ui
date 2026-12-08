/* Gateway API guide: Choosing ("When to use what").
   Sources: Gateway API v1.7 types and release notes, the guides "Migrating from Ingress" and
   "A Welcome Guide for Ingress-NGINX Users", and the Envoy Gateway documentation. The annotation table is
   assembled from the API reference, not copied from a published table: the Gateway API docs say they have none. */
(function () {
  'use strict';
  var GL = window.GatewayLearn;

  GL.register('choosing', function (root, A) {
    var h = A.h, icon = A.icon, Y = A.yaml;

    /* ---------------------------------------------------------- 1. route kind */
    var TRAFFIC = [
      { id: 'http', label: 'Web pages, REST APIs, WebSocket', hint: 'HTTP or HTTPS, routed on host, path, headers',
        kind: 'HTTPRoute', listener: 'HTTP or HTTPS (Terminate)', api: { channel: 'Standard', level: 'Core', since: 'v1.0' }, yaml: 'HTTPRoute',
        why: 'HTTPRoute reads the HTTP request, so it can match on hostname, path, headers, query parameters and method, and apply filters such as redirects, rewrites, header changes, mirroring, CORS, timeouts and retries.',
        notes: ['WebSocket is HTTP upgraded: the route is the same. Backend support is the Extended feature HTTPRouteBackendProtocolWebSocket.', 'HTTPS means a listener with protocol HTTPS and a certificate. The route does not change.'] },
      { id: 'grpc', label: 'gRPC services', hint: 'HTTP/2 with service and method names',
        kind: 'GRPCRoute', listener: 'HTTP or HTTPS (Terminate)', api: { channel: 'Standard', level: 'Core', since: 'v1.1' }, yaml: 'GRPCRoute',
        why: 'GRPCRoute matches on the gRPC service and method and on headers. The Gateway API docs recommend it over HTTPRoute for gRPC, because it names the things a gRPC client actually uses.',
        notes: ['It has no timeouts or retry fields: use your controller\'s policy for those (BackendTrafficPolicy in Envoy Gateway).', 'A GRPCRoute and an HTTPRoute on the same hostname may coexist, but whether a controller allows it is up to the implementation.'] },
      { id: 'tlspass', label: 'Encrypted traffic you must not decrypt', hint: 'Route by SNI name, keep end-to-end TLS',
        kind: 'TLSRoute', listener: 'TLS, mode Passthrough', api: { channel: 'Standard', level: 'Core', since: 'v1.5' }, yaml: 'TLSRoute',
        why: 'With mode Passthrough the Gateway reads only the SNI name in the TLS ClientHello and forwards the encrypted stream. Use it when the backend must hold the certificate, or the protocol is not HTTP.',
        notes: ['No HTTP features apply: nothing can be rewritten, retried or authenticated at the HTTP level.', 'TLSRoute reached the Standard channel as v1 in v1.5. Older releases had it as v1alpha2 in the Experimental channel.'] },
      { id: 'tlsterm', label: 'Non-HTTP protocol over TLS, terminated at the Gateway', hint: 'For example TLS-wrapped database or mail protocols',
        kind: 'TLSRoute', listener: 'TLS, mode Terminate', api: { channel: 'Standard', level: 'Extended', since: 'v1.5' }, yaml: 'TLSRoute',
        why: 'The listener terminates TLS with a certificate and the TLSRoute forwards the decrypted stream by SNI name. This mode is Extended: check the TLSRouteModeTerminate feature before relying on it.',
        notes: ['TLSRouteModeMixed (Passthrough and Terminate listeners on one port) is in the Standard channel since v1.7.'] },
      { id: 'tcp', label: 'Plain TCP', hint: 'Databases, SMTP, anything not HTTP',
        kind: 'TCPRoute', listener: 'TCP', api: { channel: 'Standard', since: 'v1.6' }, yaml: 'TCPRoute',
        why: 'A TCPRoute has nothing to match on, so the listener port is the only selector: one port, one backend. It attaches to TCP listeners only.',
        notes: ['Graduated to GA (v1) in v1.6 and is in the Standard channel since then.', 'If you need to pick a backend by name, use TLS and a TLSRoute instead.'] },
      { id: 'udp', label: 'UDP', hint: 'DNS and other datagram protocols',
        kind: 'UDPRoute', listener: 'UDP', api: { channel: 'Standard', since: 'v1.6' }, yaml: 'UDPRoute',
        why: 'Like TCPRoute, a UDPRoute maps a listener port to a backend and has no match fields. It attaches to UDP listeners only.',
        notes: ['Graduated to GA (v1) in v1.6, Standard channel.'] },
      { id: 'mesh', label: 'Service-to-service inside the cluster', hint: 'East-west traffic, no Gateway',
        kind: 'HTTPRoute with a Service parent', listener: 'No listener: the route attaches to a Service', api: { channel: 'Standard', level: 'Core', note: 'GAMMA, GA since v1.1. Needs a mesh implementation.' }, yaml: null,
        why: 'The GAMMA initiative lets a route name a Service in parentRefs instead of a Gateway, so a mesh can apply the same routing rules to traffic between workloads. It is GA since v1.1.',
        notes: ['Only meshes that implement GAMMA support it. Check your mesh\'s conformance report.', 'Ingress controllers and Gateway implementations that do not do mesh ignore it.'] }
    ];
    var pick = 'http';
    var cardHost = h('div', { class: 'lg-pickgrid', role: 'group', 'aria-label': 'Kind of traffic' });
    var resultHost = h('div', { class: 'lg-pick-res', 'aria-live': 'off' });
    var pickBtns = TRAFFIC.map(function (t) {
      var b = h('button', { type: 'button', class: 'lg-pick', 'aria-pressed': String(t.id === pick), dataset: { id: t.id } }, h('b', { text: t.label }), h('span', { text: t.hint }));
      b.addEventListener('click', function () { pick = t.id; pickBtns.forEach(function (x) { x.setAttribute('aria-pressed', String(x.dataset.id === pick)); }); showPick(true); });
      cardHost.appendChild(b); return b;
    });
    function showPick(user) {
      var t = TRAFFIC.filter(function (x) { return x.id === pick; })[0];
      A.clear(resultHost);
      resultHost.appendChild(h('div', { class: 'lg-pick-h' }, h('span', { class: 'lg-lbl', text: 'Use' }), h('h4', { text: t.kind }), h('div', { class: 'lg-detail-b' }, A.apiBadges(t.api))));
      resultHost.appendChild(h('p', { class: 'lg-purpose', text: t.why }));
      resultHost.appendChild(h('p', { class: 'lg-listener' }, h('span', { class: 'lg-lbl', text: 'Listener' }), h('span', { text: t.listener })));
      resultHost.appendChild(h('ul', { class: 'lg-status-list' }, t.notes.map(function (n) { return h('li', { text: n }); })));
      if (t.api.note) resultHost.appendChild(h('p', { class: 'lg-muted small', text: t.api.note }));
      if (t.yaml) resultHost.appendChild(A.code(Y.objects[t.yaml].join('\n'), { title: t.kind, compact: true }));
      if (user) {
        A.announce('Use ' + t.kind);
        if (window.innerWidth < 1000) resultHost.parentNode.scrollIntoView({ block: 'start', behavior: A.reduced() ? 'auto' : 'smooth' });
      }
    }
    root.appendChild(h('section', { class: 'lg-section', 'aria-labelledby': 'lg-c1' },
      h('h3', { id: 'lg-c1', text: '1. Which route kind?' }),
      h('p', { class: 'lg-muted', text: 'The route kind follows the protocol the Gateway has to understand. Pick your traffic.' }),
      h('div', { class: 'lg-pick-layout' }, cardHost, h('div', { class: 'lg-card' }, resultHost))));
    showPick(false);

    /* ---------------------------------------------------------- 2. shared or per team */
    var Q = { teams: 'many', isolation: 'no', selfserve: 'yes' };
    var qHost = h('div', { class: 'lg-q' });
    var recHost = h('div', { class: 'lg-rec', 'aria-live': 'off' });
    function qRow(key, label, opts) {
      var seg = A.segmented(opts, Q[key], function (id) { Q[key] = id; rec(true); }, label);
      return h('div', { class: 'lg-q-row' }, h('span', { class: 'lg-q-l', text: label }), seg);
    }
    qHost.appendChild(qRow('teams', 'How many teams share the cluster?', [{ id: 'few', label: 'One or two' }, { id: 'many', label: 'Many' }]));
    qHost.appendChild(qRow('isolation', 'Need separate addresses, firewall rules or compliance scope per team?', [{ id: 'no', label: 'No' }, { id: 'yes', label: 'Yes' }]));
    qHost.appendChild(qRow('selfserve', 'Should teams add their own hostnames and certificates?', [{ id: 'yes', label: 'Yes' }, { id: 'no', label: 'No, the platform team does it' }]));
    function rec(user) {
      A.clear(recHost);
      var perTeam = Q.isolation === 'yes' || Q.teams === 'few' && Q.selfserve === 'yes' && false;
      var title, body, bullets;
      if (Q.isolation === 'yes') {
        title = 'A Gateway per team (or per trust zone)';
        body = 'Separate Gateways give separate addresses, separate proxies and a separate blast radius. A bad listener or a noisy neighbour cannot reach another team. The price is one load balancer and one proxy fleet per Gateway.';
        bullets = ['Put each Gateway in the team namespace, or in a platform namespace the team cannot edit.', 'Keep allowedRoutes.namespaces.from: Same (the default) so only the team\'s routes attach.', 'Share the GatewayClass: the infrastructure provider sets it once.'];
      } else if (Q.selfserve === 'yes') {
        title = 'One shared Gateway, with ListenerSets';
        body = 'The platform team owns one Gateway and the address. Teams define their own hostnames and certificates in a ListenerSet in their namespace, and attach routes to it. The Gateway decides which namespaces may do this.';
        bullets = ['Set allowedListeners on the Gateway (for example a namespace selector) to let ListenerSets in. ListenerSet is Standard since v1.5 and an Extended feature: check that your controller supports it.', 'Also set allowedRoutes so routes cannot attach from just anywhere.', 'ListenerSets also lift the limit of 64 listeners per Gateway.'];
      } else {
        title = 'One shared Gateway, listeners kept by the platform team';
        body = 'The platform team lists every hostname and certificate on the Gateway. Application teams only write routes. This is the simplest model and the closest to a single shared ingress controller.';
        bullets = ['Use allowedRoutes.namespaces.from: Selector, matching kubernetes.io/metadata.name, to name the namespaces that may attach.', 'Give each team a hostname by setting hostname on a listener, so a route cannot claim a name that is not delegated to it.', 'With ' + (Q.teams === 'many' ? 'many teams the listener list grows: move to ListenerSets before you hit the 64-listener limit.' : 'a few teams this stays small.')];
      }
      recHost.appendChild(h('h4', { text: title }));
      recHost.appendChild(h('p', { class: 'lg-purpose', text: body }));
      recHost.appendChild(h('ul', { class: 'lg-status-list' }, bullets.map(function (b) { return h('li', { text: b }); })));
      recHost.appendChild(h('p', { class: 'lg-muted small', text: 'Hostname hijacking is the main risk of sharing: two teams can claim the same name and most controllers resolve it first come, first served. Delegate hostnames per listener instead of using from: All.' }));
      if (user) A.announce(title);
    }
    root.appendChild(h('section', { class: 'lg-section', 'aria-labelledby': 'lg-c2' },
      h('h3', { id: 'lg-c2', text: '2. Shared Gateway or one per team?' }),
      h('p', { class: 'lg-muted', text: 'Answer three questions. The advice comes from the Gateway API security and ListenerSet guides.' }),
      h('div', { class: 'lg-card lg-share' }, qHost, recHost)));
    rec(false);

    /* ---------------------------------------------------------- 3. do you need a policy */
    var LADDER = [
      { n: 'Core', cls: 'core', text: 'In the API and required of every conformant implementation: path and header matching, request redirect, request header modifier, backend weights.', ex: 'Prefer this. It works everywhere.' },
      { n: 'Extended', cls: 'ext', text: 'In the API, portable, but support is optional: timeouts, retries, mirroring, URL rewrite, CORS, response header modifier, BackendTLSPolicy.', ex: 'Check status.supportedFeatures on the GatewayClass.' },
      { n: 'Experimental', cls: 'exp', text: 'In the API but only in the Experimental release channel: session persistence, ExternalAuth filter, listener filters. May change or disappear.', ex: 'Use for tests, not for production.' },
      { n: 'Implementation-specific', cls: 'impl', text: 'Defined by the controller. Rate limiting, authentication, client IP detection, custom TLS options. Attached with a policy that has targetRefs to a Gateway or route.', ex: 'Works, but ties you to one controller. Envoy Gateway: SecurityPolicy, BackendTrafficPolicy, ClientTrafficPolicy.' }
    ];
    var ladder = h('ol', { class: 'lg-ladder' }, LADDER.map(function (l, i) {
      return h('li', { class: 'lg-rung ' + l.cls }, h('span', { class: 'lg-rung-n', text: String(i + 1) }), h('div', null, h('b', { text: l.n }), h('p', { text: l.text }), h('small', { text: l.ex })));
    }));
    root.appendChild(h('section', { class: 'lg-section', 'aria-labelledby': 'lg-c3' },
      h('h3', { id: 'lg-c3', text: '3. Do you need a policy?' }),
      h('p', { class: 'lg-muted', text: 'Look for the setting in the route first. Go down the ladder only when it is not there. A policy is the last step, and policies are implementation-specific: the Gateway API defines how they attach (targetRefs) but not their fields.' }),
      ladder,
      h('div', { class: 'lg-policy-note' }, icon('info'), h('p', null, 'The same request can need both. Example: ', h('b', { text: 'timeouts.request' }), ' is in HTTPRoute (Extended), while a ', h('b', { text: 'rate limit' }), ' has no field there and needs a policy.'))));

    /* ---------------------------------------------------------- 4. Ingress */
    var CONCEPTS = [
      ['IngressClass', 'GatewayClass', 'The class names a controller. Same idea, now cluster-scoped and with status.'],
      ['The controller\'s load balancer, set up by whoever installed it', 'Gateway', 'Entry points are explicit: listeners with a port, protocol and hostname. They are not implied by the controller.'],
      ['spec.rules[].host', 'HTTPRoute spec.hostnames', 'A route\'s hostnames must overlap with the listener hostname or the listener ignores them. Unlike Ingress, the rules apply to every hostname in the route.'],
      ['spec.rules[].http.paths[]', 'HTTPRoute rules[].matches[].path', 'PathPrefix and Exact are Core. Regular expressions are implementation-specific.'],
      ['spec.tls[] and its Secret', 'Gateway listener tls.certificateRefs', 'TLS belongs to the listener, so the operator owns it, not the application team.'],
      ['spec.defaultBackend', 'A rule that matches "/"', 'There is no default backend field: write an explicit catch-all rule.'],
      ['The Ingress class annotation / ingressClassName', 'parentRefs on the route', 'The route chooses its Gateway, and the Gateway chooses which routes it accepts (allowedRoutes).'],
      ['Merging of Ingresses, decided by each controller', 'Defined by the specification', 'Rules from all attached routes are merged with specified precedence: the most specific match wins.'],
      ['Annotations', 'Filters, policies, or nothing', 'Some are now fields (below). The rest are policies and differ by controller. Annotations on Gateway API objects are discouraged.']
    ];
    var ctable = h('table', { class: 'lg-table' }, h('thead', null, h('tr', null, h('th', { text: 'In Ingress' }), h('th', { text: 'In Gateway API' }), h('th', { text: 'What changes' }))),
      h('tbody', null, CONCEPTS.map(function (r) { return h('tr', null, h('td', { class: 'mono', text: r[0] }), h('td', { class: 'mono', text: r[1] }), h('td', { text: r[2] })); })));

    /* status: ok = a standard field, part = standard but narrower, impl = controller policy, gap = no equivalent */
    var ANN = [
      { a: 'ssl-redirect, force-ssl-redirect', gw: 'RequestRedirect filter (scheme: https, statusCode 301) on a route attached to the HTTP listener', s: 'ok', lvl: 'Core' },
      { a: 'permanent-redirect, temporal-redirect', gw: 'RequestRedirect filter with statusCode 301 or 302', s: 'ok', lvl: 'Core' },
      { a: 'app-root', gw: 'RequestRedirect filter on an Exact match for /', s: 'ok', lvl: 'Core' },
      { a: 'rewrite-target (prefix or full path)', gw: 'URLRewrite filter: ReplacePrefixMatch or ReplaceFullPath', s: 'ok', lvl: 'Extended' },
      { a: 'rewrite-target with regex capture groups', gw: 'No standard equivalent. Regex path rewrite is a proposal (GEP-4360)', s: 'gap', lvl: '' },
      { a: 'use-regex', gw: 'RegularExpression path, header and query matches: implementation-specific support', s: 'part', lvl: 'Impl.' },
      { a: 'proxy-set-headers, custom request headers', gw: 'RequestHeaderModifier filter (set, add, remove)', s: 'ok', lvl: 'Core' },
      { a: 'canary, canary-weight', gw: 'Weighted backendRefs on one rule', s: 'ok', lvl: 'Core' },
      { a: 'canary-by-header', gw: 'A rule with a header match that points to the canary backend', s: 'ok', lvl: 'Core' },
      { a: 'canary-by-cookie', gw: 'No cookie match in HTTPRoute. Use a header or a controller policy', s: 'gap', lvl: '' },
      { a: 'mirror-target', gw: 'RequestMirror filter', s: 'ok', lvl: 'Extended' },
      { a: 'enable-cors, cors-*', gw: 'CORS filter', s: 'ok', lvl: 'Extended' },
      { a: 'proxy-read-timeout, proxy-send-timeout', gw: 'timeouts.request and timeouts.backendRequest. They do not map one to one: there is no separate read, send or connect timeout', s: 'part', lvl: 'Extended' },
      { a: 'proxy-next-upstream, proxy-next-upstream-tries', gw: 'retry (codes, attempts). Standard channel since v1.7. In v1.6 and older it is Experimental', s: 'part', lvl: 'Extended' },
      { a: 'ssl-passthrough', gw: 'TLS listener with mode Passthrough and a TLSRoute', s: 'ok', lvl: 'Core' },
      { a: 'backend-protocol: HTTPS', gw: 'BackendTLSPolicy on the Service', s: 'ok', lvl: 'Extended' },
      { a: 'backend-protocol: GRPC, GRPCS', gw: 'GRPCRoute, plus the Service appProtocol (for example kubernetes.io/h2c) for HTTP/2 to the backend', s: 'ok', lvl: 'Extended' },
      { a: 'auth-tls-* (client certificate)', gw: 'Gateway tls.frontend client certificate validation (Standard since v1.5, Extended), or a controller policy', s: 'part', lvl: 'Extended' },
      { a: 'limit-rps, limit-connections', gw: 'No Gateway API field. A controller policy (Envoy Gateway: BackendTrafficPolicy)', s: 'impl', lvl: '' },
      { a: 'auth-type: basic, auth-secret', gw: 'No Gateway API field. A controller policy (Envoy Gateway: SecurityPolicy basicAuth)', s: 'impl', lvl: '' },
      { a: 'auth-url, auth-signin (external auth)', gw: 'ExternalAuth filter exists but only in the Experimental channel (v1.7). Or a controller policy (Envoy Gateway: SecurityPolicy extAuth)', s: 'impl', lvl: 'Exp.' },
      { a: 'whitelist-source-range, denylist-source-range', gw: 'No Gateway API field. A controller policy for IP allow and deny lists', s: 'impl', lvl: '' },
      { a: 'proxy-body-size, buffering settings', gw: 'No Gateway API field. A controller policy, if the controller offers one', s: 'impl', lvl: '' },
      { a: 'affinity: cookie (sticky sessions)', gw: 'Session persistence: Experimental, and being moved from the route to the backend', s: 'gap', lvl: 'Exp.' },
      { a: 'configuration-snippet, server-snippet', gw: 'No equivalent, by design. The API has no escape hatch for raw proxy configuration', s: 'gap', lvl: '' }
    ];
    var STATUS = { ok: ['ok', 'A standard field'], part: ['warn', 'Standard, but not the same'], impl: ['impl', 'A controller policy'], gap: ['bad', 'No equivalent'] };
    var annFilter = 'all';
    var annBody = h('tbody');
    var annSeg = A.segmented([{ id: 'all', label: 'All' }, { id: 'ok', label: 'Standard field' }, { id: 'part', label: 'Partly' }, { id: 'impl', label: 'Controller policy' }, { id: 'gap', label: 'No equivalent' }], 'all', function (id) { annFilter = id; renderAnn(); }, 'Filter annotations');
    var annCount = h('p', { class: 'lg-muted small' });
    function renderAnn() {
      A.clear(annBody);
      var list = ANN.filter(function (r) { return annFilter === 'all' || r.s === annFilter; });
      list.forEach(function (r) {
        var st = STATUS[r.s];
        annBody.appendChild(h('tr', null, h('td', { class: 'mono ann', text: r.a }), h('td', { text: r.gw }), h('td', null, A.badge(st[0], st[1]), r.lvl ? A.badge('plain', r.lvl) : null)));
      });
      annCount.textContent = list.length + ' of ' + ANN.length + ' shown.';
    }
    renderAnn();
    var atable = h('div', { class: 'lg-table-wrap' }, h('table', { class: 'lg-table' }, h('thead', null, h('tr', null, h('th', { text: 'ingress-nginx annotation (prefix nginx.ingress.kubernetes.io/)' }), h('th', { text: 'In Gateway API' }), h('th', { text: 'Status' }))), annBody));

    root.appendChild(h('section', { class: 'lg-section', 'aria-labelledby': 'lg-c4' },
      h('h3', { id: 'lg-c4', text: '4. Coming from Ingress' }),
      h('p', { class: 'lg-muted', text: 'Gateway API covers what Ingress does and much that needed annotations. It also splits the work between roles, which Ingress cannot.' }),
      h('div', { class: 'lg-table-wrap' }, ctable),
      h('h4', { class: 'lg-h4', text: 'ingress-nginx annotations' }),
      h('p', { class: 'lg-muted', text: 'The Gateway API docs do not publish an annotation table: they say many annotation features have fields and point to the HTTPRoute reference and to ingress2gateway. This table is built from the API reference for v1.7. It covers common annotations, not all of them.' }),
      h('div', { class: 'lg-ann-ctl' }, annSeg, annCount), atable,
      h('div', { class: 'lg-policy-note' }, icon('info'), h('p', null, 'Do not convert by hand without a check. Run ', h('b', { class: 'mono', text: 'ingress2gateway' }), ' for a first draft (it produces HTTPRoutes and is still adding annotation support), then run the new Gateway next to the old controller: each gets its own address, so you can test without touching production traffic.'))));

    return {};
  });
})();
