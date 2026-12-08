/* Gateway API guide: Capabilities.
   The matrix lists support level and release channel for Gateway API v1.7. Channel and "since" come from the
   v1.7 CRD bundles (standard vs experimental), the v1.5 to v1.7 release notes and pkg/features in the v1.7.0 tree.
   If the backend serves GET /api/capabilities, the topic also shows what this cluster has installed. */
(function () {
  'use strict';
  var GL = window.GatewayLearn;

  GL.register('capabilities', function (root, A) {
    var h = A.h, icon = A.icon;
    var UPSTREAM = GL.release || 'v1.7.0';

    /* ---------------------------------------------------------- 1. levels */
    root.appendChild(h('section', { class: 'lg-section first', 'aria-labelledby': 'lg-k1' },
      h('h3', { id: 'lg-k1', text: 'Support levels' }),
      h('p', { class: 'lg-muted', text: 'Every field in the API says how much of it a controller must implement. The level tells you whether you can count on it.' }),
      h('div', { class: 'lg-levels' },
        level('core', 'Core', 'Every conformant implementation supports it. Behaviour is the same everywhere. Examples: path and header matching, request redirect, request header modifier, backend weights, HTTPS termination on a listener.', 'Rely on it.'),
        level('ext', 'Extended', 'Part of the API and portable, but optional. A controller says which Extended features it supports in the GatewayClass status (status.supportedFeatures). Examples: timeouts, retries, mirroring, URL rewrite, CORS, BackendTLSPolicy.', 'Check supportedFeatures and the controller\'s conformance report first.'),
        level('impl', 'Implementation-specific', 'Not defined by the API. The controller decides the behaviour and the name. Examples: rate limiting, authentication, regular-expression matching, the fields of any policy. Envoy Gateway\'s SecurityPolicy, BackendTrafficPolicy and ClientTrafficPolicy are of this kind.', 'Works, but is tied to that controller. Another one needs a rewrite.'))));
    function level(cls, name, text, adv) {
      return h('article', { class: 'lg-level ' + cls }, A.badge(cls, name), h('p', { text: text }), h('small', { text: adv }));
    }

    /* ---------------------------------------------------------- 2. channels */
    root.appendChild(h('section', { class: 'lg-section', 'aria-labelledby': 'lg-k2' },
      h('h3', { id: 'lg-k2', text: 'Release channels' }),
      h('p', { class: 'lg-muted', text: 'Gateway API ships as CRDs in two bundles per release. You pick one when you install it.' }),
      h('div', { class: 'lg-channels' },
        h('article', { class: 'lg-channel std' }, h('div', { class: 'lg-channel-h' }, A.badge('std', 'Standard'), h('b', { text: 'Stable and compatible' })),
          h('p', { text: 'Resources and fields that reached Beta or GA. In ' + UPSTREAM + ' that is GatewayClass, Gateway, HTTPRoute, GRPCRoute, TLSRoute, TCPRoute, UDPRoute, ListenerSet, ReferenceGrant and BackendTLSPolicy, all served as v1. This is the recommended default.' })),
        h('article', { class: 'lg-channel exp' }, h('div', { class: 'lg-channel-h' }, A.badge('exp', 'Experimental'), h('b', { text: 'Everything in Standard, plus what is still changing' })),
          h('p', { text: 'Adds Alpha resources (the XBackend, XBackendTrafficPolicy, XMesh and XTelemetryPolicy kinds in the x-k8s.io group) and new fields before they graduate, such as session persistence, the ExternalAuth filter and listener filters. No compatibility guarantees: breaking changes can land in any release.' }))),
      h('div', { class: 'lg-channel-cmds' },
        A.code(['# Standard channel (recommended)', 'kubectl apply --server-side -f https://github.com/kubernetes-sigs/gateway-api/releases/download/' + UPSTREAM + '/standard-install.yaml', '', '# Experimental channel (superset of Standard)', 'kubectl apply --server-side -f https://github.com/kubernetes-sigs/gateway-api/releases/download/' + UPSTREAM + '/experimental-install.yaml'].join('\n'), { title: 'Install the CRDs', compact: true })),
      h('p', { class: 'lg-muted small', text: 'Use --server-side: the Experimental CRDs are too large for a client-side apply. Since v1.5 a ValidatingAdmissionPolicy (safe-upgrades.gateway.networking.k8s.io) blocks installing Experimental CRDs over Standard ones and blocks downgrades below 1.5. Delete it first if you really mean to do either.' })));

    /* ---------------------------------------------------------- 3. matrix */
    var M = [
      /* res, feature, level, channel, since, conformance feature */
      ['Gateway', 'HTTPS listener with TLS termination', 'Core', 'Standard', 'v1.0', 'Gateway'],
      ['Gateway', 'Static addresses', 'Extended', 'Standard', '', 'GatewayStaticAddresses'],
      ['Gateway', 'Gateway infrastructure labels and annotations', 'Extended', 'Standard', '', 'GatewayInfrastructure'],
      ['Gateway', 'Frontend client certificate validation (mTLS)', 'Extended', 'Standard', 'v1.5', 'GatewayFrontendClientCertificateValidation'],
      ['Gateway', 'Client certificate used to connect to backends', 'Extended', 'Standard', '', 'GatewayBackendClientCertificate'],
      ['ListenerSet', 'Listeners defined outside the Gateway', 'Extended', 'Standard', 'v1.5', 'ListenerSet'],
      ['Gateway', 'Address routability', 'Extended', 'Experimental', 'v1.7', 'GatewayAddressRoutability'],
      ['Gateway', 'Pre-routing listener filters', 'Extended', 'Experimental', 'v1.7', 'GatewayListenerFilters'],
      ['HTTPRoute', 'Path and header matching (Exact, PathPrefix)', 'Core', 'Standard', 'v1.0', 'HTTPRoute'],
      ['HTTPRoute', 'Weighted backendRefs', 'Core', 'Standard', 'v1.0', 'HTTPRoute'],
      ['HTTPRoute', 'Request header modifier', 'Core', 'Standard', 'v1.0', 'HTTPRoute'],
      ['HTTPRoute', 'Request redirect: host and 301/302', 'Core', 'Standard', 'v1.0', 'HTTPRoute'],
      ['HTTPRoute', 'Request redirect: scheme, port, path, 303/307/308', 'Extended', 'Standard', '', 'HTTPRouteSchemeRedirect, HTTPRoutePortRedirect, HTTPRoutePathRedirect'],
      ['HTTPRoute', 'Query parameter matching', 'Extended', 'Standard', '', 'HTTPRouteQueryParamMatching'],
      ['HTTPRoute', 'Method matching', 'Extended', 'Standard', '', 'HTTPRouteMethodMatching'],
      ['HTTPRoute', 'Response header modifier', 'Extended', 'Standard', '', 'HTTPRouteResponseHeaderModification'],
      ['HTTPRoute', 'URL rewrite (host, path)', 'Extended', 'Standard', '', 'HTTPRouteHostRewrite, HTTPRoutePathRewrite'],
      ['HTTPRoute', 'Request mirroring', 'Extended', 'Standard', '', 'HTTPRouteRequestMirror'],
      ['HTTPRoute', 'Mirror a percentage of requests', 'Extended', 'Standard', '', 'HTTPRouteRequestPercentageMirror'],
      ['HTTPRoute', 'Request and backend timeouts', 'Extended', 'Standard', '', 'HTTPRouteRequestTimeout, HTTPRouteBackendTimeout'],
      ['HTTPRoute', 'Retry on status codes and connection errors', 'Extended', 'Standard', 'v1.7', 'HTTPRouteRetryCodes, HTTPRouteRetryConnectionError'],
      ['HTTPRoute', 'Retry backoff', 'Impl', 'Standard', 'v1.7', ''],
      ['HTTPRoute', 'CORS filter', 'Extended', 'Standard', 'v1.5', 'HTTPRouteCORS'],
      ['HTTPRoute', 'Named rules (rules[].name)', 'Extended', 'Standard', '', 'HTTPRouteNamedRouteRule'],
      ['HTTPRoute', 'WebSocket and h2c to the backend', 'Extended', 'Standard', '', 'HTTPRouteBackendProtocolWebSocket, HTTPRouteBackendProtocolH2C'],
      ['HTTPRoute', 'Regular expression matches', 'Impl', 'Standard', '', ''],
      ['HTTPRoute', 'External authorization filter', 'Extended', 'Experimental', '', 'HTTPRouteExternalAuth'],
      ['HTTPRoute', 'Session persistence', 'Extended', 'Experimental', '', ''],
      ['GRPCRoute', 'Routing on service, method and headers', 'Core', 'Standard', 'v1.1', 'GRPCRoute'],
      ['GRPCRoute', 'Request header modifier', 'Extended', 'Standard', 'v1.7', 'GRPCRouteRequestHeaderModifier'],
      ['TLSRoute', 'TLS passthrough, routing by SNI', 'Core', 'Standard', 'v1.5', 'TLSRoute'],
      ['TLSRoute', 'TLS terminate mode', 'Extended', 'Standard', 'v1.5', 'TLSRouteModeTerminate'],
      ['TLSRoute', 'Passthrough and Terminate listeners on one port', 'Extended', 'Standard', 'v1.7', 'TLSRouteModeMixed'],
      ['TCPRoute', 'Forward a TCP port to a backend', 'Extended', 'Standard', 'v1.6', 'TCPRoute'],
      ['UDPRoute', 'Forward a UDP port to a backend', 'Extended', 'Standard', 'v1.6', 'UDPRoute'],
      ['BackendTLSPolicy', 'TLS from the Gateway to the backend', 'Extended', 'Standard', 'v1.4', 'BackendTLSPolicy'],
      ['BackendTLSPolicy', 'Subject alternative name validation', 'Extended', 'Standard', '', 'BackendTLSPolicySANValidation'],
      ['BackendTLSPolicy', 'ClusterTrustBundle as CA source', 'Extended', 'Experimental', 'v1.7', 'ClusterTrustBundle'],
      ['ReferenceGrant', 'Cross-namespace references', 'Core', 'Standard', '', 'ReferenceGrant'],
      ['XBackend', 'Backends that are not Services', 'Extended', 'Experimental', '', '']
    ].map(function (r) { return { res: r[0], feat: r[1], lvl: r[2], ch: r[3], since: r[4], name: r[5] }; });

    var F = { lvl: 'all', ch: 'all', q: '', cls: '' };
    var tbody = h('tbody');
    var countEl = h('p', { class: 'lg-muted small' });
    var lvlSeg = A.segmented([{ id: 'all', label: 'All levels' }, { id: 'Core', label: 'Core' }, { id: 'Extended', label: 'Extended' }, { id: 'Impl', label: 'Implementation-specific' }], 'all', function (id) { F.lvl = id; renderM(); }, 'Support level');
    var chSeg = A.segmented([{ id: 'all', label: 'Both channels' }, { id: 'Standard', label: 'Standard' }, { id: 'Experimental', label: 'Experimental' }], 'all', function (id) { F.ch = id; renderM(); }, 'Channel');
    var search = h('input', { type: 'search', class: 'lg-search', placeholder: 'Filter: retry, CORS, HTTPRoute…', 'aria-label': 'Filter features' });
    search.addEventListener('input', function () { F.q = search.value.trim().toLowerCase(); renderM(); });
    var clsHost = h('div', { class: 'lg-cls-pick', hidden: true });
    var theadCluster = h('th', { class: 'lg-th-cl', hidden: true, text: 'Class reports' });
    var classes = [];
    var activeClass = null;

    function supportCell(r) {
      var td = h('td', { class: 'lg-td-cl', hidden: !activeClass });
      if (!activeClass) return td;
      if (!r.name) { td.appendChild(A.badge('plain', 'n/a')); return td; }
      var feats = (activeClass.supportedFeatures || []);
      var names = r.name.split(', ');
      var all = names.every(function (n) { return feats.indexOf(n) >= 0; });
      var some = names.some(function (n) { return feats.indexOf(n) >= 0; });
      td.appendChild(all ? A.badge('ok', 'supported') : some ? A.badge('warn', 'partly') : A.badge('plain', 'not reported'));
      return td;
    }
    function renderM() {
      A.clear(tbody);
      var list = M.filter(function (r) {
        if (F.lvl !== 'all' && r.lvl !== F.lvl) return false;
        if (F.ch !== 'all' && r.ch !== F.ch) return false;
        if (F.q && (r.res + ' ' + r.feat + ' ' + r.name).toLowerCase().indexOf(F.q) < 0) return false;
        return true;
      });
      var last = '';
      list.forEach(function (r) {
        tbody.appendChild(h('tr', { class: r.res !== last ? 'grp' : '' },
          h('td', { class: 'mono', text: r.res !== last ? r.res : '' }), h('td', { text: r.feat }),
          h('td', null, A.badge(r.lvl === 'Core' ? 'core' : r.lvl === 'Impl' ? 'impl' : 'ext', r.lvl === 'Impl' ? 'Implementation-specific' : r.lvl)),
          h('td', null, A.badge(r.ch === 'Standard' ? 'std' : 'exp', r.ch), r.since ? A.badge('plain', 'since ' + r.since) : null),
          supportCell(r), h('td', { class: 'mono small', text: r.name || '' })));
        last = r.res;
      });
      theadCluster.hidden = !activeClass;
      countEl.textContent = list.length + ' of ' + M.length + ' features shown.' + (activeClass ? ' The last column shows what ' + activeClass.name + ' reports in status.supportedFeatures.' : '');
    }
    var matrix = h('div', { class: 'lg-table-wrap' }, h('table', { class: 'lg-table lg-matrix' },
      h('thead', null, h('tr', null, h('th', { text: 'Resource' }), h('th', { text: 'Feature' }), h('th', { text: 'Support' }), h('th', { text: 'Channel in ' + UPSTREAM }), theadCluster, h('th', { text: 'Conformance feature name' }))), tbody));
    root.appendChild(h('section', { class: 'lg-section', 'aria-labelledby': 'lg-k3' },
      h('h3', { id: 'lg-k3', text: 'Feature matrix' }),
      h('p', { class: 'lg-muted', text: 'The main features by support level and channel, for Gateway API ' + UPSTREAM + '. A feature is usable on a cluster only if its CRD field is installed (channel) and the controller implements it (support level).' }),
      h('div', { class: 'lg-ann-ctl' }, lvlSeg, chSeg, search),
      clsHost, countEl, matrix));
    renderM();

    /* ---------------------------------------------------------- 4. this cluster */
    var clusterHost = h('section', { class: 'lg-section', 'aria-labelledby': 'lg-k4' });
    root.appendChild(clusterHost);
    clusterHost.appendChild(h('h3', { id: 'lg-k4', text: 'This cluster' }));
    var clusterBody = h('div', { class: 'lg-cluster-body' }, h('p', { class: 'lg-muted', text: 'Checking what is installed…' }));
    clusterHost.appendChild(clusterBody);

    function semver(v) { var m = /^v?(\d+)\.(\d+)\.(\d+)/.exec(v || ''); return m ? [+m[1], +m[2], +m[3]] : null; }
    function older(a, b) { a = semver(a); b = semver(b); if (!a || !b) return false; for (var i = 0; i < 3; i++) { if (a[i] !== b[i]) return a[i] < b[i]; } return false; }

    function render(data) {
      A.clear(clusterBody);
      data = data || {};
      var res = Array.isArray(data.resources) ? data.resources : [];
      var cls = Array.isArray(data.classes) ? data.classes : [];
      var bundle = data.bundle || null;
      var up = data.upstreamRelease || UPSTREAM;

      var sum = h('div', { class: 'lg-cl-sum' });
      sum.appendChild(h('div', { class: 'lg-cl-stat' }, h('span', { class: 'lg-lbl', text: 'Installed bundle' }), h('b', { text: bundle && bundle.version ? bundle.version : 'unknown' }), h('small', { text: bundle && bundle.channel ? bundle.channel + ' channel' : 'The CRDs carry no bundle annotation' })));
      sum.appendChild(h('div', { class: 'lg-cl-stat' }, h('span', { class: 'lg-lbl', text: 'Guide written for' }), h('b', { text: up }), h('small', { text: 'latest release this guide knows' })));
      var missing = res.filter(function (r) { return r && !r.version; });
      sum.appendChild(h('div', { class: 'lg-cl-stat' }, h('span', { class: 'lg-lbl', text: 'Kinds not installed' }), h('b', { text: String(missing.length) }), h('small', { text: missing.length ? 'listed below' : 'every kind in the table is present' })));
      clusterBody.appendChild(sum);
      if (bundle && bundle.version && older(bundle.version, up)) {
        clusterBody.appendChild(h('p', { class: 'lg-note' }, icon('info'), h('span', { text: 'This cluster runs ' + bundle.version + ', older than ' + up + '. Anything marked "since v1.7" above (for example HTTPRoute retry in the Standard channel) is not in the Standard bundle of ' + bundle.version + '. Fields can still exist if you installed the ' + (bundle.channel || 'experimental') + ' bundle.' })));
      }
      if (bundle && bundle.channel === 'experimental') {
        clusterBody.appendChild(h('p', { class: 'lg-note warn' }, icon('info'), h('span', { text: 'The Experimental bundle is installed. Experimental fields may change or disappear in an upgrade. Do not build production routes on them.' })));
      }

      /* resources */
      if (res.length) {
        var order = { standard: 0, experimental: 1, implementation: 2 };
        res = res.slice().sort(function (a, b) { return (order[a.channel] === undefined ? 3 : order[a.channel]) - (order[b.channel] === undefined ? 3 : order[b.channel]); });
        var rows = res.map(function (r) {
          var inst = !!r.version;
          var ch = r.channel === 'standard' ? A.badge('std', 'Standard') : r.channel === 'experimental' ? A.badge('exp', 'Experimental') : r.channel === 'implementation' ? A.badge('impl', 'Implementation-specific') : A.badge('plain', r.channel || 'unknown');
          return h('tr', { class: inst ? '' : 'missing' },
            h('td', { class: 'mono', text: r.kind || '?' }), h('td', { class: 'mono small', text: r.group || '' }),
            h('td', null, inst ? A.badge('ok', 'installed') : A.badge('bad', 'not installed')),
            h('td', { class: 'mono', text: inst ? r.version + (Array.isArray(r.servedVersions) && r.servedVersions.length > 1 ? '  (also ' + r.servedVersions.filter(function (v) { return v !== r.version; }).join(', ') + ')' : '') : '—' }),
            h('td', null, ch, r.installedChannel ? A.badge('plain', 'installed: ' + r.installedChannel) : null));
        });
        clusterBody.appendChild(h('h4', { class: 'lg-h4', text: 'Resources' }));
        clusterBody.appendChild(h('div', { class: 'lg-table-wrap' }, h('table', { class: 'lg-table' }, h('thead', null, h('tr', null, h('th', { text: 'Kind' }), h('th', { text: 'API group' }), h('th', { text: 'In cluster' }), h('th', { text: 'Version served' }), h('th', { text: 'Channel upstream' }))), h('tbody', null, rows))));
        if (missing.length) clusterBody.appendChild(h('p', { class: 'lg-muted small', text: 'A kind that is not installed cannot be used. Missing Gateway API kinds come from the install commands above. Implementation-specific kinds are optional: they exist only if you installed that controller\'s extension.' }));
      }

      /* classes */
      clusterBody.appendChild(h('h4', { class: 'lg-h4', text: 'What each GatewayClass reports' }));
      if (!cls.length) {
        clusterBody.appendChild(h('p', { class: 'lg-muted', text: 'No GatewayClass in this cluster.' }));
      } else {
        var anyEmpty = cls.some(function (c) { return !(Array.isArray(c.supportedFeatures) && c.supportedFeatures.length); });
        if (anyEmpty) clusterBody.appendChild(h('p', { class: 'lg-muted', text: 'A controller that reports nothing in status.supportedFeatures leaves you guessing: the API cannot tell you what it implements. Check its documentation and its conformance report, and test the feature on a spare route before you rely on it.' }));
        var grid = h('div', { class: 'lg-cls-grid' });
        cls.forEach(function (c) {
          var feats = Array.isArray(c.supportedFeatures) ? c.supportedFeatures : [];
          var card = h('article', { class: 'lg-cls' }, h('div', { class: 'lg-cls-h' }, h('b', { class: 'mono', text: c.name || '?' }), h('span', { class: 'mono small', text: c.controller || 'no controller' })));
          if (!feats.length) {
            card.appendChild(h('p', { class: 'lg-muted small', text: 'Does not report supported features.' }));
          } else {
            card.appendChild(h('p', { class: 'lg-muted small', text: feats.length + ' feature' + (feats.length === 1 ? '' : 's') + ' reported:' }));
            card.appendChild(h('div', { class: 'lg-featchips' }, feats.slice().sort().map(function (f) { return h('span', { class: 'lg-badge ext mono', text: String(f) }); })));
            var b = h('button', { type: 'button', class: 'lg-btn', 'aria-pressed': 'false' }, 'Show in the matrix');
            b.addEventListener('click', function () {
              activeClass = activeClass === c ? null : c;
              Array.prototype.forEach.call(grid.querySelectorAll('button'), function (x) { x.setAttribute('aria-pressed', 'false'); x.textContent = 'Show in the matrix'; });
              if (activeClass === c) { b.setAttribute('aria-pressed', 'true'); b.textContent = 'Hide from the matrix'; }
              renderM();
              if (activeClass) document.getElementById('lg-k3').scrollIntoView({ block: 'start', behavior: A.reduced() ? 'auto' : 'smooth' });
            });
            card.appendChild(b);
          }
          grid.appendChild(card);
        });
        clusterBody.appendChild(grid);
      }
      clusterBody.appendChild(A.code(['kubectl get crd | grep gateway.networking.k8s.io', 'kubectl get crd gateways.gateway.networking.k8s.io -o jsonpath=\'{.metadata.annotations}\'   # bundle-version and channel', 'kubectl get gatewayclass -o jsonpath=\'{range .items[*]}{.metadata.name}: {.status.supportedFeatures}{"\\n"}{end}\''].join('\n'), { title: 'Check by hand', compact: true }));
    }

    function renderOffline(reason) {
      A.clear(clusterBody);
      clusterBody.appendChild(h('p', { class: 'lg-muted', text: reason }));
      clusterBody.appendChild(A.code(['kubectl get crd | grep gateway.networking.k8s.io', 'kubectl get crd gateways.gateway.networking.k8s.io -o jsonpath=\'{.metadata.annotations}\'   # bundle-version and channel', 'kubectl get gatewayclass -o jsonpath=\'{range .items[*]}{.metadata.name}: {.status.supportedFeatures}{"\\n"}{end}\''].join('\n'), { title: 'Check by hand', compact: true }));
    }

    var ctl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    fetch('/api/capabilities', ctl ? { signal: ctl.signal } : undefined).then(function (r) {
      if (r.status === 404 || r.status === 405) { renderOffline('This version of the dashboard cannot list what is installed in your cluster. The general matrix above applies to any cluster running Gateway API ' + UPSTREAM + '.'); return null; }
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    }).then(function (data) { if (data) render(data); }).catch(function (e) {
      if (e && e.name === 'AbortError') return;
      renderOffline('Could not read the installed capabilities just now. The general matrix above still applies.');
    });

    return { cleanup: function () { if (ctl) ctl.abort(); } };
  });
})();
