/* Gateway API guide: the YAML catalogue.
   Every example shown in the guide is produced here, so one script can enumerate and dry-run all of them
   (see GatewayLearn.yaml.catalog()). Names match the dev setup: Gateway "edge" in "gateway-system",
   routes in "shop". Lines carry an optional feature tag so the Request flow topic can highlight what a toggle added. */
(function () {
  'use strict';
  var GL = window.GatewayLearn = window.GatewayLearn || {};
  var Y = GL.yaml = {};

  var GW = 'gateway.networking.k8s.io/v1';
  var EG = 'gateway.envoyproxy.io/v1alpha1';

  function ln(text, f) { return { t: text, f: f || null }; }
  function lines(arr, f) { return arr.map(function (t) { return ln(t, f); }); }
  function text(ls) { return ls.map(function (l) { return typeof l === 'string' ? l : l.t; }).join('\n'); }
  Y.text = text;

  /* ------------------------------------------------------------ Request flow */

  var PROTO = {
    http:  { listener: 'http',  proto: 'HTTP',  port: 80,   host: 'shop.example.com',      route: 'HTTPRoute', svc: 'orders',      svcPort: 8080, mirror: 'orders-v2' },
    https: { listener: 'https', proto: 'HTTPS', port: 443,  host: 'shop.example.com',      route: 'HTTPRoute', svc: 'orders',      svcPort: 8080, mirror: 'orders-v2' },
    grpc:  { listener: 'https', proto: 'HTTPS', port: 443,  host: 'grpc.shop.example.com', route: 'GRPCRoute', svc: 'orders-grpc', svcPort: 9000, mirror: 'orders-grpc-v2' },
    tls:   { listener: 'tls',   proto: 'TLS',   port: 443,  host: 'db.example.com',        route: 'TLSRoute',  svc: 'secure-db',   svcPort: 5432 },
    tcp:   { listener: 'tcp',   proto: 'TCP',   port: 5432, host: null,                    route: 'TCPRoute',  svc: 'postgres',    svcPort: 5432 }
  };
  Y.PROTO = PROTO;

  /* A grpc scenario is HTTPS when tls is on and plain HTTP (h2c) when it is off. */
  function proto(s) {
    var p = Object.assign({}, PROTO[s.proto]);
    if (s.proto === 'grpc' && !s.tls) { p.listener = 'http'; p.proto = 'HTTP'; p.port = 80; }
    return p;
  }
  Y.protoInfo = proto;

  var ALLOWED = [
    '    allowedRoutes:',
    '      namespaces:',
    '        from: Selector',
    '        selector:',
    '          matchExpressions:',
    '          - key: kubernetes.io/metadata.name',
    '            operator: In',
    '            values: ["shop"]'
  ];

  Y.gateway = function (s) {
    var p = proto(s), out = [];
    out.push(ln('apiVersion: ' + GW), ln('kind: Gateway'), ln('metadata:'), ln('  name: edge'), ln('  namespace: gateway-system'),
      ln('spec:'), ln('  gatewayClassName: envoy'), ln('  listeners:'),
      ln('  - name: ' + p.listener), ln('    protocol: ' + p.proto), ln('    port: ' + p.port));
    if (p.host) out.push(ln('    hostname: ' + p.host));
    if (s.proto === 'tls') {
      out.push(ln('    tls:', 'tls'), ln('      mode: Passthrough', 'tls'));
    } else if (p.proto === 'HTTPS') {
      out.push(ln('    tls:', 'tls'), ln('      mode: Terminate', 'tls'), ln('      certificateRefs:', 'tls'),
        ln('      - name: ' + (s.proto === 'grpc' ? 'grpc-shop-example-com-tls' : 'shop-example-com-tls'), 'tls'));
    }
    lines(ALLOWED).forEach(function (l) { out.push(l); });
    return out;
  };

  function parentRefs(s) {
    var p = proto(s);
    return [ln('  parentRefs:'), ln('  - name: edge'), ln('    namespace: gateway-system'), ln('    sectionName: ' + p.listener)];
  }

  Y.route = function (s) {
    var p = proto(s), f = s.features || {}, out = [];
    var name = { http: 'orders', https: 'orders', grpc: 'orders-grpc', tls: 'secure-db', tcp: 'postgres' }[s.proto];
    out.push(ln('apiVersion: ' + GW), ln('kind: ' + p.route), ln('metadata:'), ln('  name: ' + name), ln('  namespace: shop'), ln('spec:'));
    parentRefs(s).forEach(function (l) { out.push(l); });
    if (p.host) out.push(ln('  hostnames: ["' + p.host + '"]'));
    out.push(ln('  rules:'));
    if (s.proto === 'http' || s.proto === 'https') {
      out.push(ln('  - matches:'), ln('    - path:'), ln('        type: PathPrefix'), ln('        value: /orders'));
    } else if (s.proto === 'grpc') {
      out.push(ln('  - matches:'), ln('    - method:'), ln('        service: shop.Orders'), ln('        method: GetOrder'));
    } else {
      out.push(ln('  - backendRefs:'));
    }
    var web = s.proto === 'http' || s.proto === 'https' || s.proto === 'grpc';
    var filters = [];
    if (web && f.rewrite) {
      filters.push(ln('    - type: RequestHeaderModifier', 'rewrite'), ln('      requestHeaderModifier:', 'rewrite'), ln('        set:', 'rewrite'),
        ln('        - name: x-request-source', 'rewrite'), ln('          value: edge', 'rewrite'),
        ln('    - type: ResponseHeaderModifier', 'rewrite'), ln('      responseHeaderModifier:', 'rewrite'), ln('        add:', 'rewrite'),
        ln('        - name: x-served-by', 'rewrite'), ln('          value: edge', 'rewrite'));
    }
    if (web && f.mirror) {
      filters.push(ln('    - type: RequestMirror', 'mirror'), ln('      requestMirror:', 'mirror'), ln('        backendRef:', 'mirror'),
        ln('          name: ' + p.mirror, 'mirror'), ln('          port: ' + p.svcPort, 'mirror'));
    }
    if (filters.length) { out.push(ln('    filters:', filters[0].f)); filters.forEach(function (l) { out.push(l); }); }
    if (web) {
      out.push(ln('    backendRefs:'), ln('    - name: ' + p.svc), ln('      port: ' + p.svcPort));
    } else {
      out.push(ln('    - name: ' + p.svc), ln('      port: ' + p.svcPort));
    }
    if (s.proto === 'http' || s.proto === 'https') {
      if (f.timeout) out.push(ln('    timeouts:', 'timeout'), ln('      request: 5s', 'timeout'));
      if (f.retry) out.push(ln('    retry:', 'retry'), ln('      codes: [502, 503, 504]', 'retry'), ln('      attempts: 3', 'retry'));
    }
    return out;
  };

  function targetRef(s) {
    var p = proto(s);
    return ['  targetRefs:', '  - group: gateway.networking.k8s.io', '    kind: ' + p.route, '    name: ' + (s.proto === 'grpc' ? 'orders-grpc' : 'orders')];
  }

  Y.authPolicy = function (s) {
    var out = ['apiVersion: ' + EG, 'kind: SecurityPolicy', 'metadata:', '  name: ' + (s.authKind === 'oidc' ? 'orders-oidc' : 'orders-jwt'), '  namespace: shop', 'spec:'].concat(targetRef(s));
    if (s.authKind === 'oidc') {
      out = out.concat(['  oidc:', '    provider:', '      issuer: https://login.example.com', '    clientID: orders-web', '    clientSecret:',
        '      name: orders-oidc-client', '    redirectURL: https://shop.example.com/orders/oauth2/callback', '    logoutPath: /orders/logout']);
    } else {
      out = out.concat(['  jwt:', '    providers:', '    - name: login', '      issuer: https://login.example.com',
        '      remoteJWKS:', '        uri: https://login.example.com/.well-known/jwks.json']);
    }
    return lines(out, 'auth');
  };

  Y.rateLimitPolicy = function (s) {
    var out = ['apiVersion: ' + EG, 'kind: BackendTrafficPolicy', 'metadata:', '  name: orders-rate-limit', '  namespace: shop', 'spec:'].concat(targetRef(s)).concat([
      '  rateLimit:', '    local:', '      rules:', '      - limit:', '          requests: 100', '          unit: Minute']);
    return lines(out, 'ratelimit');
  };

  /* Timeout and retry for gRPC have no field on GRPCRoute, so they go through the Envoy Gateway policy. */
  Y.grpcTrafficPolicy = function (s) {
    var f = s.features || {};
    var out = ['apiVersion: ' + EG, 'kind: BackendTrafficPolicy', 'metadata:', '  name: orders-grpc-traffic', '  namespace: shop', 'spec:'].concat(targetRef(s));
    if (f.timeout) out = out.concat(['  timeout:', '    http:', '      requestTimeout: 5s']);
    if (f.retry) out = out.concat(['  retry:', '    numRetries: 3', '    retryOn:', '      triggers: ["unavailable", "connect-failure"]']);
    return lines(out, f.retry ? 'retry' : 'timeout');
  };

  Y.backendTLS = function (s) {
    var p = proto(s);
    return lines(['apiVersion: ' + GW, 'kind: BackendTLSPolicy', 'metadata:', '  name: ' + p.svc + '-tls', '  namespace: shop', 'spec:',
      '  targetRefs:', '  - group: ""', '    kind: Service', '    name: ' + p.svc,
      '  validation:', '    caCertificateRefs:', '    - group: ""', '      kind: ConfigMap', '      name: ' + p.svc + '-ca',
      '    hostname: ' + p.svc + '.shop.svc.cluster.local'], 'btls');
  };

  Y.clientTrafficPolicy = function () {
    return lines(['apiVersion: ' + EG, 'kind: ClientTrafficPolicy', 'metadata:', '  name: edge-client-tls', '  namespace: gateway-system', 'spec:',
      '  targetRefs:', '  - group: gateway.networking.k8s.io', '    kind: Gateway', '    name: edge',
      '  tls:', '    minVersion: "1.3"'], 'tls');
  };

  /* ------------------------------------------------------------- Objects */

  Y.objects = {
    GatewayClass: [
      'apiVersion: ' + GW, 'kind: GatewayClass', 'metadata:', '  name: example-class', 'spec:',
      '  controllerName: gateway.envoyproxy.io/gatewayclass-controller'],
    Gateway: [
      'apiVersion: ' + GW, 'kind: Gateway', 'metadata:', '  name: edge', '  namespace: gateway-system', 'spec:',
      '  gatewayClassName: envoy', '  listeners:', '  - name: http', '    protocol: HTTP', '    port: 80',
      '    allowedRoutes:', '      namespaces:', '        from: Same'],
    HTTPRoute: [
      'apiVersion: ' + GW, 'kind: HTTPRoute', 'metadata:', '  name: orders', '  namespace: shop', 'spec:',
      '  parentRefs:', '  - name: edge', '    namespace: gateway-system', '  hostnames: ["shop.example.com"]', '  rules:',
      '  - matches:', '    - path:', '        type: PathPrefix', '        value: /orders', '    backendRefs:', '    - name: orders', '      port: 8080'],
    GRPCRoute: [
      'apiVersion: ' + GW, 'kind: GRPCRoute', 'metadata:', '  name: orders-grpc', '  namespace: shop', 'spec:',
      '  parentRefs:', '  - name: edge', '    namespace: gateway-system', '  rules:',
      '  - matches:', '    - method:', '        service: shop.Orders', '        method: GetOrder', '    backendRefs:', '    - name: orders-grpc', '      port: 9000'],
    TLSRoute: [
      'apiVersion: ' + GW, 'kind: TLSRoute', 'metadata:', '  name: secure-db', '  namespace: shop', 'spec:',
      '  parentRefs:', '  - name: edge', '    namespace: gateway-system', '    sectionName: tls', '  hostnames: ["db.example.com"]', '  rules:',
      '  - backendRefs:', '    - name: secure-db', '      port: 5432'],
    TCPRoute: [
      'apiVersion: ' + GW, 'kind: TCPRoute', 'metadata:', '  name: postgres', '  namespace: shop', 'spec:',
      '  parentRefs:', '  - name: edge', '    namespace: gateway-system', '    sectionName: tcp', '  rules:',
      '  - backendRefs:', '    - name: postgres', '      port: 5432'],
    UDPRoute: [
      'apiVersion: ' + GW, 'kind: UDPRoute', 'metadata:', '  name: dns', '  namespace: shop', 'spec:',
      '  parentRefs:', '  - name: edge', '    namespace: gateway-system', '    sectionName: udp', '  rules:',
      '  - backendRefs:', '    - name: coredns', '      port: 53'],
    ReferenceGrant: [
      'apiVersion: ' + GW, 'kind: ReferenceGrant', 'metadata:', '  name: allow-shop-routes', '  namespace: payments', 'spec:',
      '  from:', '  - group: gateway.networking.k8s.io', '    kind: HTTPRoute', '    namespace: shop',
      '  to:', '  - group: ""', '    kind: Service', '    name: ledger'],
    BackendTLSPolicy: [
      'apiVersion: ' + GW, 'kind: BackendTLSPolicy', 'metadata:', '  name: orders-tls', '  namespace: shop', 'spec:',
      '  targetRefs:', '  - group: ""', '    kind: Service', '    name: orders',
      '  validation:', '    caCertificateRefs:', '    - group: ""', '      kind: ConfigMap', '      name: orders-ca',
      '    hostname: orders.shop.svc.cluster.local'],
    ListenerSet: [
      'apiVersion: ' + GW, 'kind: ListenerSet', 'metadata:', '  name: shop-listeners', '  namespace: shop', 'spec:',
      '  parentRef:', '    group: gateway.networking.k8s.io', '    kind: Gateway', '    name: edge', '    namespace: gateway-system',
      '  listeners:', '  - name: shop-https', '    protocol: HTTPS', '    port: 8443', '    hostname: shop.example.com',
      '    tls:', '      mode: Terminate', '      certificateRefs:', '      - name: shop-example-com-tls'],
    SecurityPolicy: [
      'apiVersion: ' + EG, 'kind: SecurityPolicy', 'metadata:', '  name: orders-basic-auth', '  namespace: shop', 'spec:',
      '  targetRefs:', '  - group: gateway.networking.k8s.io', '    kind: HTTPRoute', '    name: orders',
      '  basicAuth:', '    users:', '      name: orders-users'],
    BackendTrafficPolicy: [
      'apiVersion: ' + EG, 'kind: BackendTrafficPolicy', 'metadata:', '  name: orders-traffic', '  namespace: shop', 'spec:',
      '  targetRefs:', '  - group: gateway.networking.k8s.io', '    kind: HTTPRoute', '    name: orders',
      '  timeout:', '    http:', '      requestTimeout: 5s'],
    ClientTrafficPolicy: [
      'apiVersion: ' + EG, 'kind: ClientTrafficPolicy', 'metadata:', '  name: edge-client', '  namespace: gateway-system', 'spec:',
      '  targetRefs:', '  - group: gateway.networking.k8s.io', '    kind: Gateway', '    name: edge',
      '  clientIPDetection:', '    xForwardedFor:', '      numTrustedHops: 1']
  };
  /* Gateway that accepts ListenerSets (shown next to the ListenerSet). */
  Y.gatewayAllowingListenerSets = [
    'apiVersion: ' + GW, 'kind: Gateway', 'metadata:', '  name: edge', '  namespace: gateway-system', 'spec:',
    '  gatewayClassName: envoy',
    '  allowedListeners:', '    namespaces:', '      from: Selector', '      selector:', '        matchLabels:', '          shared-gateway-access: "true"',
    '  listeners:', '  - name: http', '    protocol: HTTP', '    port: 80'];
  Y.gatewayCrossNs = [
    'apiVersion: ' + GW, 'kind: Gateway', 'metadata:', '  name: edge', '  namespace: gateway-system', 'spec:',
    '  gatewayClassName: envoy', '  listeners:', '  - name: http', '    protocol: HTTP', '    port: 80',
    '    allowedRoutes:', '      namespaces:', '        from: Selector', '        selector:', '          matchLabels:', '            shared-gateway-access: "true"'];

  /* ------------------------------------------------------- Troubleshooting */

  Y.troubleshooting = {
    allowSelector: [
      'apiVersion: ' + GW, 'kind: Gateway', 'metadata:', '  name: edge', '  namespace: gateway-system', 'spec:',
      '  gatewayClassName: envoy', '  listeners:', '  - name: http', '    protocol: HTTP', '    port: 80',
      '    allowedRoutes:', '      namespaces:', '        from: Selector', '        selector:', '          matchExpressions:',
      '          - key: kubernetes.io/metadata.name', '            operator: In', '            values: ["shop", "payments"]'],
    referenceGrant: Y.objects.ReferenceGrant,
    routeFixHostname: [
      'apiVersion: ' + GW, 'kind: HTTPRoute', 'metadata:', '  name: docs', '  namespace: internal-tools', 'spec:',
      '  parentRefs:', '  - name: edge', '    namespace: gateway-system', '    sectionName: http',
      '  hostnames: ["docs.example.com"]', '  rules:', '  - backendRefs:', '    - name: docs', '      port: 80'],
    routeFixBackend: [
      'apiVersion: ' + GW, 'kind: HTTPRoute', 'metadata:', '  name: recommendations', '  namespace: shop', 'spec:',
      '  parentRefs:', '  - name: edge', '    namespace: gateway-system', '    sectionName: http',
      '  hostnames: ["shop.example.com"]', '  rules:', '  - matches:', '    - path:', '        type: PathPrefix', '        value: /recommendations',
      '    backendRefs:', '    - name: recommendations', '      port: 8080'],
    gatewayTls: [
      'apiVersion: ' + GW, 'kind: Gateway', 'metadata:', '  name: edge', '  namespace: gateway-system', 'spec:',
      '  gatewayClassName: envoy', '  listeners:', '  - name: https', '    protocol: HTTPS', '    port: 443', '    hostname: "*.example.com"',
      '    tls:', '      mode: Terminate', '      certificateRefs:', '      - name: example-com-tls'],
    gatewayTlsCrossNs: [
      'apiVersion: ' + GW, 'kind: Gateway', 'metadata:', '  name: edge', '  namespace: gateway-system', 'spec:',
      '  gatewayClassName: envoy', '  listeners:', '  - name: https', '    protocol: HTTPS', '    port: 443', '    hostname: "*.example.com"',
      '    tls:', '      mode: Terminate', '      certificateRefs:', '      - name: example-com-tls', '        namespace: cert-store'],
    certGrant: [
      'apiVersion: ' + GW, 'kind: ReferenceGrant', 'metadata:', '  name: allow-edge-certs', '  namespace: cert-store', 'spec:',
      '  from:', '  - group: gateway.networking.k8s.io', '    kind: Gateway', '    namespace: gateway-system',
      '  to:', '  - group: ""', '    kind: Secret', '    name: example-com-tls'],
    sectionName: [
      'apiVersion: ' + GW, 'kind: HTTPRoute', 'metadata:', '  name: orders', '  namespace: shop', 'spec:',
      '  parentRefs:', '  - name: edge', '    namespace: gateway-system', '    sectionName: http',
      '  rules:', '  - backendRefs:', '    - name: orders', '      port: 8080']
  };

  /* --------------------------------------------------- Traffic splitting */

  /* o = { name, backends: [{name, port, weight}], header?: {name, value, backends}, mirror?: {name, port} }.
     Returns the HTTPRoute YAML as a string. */
  Y.split = function (o) {
    var out = ['apiVersion: ' + GW, 'kind: HTTPRoute', 'metadata:', '  name: ' + o.name, '  namespace: shop', 'spec:',
      '  parentRefs:', '  - name: edge', '    namespace: gateway-system', '    sectionName: http', '  hostnames: ["shop.example.com"]', '  rules:'];
    function refs(list) {
      var r = ['    backendRefs:'];
      list.forEach(function (b) {
        r.push('    - name: ' + b.name, '      port: ' + b.port);
        if (b.weight !== null && b.weight !== undefined) r.push('      weight: ' + b.weight);
      });
      return r;
    }
    function rule(blocks) {
      var flat = [].concat.apply([], blocks);
      flat[0] = '  - ' + flat[0].slice(4);
      return flat;
    }
    if (o.header) {
      out = out.concat(rule([['    matches:', '    - headers:', '      - name: ' + o.header.name, '        value: ' + o.header.value], refs(o.header.backends)]));
    }
    var blocks = [];
    if (o.mirror) {
      var mb = ['    filters:', '    - type: RequestMirror', '      requestMirror:', '        backendRef:', '          name: ' + o.mirror.name, '          port: ' + o.mirror.port];
      if (o.mirror.percent !== undefined && o.mirror.percent < 100) mb.push('        percent: ' + o.mirror.percent);
      blocks.push(mb);
    }
    blocks.push(refs(o.backends));
    out = out.concat(rule(blocks));
    return out.join('\n');
  };

  Y.splitCatalog = function () {
    var b = function (n, w) { return { name: 'orders-' + n, port: 8080, weight: w }; };
    return [
      { id: 'split.canary', text: Y.split({ name: 'orders-split', backends: [b('v1', 90), b('v2', 10)] }) },
      { id: 'split.bluegreen.blue', text: Y.split({ name: 'orders-split', backends: [b('v1', 100), b('v2', 0)] }) },
      { id: 'split.bluegreen.green', text: Y.split({ name: 'orders-split', backends: [b('v1', 0), b('v2', 100)] }) },
      { id: 'split.three', text: Y.split({ name: 'orders-split', backends: [b('v1', 50), b('v2', 30), b('v3', 20)] }) },
      { id: 'split.header', text: Y.split({ name: 'orders-split', header: { name: 'x-canary', value: '"true"', backends: [b('v2', null)] }, backends: [b('v1', null)] }) },
      { id: 'split.mirror', text: Y.split({ name: 'orders-split', backends: [b('v1', null)], mirror: { name: 'orders-v2', port: 8080, percent: 50 } }) },
      { id: 'split.mirror100', text: Y.split({ name: 'orders-split', backends: [b('v1', null)], mirror: { name: 'orders-v2', port: 8080, percent: 100 } }) },
      { id: 'objects.gateway.allowsShop', text: ['apiVersion: ' + GW, 'kind: Gateway', 'metadata:', '  name: edge', '  namespace: gateway-system', 'spec:', '  gatewayClassName: envoy', '  listeners:', '  - name: http', '    protocol: HTTP', '    port: 80'].concat(ALLOWED).join('\n') }
    ];
  };

  /* ----------------------------------------------------------- the catalogue
     catalog() returns every distinct example as { id, text } for dry-run validation. */
  Y.catalog = function () {
    var seen = {}, res = [];
    function add(id, t) { t = typeof t === 'string' ? t : text(t); if (seen[t]) return; seen[t] = 1; res.push({ id: id, text: t }); }
    var protos = ['http', 'https', 'grpc', 'tls', 'tcp'];
    protos.forEach(function (pr) {
      [true, false].forEach(function (tls) {
        if ((pr === 'tls' || pr === 'tcp') && !tls) return;
        var base = { proto: pr, tls: tls, authKind: 'jwt' };
        add('flow.gateway.' + pr + (tls ? '.tls' : ''), Y.gateway(base));
        for (var m = 0; m < 16; m++) {
          var f = { rewrite: !!(m & 1), mirror: !!(m & 2), timeout: !!(m & 4), retry: !!(m & 8) };
          add('flow.route.' + pr + '.' + m, Y.route(Object.assign({}, base, { features: f })));
          if (pr === 'grpc') add('flow.grpcpolicy.' + m, Y.grpcTrafficPolicy(Object.assign({}, base, { features: f })));
        }
        if (pr === 'http' || pr === 'https' || pr === 'grpc') {
          add('flow.auth.jwt.' + pr, Y.authPolicy(base));
          add('flow.auth.oidc.' + pr, Y.authPolicy(Object.assign({}, base, { authKind: 'oidc' })));
          add('flow.ratelimit.' + pr, Y.rateLimitPolicy(base));
          add('flow.btls.' + pr, Y.backendTLS(base));
        }
      });
    });
    add('flow.ctp', Y.clientTrafficPolicy());
    Object.keys(Y.objects).forEach(function (k) { add('objects.' + k, Y.objects[k].join('\n')); });
    add('objects.gatewayAllowingListenerSets', Y.gatewayAllowingListenerSets.join('\n'));
    add('objects.gatewayCrossNs', Y.gatewayCrossNs.join('\n'));
    Object.keys(Y.troubleshooting).forEach(function (k) { add('trouble.' + k, Y.troubleshooting[k].join('\n')); });
    (Y.splitCatalog ? Y.splitCatalog() : []).forEach(function (e) { add(e.id, e.text); });
    return res;
  };
})();
