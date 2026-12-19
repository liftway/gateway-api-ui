/* Gateway API guide: Request flow.
   The scenario (protocol, toggles, failure) is turned into a timeline of steps for the shared pipeline.
   Every statement about support levels comes from the Gateway API v1.7 types and release notes and from the
   Envoy Gateway documentation; see the journal for the list of pages. */
(function () {
  'use strict';
  var GL = window.GatewayLearn;

  GL.register('request-flow', function (root, A) {
    var h = A.h, icon = A.icon, Y = A.yaml, C = GL.cases;
    var STAGE = ['client', 'gateway', 'listener', 'route', 'backend', 'pod'];
    var STAGE_NAME = ['Client', 'Gateway', 'Listener', 'Route', 'Backend', 'Pod'];

    var S = {
      proto: 'https', tls: true, authKind: 'jwt',
      features: { btls: false, auth: false, rewrite: false, timeout: false, retry: false, ratelimit: false, mirror: false },
      fail: false, failStage: 2, failCause: null, lastToggled: null
    };

    /* Playback state belongs to the person: U.paused is their last choice (pause or play), kept with the protocol,
       the enabled settings and the speed in localStorage. A toggle never changes it. */
    var U = { paused: false };
    var speed = 1;
    var STORE_KEY = 'gwui.learn.flow.v1';
    function readStore() { try { var raw = window.localStorage.getItem(STORE_KEY); return raw ? JSON.parse(raw) : null; } catch (e) { return null; } }
    function writeStore() {
      try { window.localStorage.setItem(STORE_KEY, JSON.stringify({ proto: S.proto, tls: S.tls, features: S.features, authKind: S.authKind, speed: speed, paused: U.paused })); } catch (e) { /* storage may be blocked */ }
    }
    function clearStore() { try { window.localStorage.removeItem(STORE_KEY); } catch (e) { /* ignore */ } }
    function defaults() {
      S.proto = 'https'; S.tls = true; S.authKind = 'jwt'; S.fail = false; S.failStage = 2; S.failCause = null;
      Object.keys(S.features).forEach(function (k) { S.features[k] = false; });
      U.paused = false; speed = 1;
    }
    (function restore() {
      var d = readStore(); if (!d || typeof d !== 'object') return;
      if (['http', 'https', 'grpc', 'tls', 'tcp'].indexOf(d.proto) >= 0) S.proto = d.proto;
      S.tls = S.proto === 'http' ? false : S.proto === 'https' ? true : (typeof d.tls === 'boolean' ? d.tls : true);
      if (d.authKind === 'jwt' || d.authKind === 'oidc') S.authKind = d.authKind;
      var web = S.proto === 'http' || S.proto === 'https' || S.proto === 'grpc';
      if (d.features && typeof d.features === 'object') Object.keys(S.features).forEach(function (k) { S.features[k] = web && d.features[k] === true; });
      if (d.speed === 0.5 || d.speed === 1 || d.speed === 2) speed = d.speed;
      if (typeof d.paused === 'boolean') U.paused = d.paused;
    })();

    var PROTOS = [
      { id: 'http', label: 'HTTP' }, { id: 'https', label: 'HTTPS' }, { id: 'grpc', label: 'gRPC' },
      { id: 'tls', label: 'TLS passthrough' }, { id: 'tcp', label: 'TCP' }
    ];

    /* ------------------------------------------------------------ feature model */
    function isWeb() { return S.proto === 'http' || S.proto === 'https' || S.proto === 'grpc'; }
    function isGrpc() { return S.proto === 'grpc'; }
    var NO_L7 = 'The Gateway cannot read inside this stream, so it has nothing to rewrite, time, retry or authenticate at the HTTP level.';

    var FEATURES = [
      { id: 'tls', label: 'TLS termination', icon: 'lock', where: 2,
        avail: function () { return S.proto === 'http' || S.proto === 'https' || S.proto === 'grpc'; },
        why: function () { return S.proto === 'tls' ? 'Passthrough means the Gateway does not terminate TLS. A TLSRoute can terminate instead (mode: Terminate on the listener).' : 'A plain TCP listener has no TLS to terminate.'; },
        api: function () { return { channel: 'Standard', level: 'Core' }; },
        on: function () { return S.tls; },
        where_: 'Gateway listener', field: 'listeners[].tls.mode: Terminate',
        text: function () { return 'The listener decrypts HTTPS with a certificate from a Secret. Everything behind it, including route filters and policies, sees plain HTTP. The optional ClientTrafficPolicy below is an Envoy Gateway resource: it sets client-side TLS options such as the minimum TLS version.'; } },
      { id: 'btls', label: 'Backend TLS', icon: 'shield-check', where: 4,
        avail: function () { return isWeb(); }, why: function () { return NO_L7; },
        api: function () { return { channel: 'Standard', level: 'Extended', since: 'v1.4' }; },
        where_: 'BackendTLSPolicy on the Service', field: 'validation.caCertificateRefs, validation.hostname',
        text: function () { return 'The Gateway opens a TLS connection to the Pod and checks its certificate against a CA you provide. Without it the last hop is plain HTTP. In the Standard channel since v1.4.'; } },
      { id: 'auth', label: 'Authentication', icon: 'key-round', where: 3,
        avail: function () { return isWeb(); }, why: function () { return NO_L7; },
        api: function () { return { impl: true }; },
        where_: 'SecurityPolicy (Envoy Gateway)', field: 'spec.jwt or spec.oidc',
        text: function () { return 'The proxy validates a token before the request reaches your Service: ' + (S.authKind === 'oidc' ? 'OIDC sends an unauthenticated browser to the identity provider.' : 'JWT checks the signature and issuer against a JWKS.') + ' The Gateway API has no standard authentication object. SecurityPolicy is specific to Envoy Gateway, and other controllers use their own resources. The API only defines an Experimental ExternalAuth filter.'; } },
      { id: 'rewrite', label: 'Header rewrite', icon: 'shuffle', where: 3,
        avail: function () { return isWeb(); }, why: function () { return NO_L7; },
        api: function () { return { channel: 'Standard', level: 'Core' }; },
        where_: isGrpc() ? 'GRPCRoute filters' : 'HTTPRoute filters', field: 'filters[].type: RequestHeaderModifier, ResponseHeaderModifier',
        text: function () { return 'Filters on the route edit headers on the way in (set, add, remove) and on the way out. RequestHeaderModifier is Core. ResponseHeaderModifier is Extended: check supportedFeatures.'; } },
      { id: 'timeout', label: 'Timeout', icon: 'timer', where: 3,
        avail: function () { return isWeb(); }, why: function () { return NO_L7; },
        api: function () { return isGrpc() ? { impl: true } : { channel: 'Standard', level: 'Extended' }; },
        where_: function () { return isGrpc() ? 'BackendTrafficPolicy (Envoy Gateway)' : 'HTTPRoute rule'; }, field: function () { return isGrpc() ? 'spec.timeout.http.requestTimeout' : 'rules[].timeouts.request'; },
        text: function () { return isGrpc() ? 'GRPCRoute has no timeout field, so this example uses an Envoy Gateway BackendTrafficPolicy. When the clock runs out the proxy answers with a timeout error and drops the Pod connection.' : 'timeouts.request is the budget for the whole request, retries included. When it runs out the Gateway returns a timeout error (504 on Envoy). timeouts.backendRequest limits a single attempt. Extended support.'; } },
      { id: 'retry', label: 'Retry', icon: 'rotate-cw', where: 3,
        avail: function () { return isWeb(); }, why: function () { return NO_L7; },
        api: function () { return isGrpc() ? { impl: true } : { channel: 'Standard', level: 'Extended', since: 'v1.7' }; },
        where_: function () { return isGrpc() ? 'BackendTrafficPolicy (Envoy Gateway)' : 'HTTPRoute rule'; }, field: function () { return isGrpc() ? 'spec.retry' : 'rules[].retry.codes, attempts'; },
        text: function () { return isGrpc() ? 'GRPCRoute has no retry field. The Envoy Gateway BackendTrafficPolicy retries on the triggers you list.' : 'attempts counts retries after the first try. codes lists the status codes that trigger a retry; connection errors are retried too. The retry field is in the Standard channel since v1.7 (Extended support). backoff is implementation-specific.'; } },
      { id: 'ratelimit', label: 'Rate limit', icon: 'gauge', where: 3,
        avail: function () { return isWeb(); }, why: function () { return NO_L7; },
        api: function () { return { impl: true }; },
        where_: 'BackendTrafficPolicy (Envoy Gateway)', field: 'spec.rateLimit.local',
        text: function () { return 'The proxy counts requests and answers 429 over the limit. The Gateway API has no rate limit resource. This example is a local limit, counted per proxy replica. A global limit (shared across replicas) needs Redis.'; } },
      { id: 'mirror', label: 'Mirroring', icon: 'copy-plus', where: 3,
        avail: function () { return isWeb(); }, why: function () { return NO_L7; },
        api: function () { return { channel: 'Standard', level: 'Extended' }; },
        where_: function () { return isGrpc() ? 'GRPCRoute filters' : 'HTTPRoute filters'; }, field: 'filters[].type: RequestMirror',
        text: function () { return 'The Gateway sends a copy of each request to a second backend and ignores whatever it answers. Use it to try a new version on real traffic. Extended support (feature HTTPRouteRequestMirror).'; } }
    ];
    var FEAT = {}; FEATURES.forEach(function (f) { FEAT[f.id] = f; });
    /* The order in which settings act on a request, and where each one lives. */
    var ACT_ORDER = ['tls', 'auth', 'ratelimit', 'rewrite', 'mirror', 'timeout', 'retry', 'btls'];
    var ROUTE_NAME = { http: 'orders', https: 'orders', grpc: 'orders-grpc', tls: 'secure-db', tcp: 'postgres' };
    function routeObj() { return Y.protoInfo(S).route + ' ' + ROUTE_NAME[S.proto]; }
    var META = {
      tls: { res: 'Gateway', obj: function () { var p = Y.protoInfo(S); return 'Listener ' + p.listener + ':' + p.port; }, card: function () { return 'gateway'; } },
      btls: { res: 'BackendTLSPolicy', obj: function () { return 'Service ' + Y.protoInfo(S).svc; }, card: function () { return 'btls'; } },
      auth: { res: 'SecurityPolicy', obj: routeObj, card: function () { return 'auth'; } },
      ratelimit: { res: 'BackendTrafficPolicy', obj: routeObj, card: function () { return 'ratelimit'; } },
      rewrite: { res: function () { return Y.protoInfo(S).route; }, obj: routeObj, card: function () { return 'route'; } },
      mirror: { res: function () { return Y.protoInfo(S).route; }, obj: routeObj, card: function () { return 'route'; } },
      timeout: { res: function () { return isGrpc() ? 'BackendTrafficPolicy' : Y.protoInfo(S).route; }, obj: routeObj, card: function () { return isGrpc() ? 'grpcpolicy' : 'route'; } },
      retry: { res: function () { return isGrpc() ? 'BackendTrafficPolicy' : Y.protoInfo(S).route; }, obj: routeObj, card: function () { return isGrpc() ? 'grpcpolicy' : 'route'; } }
    };
    function apiText(a) {
      if (a.impl) return 'implementation-specific (Envoy Gateway)';
      return 'Gateway API, ' + a.channel + ' channel' + (a.level ? ', ' + a.level : '') + (a.since ? ', since ' + a.since : '');
    }
    function val(x) { return typeof x === 'function' ? x() : x; }
    function featOn(id) { return id === 'tls' ? !!S.tls && FEAT.tls.avail() : !!S.features[id] && FEAT[id].avail(); }

    /* ------------------------------------------------------------ scenario text */
    function P() { return Y.protoInfo(S); }
    function labels() {
      return {
        http: { req: 'GET', ok: '200', sub: 'curl · browser', reqLine: 'GET /orders  Host: shop.example.com', okLine: '200 OK' },
        https: { req: 'GET', ok: '200', sub: 'curl · browser', reqLine: 'GET /orders  Host: shop.example.com', okLine: '200 OK' },
        grpc: { req: 'RPC', ok: 'OK', sub: 'gRPC client', reqLine: 'POST /shop.Orders/GetOrder  :authority grpc.shop.example.com', okLine: 'grpc-status 0 (OK)' },
        tls: { req: 'TLS', ok: 'data', sub: 'TLS client · SNI db.example.com', reqLine: 'ClientHello  SNI db.example.com', okLine: 'TLS stream established' },
        tcp: { req: 'TCP', ok: 'data', sub: 'psql', reqLine: 'TCP connect :5432', okLine: 'TCP stream established' }
      }[S.proto];
    }
    function stageInfo() {
      var p = P(), L = labels();
      var routeSub = { http: 'PathPrefix /orders', https: 'PathPrefix /orders', grpc: 'shop.Orders/GetOrder', tls: 'SNI db.example.com', tcp: 'no match rules' }[S.proto];
      return [
        { sub: L.sub },
        { sub: 'edge · class envoy', kind: 'Gateway' },
        { sub: ':' + p.port + ' · ' + p.proto + (S.proto === 'tls' ? ' · Passthrough' : ''), kind: 'listeners[]' },
        { sub: routeSub, kind: p.route },
        { sub: 'Service ' + p.svc + ':' + p.svcPort, kind: 'backendRefs[]' },
        { sub: '×3 ready' }
      ];
    }
    function encState() {
      if (S.proto === 'tls') return [true, true, true, true, true];
      if (S.proto === 'tcp') return [false, false, false, false, false];
      var e = featOn('tls');
      return [e, e, false, false, featOn('btls')];
    }

    /* ------------------------------------------------------------ timeline */
    function currentCause() {
      if (!S.fail) return null;
      var list = C.forStage(S.failStage, S);
      for (var i = 0; i < list.length; i++) if (list[i].id === S.failCause) return list[i];
      return list[0] || null;
    }
    /* What the client sees, adjusted for non-HTTP protocols and gRPC. */
    function clientSees(c) {
      var s = c.sees, L = labels();
      if (S.proto === 'tls' || S.proto === 'tcp') {
        if (s.tls && S.proto === 'tls') return { text: 'TLS handshake failure', short: 'TLS', drop: false, tls: true };
        return { text: 'Connection closed or reset (there is no HTTP response to read)', brief: 'Connection closed or reset', short: 'RST', drop: !!s.drop, tls: false };
      }
      if (S.proto === 'grpc' && s.code) {
        var g = { 404: 'UNIMPLEMENTED', 401: 'UNAUTHENTICATED', 429: 'UNAVAILABLE', 503: 'UNAVAILABLE', 500: 'UNKNOWN' }[s.code];
        return { text: s.text + (g ? ' (gRPC status ' + g + ')' : ''), short: String(s.code), code: s.code };
      }
      if (s.code) return { text: s.text, short: String(s.code), code: s.code };
      return { text: s.text, short: s.tls ? 'TLS' : 'RST', drop: !!s.drop, tls: !!s.tls };
    }

    function buildTimeline() {
      var p = P(), L = labels(), T = [];
      var web = isWeb();
      var cause = currentCause();
      var failStage = cause ? cause.stage : -1;
      var sees = cause ? clientSees(cause) : null;
      var tlsOn = featOn('tls');
      var hopMs = 650, fastMs = 420;

      function hop(a, b, label, tone, text, log, extra) {
        var s = { k: 'hop', a: a, b: b, label: label, tone: tone || (a < b ? 'req' : 'res'), ms: (extra && extra.ms) || (a < b ? hopMs : fastMs), text: text, log: log ? [{ n: a, t: log }] : null };
        if (extra) for (var k in extra) s[k] = extra[k];
        T.push(s); return s;
      }
      function at(n, text, log, o) {
        var s = { k: 'at', n: n, ms: 950, tone: 'info', text: text, log: log ? [{ n: n, t: log }] : null };
        if (o) for (var k in o) s[k] = o[k];
        T.push(s); return s;
      }
      function back(from, label, tone) {
        for (var i = from; i > 0; i--) {
          var txt = null;
          if (i === 2 && tlsOn && S.proto !== 'tls') txt = tone === 'res' ? 'The listener encrypts the response again before it leaves.' : null;
          hop(i, i - 1, label, tone, txt, null);
        }
      }
      /* Fails the request at `n`, with a pop on the node and the way back to the client. */
      function failHere(n, c, text, log, o) {
        var pop = sees.short === 'RST' ? 'reset' : sees.short === 'TLS' ? 'TLS alert' : sees.short;
        at(n, text, log, Object.assign({ tone: 'fail', pop: pop }, o || {}));
        if (n >= 1 && !(sees.drop && n <= 1)) back(n, sees.short, 'fail');
        at(0, 'The client sees: ' + sees.text + '.', '✗ ' + sees.text, { tone: 'fail', pop: sees.short, ms: 1100 });
      }

      /* 1. client -> gateway */
      if (failStage === 1 && cause.sees.drop) {
        hop(0, 1, L.req, 'req', 'The client sends the request to the address of the Gateway.', 'client → gateway  ' + L.reqLine, { drop: true, ms: 900 });
        at(1, cause.id === 'pending' ? 'Nobody answers. No controller has programmed this Gateway, so no proxy listens on its address.' :
          cause.id === 'address-not-assigned' ? 'There is no address to connect to yet: the network has not assigned one to the Gateway.' : 'The listener is not valid, so the proxy does not serve it. The connection fails.',
          '✗ ' + cause.title, { tone: 'fail', pop: '✗', ms: 1000 });
        at(0, 'The client sees: ' + sees.text + '.', '✗ ' + sees.text, { tone: 'fail', pop: 'timeout', ms: 1100 });
        return T;
      }
      hop(0, 1, L.req, 'req', 'The client sends the request to the address of the Gateway.', 'client → gateway  ' + L.reqLine);
      at(1, 'The Gateway is the running proxy (Envoy here). It owns the address and the ports and hands each connection to a listener.', 'connection accepted on :' + p.port);
      /* 2. listener */
      hop(1, 2, L.req, 'req', null, null);
      if (failStage === 2) {
        failHere(2, cause, cause.id === 'no-listener' ? 'No listener uses this port or protocol, so the connection is refused.' : cause.id === 'ref-not-permitted-listener' ? 'The certificate lives in another namespace and no ReferenceGrant allows the Gateway to read it. The TLS handshake cannot complete.' : 'The listener cannot load its certificate: the Secret is missing or invalid. The TLS handshake cannot complete.', '✗ ' + cause.reason + (cause.cond[0] ? ': ' + cause.cond[0].message : ''));
        return T;
      }
      if (S.proto === 'tls') at(2, 'The listener reads only the SNI name in the TLS ClientHello. Nothing is decrypted: the Gateway only chooses a route by name.', 'listener tls:443  Passthrough, SNI db.example.com', { ping: null });
      else if (S.proto === 'tcp') at(2, 'The listener accepts a raw TCP connection on port 5432. There is nothing to read, so the port is the only selector.', 'listener tcp:5432  accepted');
      else if (tlsOn) at(2, 'TLS ends here. The listener answers the handshake with the certificate from certificateRefs and decrypts the request. From now on it is plain ' + (isGrpc() ? 'HTTP/2' : 'HTTP') + ' inside the proxy.', 'listener ' + p.listener + ':' + p.port + '  TLS terminated (cert shop-example-com-tls)', { ping: 'tls', pop: 'TLS' });
      else at(2, 'The listener matches port ' + p.port + ' and protocol HTTP. The request travels in plain text all the way.', 'listener http:80  matched');
      /* 3. route */
      hop(2, 3, L.req, 'req', 'The route is attached to this listener through parentRefs, and the listener\'s allowedRoutes lets it in.', null);
      var matchText = { http: 'The route matches host shop.example.com and path prefix /orders. The most specific matching rule wins.', https: 'The route matches host shop.example.com and path prefix /orders. The most specific matching rule wins.',
        grpc: 'The GRPCRoute matches the host and the method shop.Orders/GetOrder.', tls: 'The TLSRoute matches the SNI name db.example.com.', tcp: 'The TCPRoute has no match rules. Every connection on this listener goes to its backend.' }[S.proto];
      if (failStage === 3 && (cause.id === 'no-matching-listener-hostname' || cause.id === 'not-allowed-by-listeners' || cause.id === 'no-matching-parent' || cause.id === 'no-parent-status' || cause.id === 'stale-status' || cause.id === 'no-route-match' || cause.id === 'unsupported-value')) {
        var why = {
          'no-matching-listener-hostname': 'The route hostnames do not overlap with the listener hostname, so the route was never attached. The proxy has no route for this request.',
          'not-allowed-by-listeners': 'The listener\'s allowedRoutes does not allow routes from this namespace, so the route was never attached.',
          'no-matching-parent': 'The route\'s parentRef names a listener (sectionName or port) that does not exist, so the route was never attached.',
          'no-parent-status': 'No controller owns the Gateway in parentRefs, so the route was never programmed anywhere.',
          'stale-status': 'The controller has not processed the latest edit of the route, so the proxy still runs the previous configuration.',
          'no-route-match': 'The route is attached, but no rule matches this request (path, headers, method or host).',
          'unsupported-value': 'The controller does not support a value in the route, so it rejected the rule.'
        }[cause.id];
        failHere(3, cause, why, '✗ ' + cause.reason + (cause.cond[0] ? ': ' + cause.cond[0].message : ''));
        return T;
      }
      at(3, matchText, p.route + ' matched', {});
      if (web && featOn('auth')) {
        if (failStage === 3 && cause.id === 'unauthorized') { failHere(3, cause, 'The SecurityPolicy needs a valid ' + (S.authKind === 'oidc' ? 'session' : 'JWT') + ' and this request has none. The proxy answers 401 itself.', '✗ SecurityPolicy ' + S.authKind + ': no valid credential', { ping: 'auth' }); return T; }
        at(3, S.authKind === 'oidc' ? 'The SecurityPolicy (OIDC) finds a valid session cookie and lets the request through. Without one it would redirect to the identity provider.' : 'The SecurityPolicy (JWT) validates the token signature and issuer. The token is valid, so the request continues.', 'SecurityPolicy ' + S.authKind + '  ✓', { ping: 'auth' });
      }
      if (web && featOn('ratelimit')) {
        if (failStage === 3 && cause.id === 'rate-limited') { failHere(3, cause, 'The client used up its 100 requests per minute. The proxy answers 429 without calling the backend.', '✗ rate limit 101/100 per minute', { ping: 'ratelimit' }); return T; }
        at(3, 'The BackendTrafficPolicy counts the request: 13 of 100 allowed per minute. It continues.', 'rate limit  13/100 per minute  ✓', { ping: 'ratelimit' });
      }
      if (web && featOn('rewrite')) at(3, 'The ' + (isGrpc() ? 'GRPCRoute' : 'HTTPRoute') + ' filter RequestHeaderModifier sets x-request-source: edge. The ResponseHeaderModifier waits for the response.', 'filter RequestHeaderModifier  set x-request-source: edge', { ping: 'rewrite' });
      if (web && featOn('mirror')) T.push({ k: 'ghost', ms: 950, text: 'RequestMirror sends a copy to ' + p.mirror + '. The Gateway ignores its answer: the client never sees the mirror.', log: [{ n: 3, t: 'filter RequestMirror  copy → ' + p.mirror + ' (response discarded)' }], ping: 'mirror' });
      if (web && featOn('timeout')) at(3, isGrpc() ? 'The BackendTrafficPolicy starts a 5s request timeout.' : 'timeouts.request starts a 5s clock for the whole request, retries included.', 'timeout 5s armed', { ping: 'timeout' });
      /* 4. backend */
      hop(3, 4, L.req, 'req', 'backendRefs names a Service. The Gateway sends the request to one of its ready endpoints.', null);
      if (failStage === 4) {
        var btxt = {
          'backend-not-found': 'The Service named in backendRefs does not exist. The route is accepted, but traffic for this backend gets a 500.',
          'port-not-found': 'The backendRef port is not one of the Service ports. Requests for it get a 500.',
          'ref-not-permitted': 'The Service is in another namespace and no ReferenceGrant allows the route to use it. Requests get a 500.',
          'invalid-kind': 'The backendRef points to a kind that is not a valid backend. Requests get a 500.',
          'endpoints-not-found': 'The Service exists but has no Ready Pods behind it, so the proxy has nowhere to send the request and answers 503.',
          'backend-tls-failed': 'The Gateway cannot verify the Pod certificate with the CA in the BackendTLSPolicy, so it cannot open the connection. It answers 503.'
        }[cause.id];
        if (cause.id === 'backend-tls-failed') at(4, 'BackendTLSPolicy: the Gateway must verify the Pod certificate for orders.shop.svc.cluster.local.', 'BackendTLSPolicy  validating Pod certificate', { ping: 'btls' });
        failHere(4, cause, btxt, '✗ ' + cause.reason + (cause.cond[0] ? ': ' + cause.cond[0].message : ''));
        return T;
      }
      at(4, 'The Service ' + p.svc + ' has 3 ready endpoints. The Gateway picks one Pod (the weight of the backendRef only matters with several backends).', 'service ' + p.svc + ':' + p.svcPort + '  3 ready endpoints');
      if (web && featOn('btls')) at(4, 'BackendTLSPolicy: the Gateway opens a TLS connection to the Pod and checks its certificate against the CA for ' + p.svc + '.shop.svc.cluster.local.', 'BackendTLSPolicy  upstream TLS, cert verified', { ping: 'btls' });
      /* 5. pod */
      var retryOn = web && featOn('retry');
      var timeoutOn = web && featOn('timeout');
      var attemptsText = isGrpc() ? 'up to 3 retries' : 'attempts: 3';
      function toPod(label, text) { hop(4, 5, label, 'req', text, null); }
      function podFail(code, text, log, extra) {
        at(5, text, log, Object.assign({ tone: 'warn', pop: code }, extra || {}));
        hop(5, 4, code, 'fail', null, null);
      }
      if (failStage === 5) {
        toPod(L.req, 'The request reaches the Pod.');
        var isReset = cause.id === 'upstream-reset', isSlow = cause.id === 'upstream-timeout', isApp = cause.id === 'app-error';
        if (isSlow) {
          at(5, 'The Pod works, and works, and does not answer. The 5s timeout runs out.', 'pod  no response after 5s', { tone: 'fail', pop: '504', ms: 1600, meter: { text: '5s of 5s', to: 1, fail: true } });
          hop(5, 4, '504', 'fail', null, null); back(4, '504', 'fail');
          at(0, 'The client sees: ' + sees.text + '.', '✗ ' + sees.text, { tone: 'fail', pop: sees.short, ms: 1100 });
          return T;
        }
        if (isApp) {
          at(5, 'The application fails and returns 500. The Gateway passes it through unchanged. ' + (retryOn ? 'The retry rule lists 502, 503 and 504, so 500 is not retried.' : ''), 'pod  500 (application error)', { tone: 'fail', pop: '500' });
          hop(5, 4, '500', 'fail', null, null); back(4, '500', 'fail');
          at(0, 'The client sees: ' + sees.text + '.', '✗ ' + sees.text, { tone: 'fail', pop: sees.short, ms: 1100 });
          return T;
        }
        if (isReset) {
          at(5, 'The Pod resets the connection before it sends a response. Envoy turns that into a 503.', 'pod  connection reset', { tone: 'warn', pop: '503' });
          if (retryOn) {
            hop(5, 4, '503', 'fail', null, null, { ms: fastMs });
            hop(4, 3, '503', 'warn', null, null, { ms: fastMs });
            at(3, 'The retry rule matches: ' + attemptsText + ' on 502, 503, 504 and connection errors. Attempt 2 starts.', 'retry  attempt 2 of 4', { ping: 'retry', ms: 800 });
            hop(3, 4, L.req, 'req', null, null, { ms: fastMs }); hop(4, 5, L.req, 'req', null, null, { ms: fastMs });
            at(5, 'The Pod resets again.', 'pod  connection reset', { tone: 'warn', pop: '503', ms: 700 });
            hop(5, 4, '503', 'fail', null, null, { ms: fastMs }); hop(4, 3, '503', 'warn', null, null, { ms: fastMs });
            at(3, 'Attempts 3 and 4 fail the same way. The retries are used up, so the last error goes back to the client.', 'retry  attempts 3, 4: reset  ✗ giving up', { tone: 'fail', ping: 'retry', ms: 1000 });
            hop(3, 2, '503', 'fail', null, null); hop(2, 1, '503', 'fail', null, null); hop(1, 0, '503', 'fail', null, null);
          } else {
            hop(5, 4, '503', 'fail', null, null); back(4, '503', 'fail');
          }
          at(0, 'The client sees: ' + sees.text + '.', '✗ ' + sees.text, { tone: 'fail', pop: sees.short, ms: 1100 });
          return T;
        }
      }
      toPod(L.req, 'The Gateway forwards the request to the Pod' + (featOn('btls') ? ' over TLS.' : '.'));
      if (retryOn) {
        podFail('503', 'Pod 1 is restarting and resets the connection. Envoy would answer 503. The retry rule steps in.', 'pod-1  connection reset (503)', {});
        hop(4, 3, '503', 'warn', null, null, { ms: fastMs });
        at(3, 'The rule retries on 502, 503, 504 and connection errors, ' + attemptsText + '. Attempt 2 goes to another endpoint. The client does not notice the first failure.', 'retry  attempt 2 of 4 → pod-2', { ping: 'retry', ms: 1000 });
        hop(3, 4, L.req, 'req', null, null, { ms: fastMs });
        hop(4, 5, L.req, 'req', null, null, { ms: fastMs });
      }
      var podMeter = timeoutOn ? { text: '0.2s of 5s', to: 0.05 } : null;
      at(5, 'The Pod answers ' + (isGrpc() ? 'with grpc-status 0 (OK).' : '200.') + (timeoutOn ? ' It is well inside the 5s timeout.' : ''), 'pod' + (retryOn ? '-2' : '-1') + '  ' + L.okLine, { tone: 'ok', pop: L.ok, meter: podMeter, ping: timeoutOn ? 'timeout' : null });
      /* response path */
      hop(5, 4, L.ok, 'res', 'The response travels back along the same path.', null);
      hop(4, 3, L.ok, 'res', null, null);
      if (web && featOn('rewrite')) at(3, 'ResponseHeaderModifier adds x-served-by: edge to the response.', 'filter ResponseHeaderModifier  add x-served-by: edge', { ping: 'rewrite', ms: 800 });
      hop(3, 2, L.ok, 'res', null, null);
      hop(2, 1, L.ok, 'res', tlsOn ? 'The listener encrypts the response again before it leaves.' : null, tlsOn ? 'listener  response encrypted' : null);
      hop(1, 0, L.ok, 'res', null, null);
      at(0, 'The client receives ' + L.okLine + '.', '✓ ' + L.okLine, { tone: 'ok', pop: L.ok, ms: 1100 });
      return T;
    }

    /* ------------------------------------------------------------ UI: controls */
    var ui = h('div', { class: 'lg-flow-ui' });
    root.appendChild(ui);

    var CH = null;            // the last change: what was added, removed or switched, until the next one
    var TL = [];              // the current timeline
    var lastManual = false, restartTimer = null;

    var protoSeg = A.segmented(PROTOS, S.proto, function (id) { setProto(id); }, 'Protocol');
    var toggleBtns = {};
    var togglesWrap = h('div', { class: 'lg-toggles', role: 'group', 'aria-label': 'Features to turn on' });
    FEATURES.forEach(function (f) {
      var tag = h('span', { class: 'lg-toggle-tag' });
      var b = h('button', { type: 'button', class: 'lg-toggle', 'aria-pressed': 'false', dataset: { f: f.id } }, icon(f.icon), h('span', { class: 'lg-toggle-l', text: f.label }), tag);
      b._tag = tag;
      b.addEventListener('click', function () { toggle(f.id); });
      toggleBtns[f.id] = b; togglesWrap.appendChild(b);
    });
    var authSeg = A.segmented([{ id: 'jwt', label: 'JWT' }, { id: 'oidc', label: 'OIDC' }], S.authKind, function (id) { setAuthKind(id); }, 'Authentication method');
    authSeg.classList.add('small');
    var authRow = h('div', { class: 'lg-sub-row', hidden: true }, h('span', { class: 'lg-sub-l', text: 'Method' }), authSeg);
    var hint = h('p', { class: 'lg-hint' });

    /* On narrow screens the pipeline is far below the toggles, so the change is also said here, with a way to go and look. */
    var miniChange = h('div', { class: 'lg-change-mini', hidden: true });
    var controls = h('section', { class: 'lg-card lg-controls', 'aria-label': 'Scenario' },
      h('div', { class: 'lg-ctl-row' }, h('div', { class: 'lg-ctl-l' }, h('span', { class: 'lg-lbl', text: 'Traffic' }), h('span', { class: 'lg-sub', text: 'What the client speaks' })), protoSeg),
      h('div', { class: 'lg-ctl-row' }, h('div', { class: 'lg-ctl-l' }, h('span', { class: 'lg-lbl', text: 'Turn on' }), h('span', { class: 'lg-sub', text: 'Each one attaches to an object and shows its YAML' })), h('div', { class: 'lg-ctl-r' }, togglesWrap, authRow, hint)), miniChange);
    ui.appendChild(controls);

    /* ---------- stage card ---------- */
    var PAUSED_TXT = 'Paused. Press Play to run the request, or Step to go one step at a time.';
    var caption = h('p', { class: 'lg-caption' }, 'Press Play to follow a request.');
    var capStep = h('span', { class: 'lg-capstep mono', text: '' });
    var capNew = h('span', { class: 'lg-new', hidden: true });
    var btnPlay = h('button', { type: 'button', class: 'lg-btn icon-only primary', 'aria-label': 'Play' }, icon('play'));
    var btnStep = h('button', { type: 'button', class: 'lg-btn icon-only', 'aria-label': 'Step forward', title: 'Step forward' }, icon('skip-forward'));
    var btnBack = h('button', { type: 'button', class: 'lg-btn icon-only', 'aria-label': 'Step back', title: 'Step back' }, icon('skip-back'));
    var btnReplay = h('button', { type: 'button', class: 'lg-btn icon-only', 'aria-label': 'Replay from the start', title: 'Replay' }, icon('rotate-ccw'));
    var speedSeg = A.segmented([{ id: '0.5', label: '0.5×' }, { id: '1', label: '1×' }, { id: '2', label: '2×' }], String(speed), function (id) { speed = parseFloat(id); pipe.setSpeed(speed); writeStore(); }, 'Speed');
    speedSeg.classList.add('small');
    var transport = h('div', { class: 'lg-transport', role: 'group', 'aria-label': 'Playback' }, btnReplay, btnBack, btnPlay, btnStep, speedSeg);

    var failSwitch = h('button', { type: 'button', class: 'lg-switch', role: 'switch', 'aria-checked': 'false' }, h('span', { class: 'lg-switch-knob' }), h('span', { class: 'lg-switch-l', text: 'Make it fail' }));
    var stageCard = h('section', { class: 'lg-card lg-stage', 'aria-label': 'Request pipeline' });
    var top = h('div', { class: 'lg-stage-top' }, h('div', { class: 'lg-cap-wrap' }, h('div', { class: 'lg-caprow' }, capStep, capNew), caption), h('div', { class: 'lg-stage-ctl' }, failSwitch, transport));
    stageCard.appendChild(top);
    var changeBox = h('div', { class: 'lg-change', role: 'group', 'aria-label': 'Last change' });
    var onNow = h('div', { class: 'lg-onnow', role: 'group', 'aria-label': 'Settings that are on' });
    stageCard.appendChild(changeBox);
    stageCard.appendChild(onNow);
    var pipeHost = h('div', { class: 'lg-pipe-host' });
    stageCard.appendChild(pipeHost);
    var legend = h('p', { class: 'lg-legend' }, h('span', { class: 'lg-legend-i' }, icon('lock'), ' encrypted on this leg'), h('span', { class: 'lg-legend-i' }, h('i', { class: 'lg-chip-sample' }), ' setting attached to this object'),
      h('span', { class: 'lg-legend-i' }, h('i', { class: 'lg-chip-sample impl' }), ' implementation-specific'), h('span', { class: 'lg-legend-i' }, h('i', { class: 'lg-chip-sample just' }), ' just changed'));
    stageCard.appendChild(legend);
    ui.appendChild(stageCard);

    /* ---------- failure picker ---------- */
    var failCard = h('section', { class: 'lg-card lg-failpick', hidden: true, 'aria-label': 'Where should it break?' });
    var failStages = h('div', { class: 'lg-ctl-r' });
    var failCauses = h('div', { class: 'lg-causes', role: 'group', 'aria-label': 'Cause' });
    failCard.appendChild(h('div', { class: 'lg-ctl-row' }, h('div', { class: 'lg-ctl-l' }, h('span', { class: 'lg-lbl', text: 'Where does it break?' }), h('span', { class: 'lg-sub', text: 'Pick a hop and a cause' })), failStages));
    failCard.appendChild(failCauses);
    ui.appendChild(failCard);

    /* ---------- trace + result ---------- */
    var logBody = h('div', { class: 'lg-log-body', tabindex: '0', role: 'log', 'aria-label': 'Trace of the request', 'aria-live': 'off' });
    var logPanel = h('section', { class: 'lg-log' }, h('div', { class: 'lg-log-head mono', text: 'Trace' }), logBody);
    var resultBody = h('div', { class: 'lg-result-body' });
    var resultPanel = h('section', { class: 'lg-card lg-result', 'aria-label': 'Result' }, resultBody);
    ui.appendChild(h('div', { class: 'lg-two' }, logPanel, resultPanel));

    /* ---------- features + YAML ---------- */
    var featHost = h('section', { class: 'lg-feats', 'aria-labelledby': 'lg-feats-h' });
    ui.appendChild(featHost);
    var yamlHost = h('section', { class: 'lg-yamls', 'aria-labelledby': 'lg-yamls-h' });
    ui.appendChild(yamlHost);

    /* ------------------------------------------------------------ pipeline */
    function newLabel(s) {
      if (!CH || !CH.feature || s.ping !== CH.feature || !FEAT[CH.feature]) return '';
      return (CH.kind === 'feature' && CH.on && CH.verb !== 'Showing' ? 'New: ' : '') + FEAT[CH.feature].label + ' acts here';
    }
    var pipe = GL.Pipeline.create(pipeHost, {
      A: A, label: 'Request pipeline: client, gateway, listener, route, backend, pod',
      onStep: function (s, i, n, info) {
        var inst = info && info.instant;
        if (s.text) caption.textContent = s.text;
        capStep.textContent = 'Step ' + (i + 1) + ' / ' + n;
        if (s.log) s.log.forEach(function (l) { addLog(l.n, l.t, s.tone); });
        var nl = newLabel(s); capNew.hidden = !nl; capNew.textContent = nl;
        if (!inst && lastManual && s.text) A.announce(s.text);
      },
      onEnd: function (info) { showResult(true); if (!(info && info.instant)) A.announce(resultSummary()); },
      onState: function (st) {
        var on = st.playing;
        btnPlay.replaceChildren(icon(on ? 'pause' : (st.finished ? 'rotate-ccw' : 'play')));
        btnPlay.setAttribute('aria-label', on ? 'Pause' : (st.finished ? 'Play again' : 'Play'));
        btnPlay.title = on ? 'Pause' : (st.finished ? 'Play again' : 'Play');
        btnBack.disabled = st.idx < 0;
      }
    });
    pipe.setSpeed(speed);

    function addLog(n, t, tone) {
      if (logBody._empty) { A.clear(logBody); logBody._empty = false; }
      var row = h('div', { class: 'lg-log-row' + (tone === 'fail' ? ' fail' : tone === 'ok' ? ' ok' : '') },
        h('span', { class: 'lg-log-n mono', text: STAGE[n] }), h('span', { class: 'lg-log-t', text: t }));
      logBody.appendChild(row);
      logBody.scrollTop = logBody.scrollHeight;
    }
    function clearLog() { A.clear(logBody); logBody.appendChild(h('div', { class: 'lg-log-empty', text: 'The trace appears here as the request moves.' })); logBody._empty = true; }

    /* ------------------------------------------------------------ result card */
    function resultSummary() {
      var c = currentCause();
      if (!c) return 'The request succeeded. The client sees ' + labels().okLine + '.';
      return 'The request failed at the ' + STAGE_NAME[c.stage].toLowerCase() + '. The client sees: ' + clientSees(c).text + '.';
    }
    function condTable(c) {
      if (!c.cond.length) return h('p', { class: 'lg-muted', text: 'No status condition reports this. Everything the Gateway API tracks is healthy: the cause is outside the API objects.' });
      var rows = c.cond.map(function (k) {
        return h('div', { class: 'lg-cond' },
          h('div', { class: 'lg-cond-obj mono', text: k.obj }),
          h('div', { class: 'lg-cond-main' }, h('span', { class: 'lg-cond-type mono', text: k.type }), h('span', { class: 'lg-badge ' + (k.status === 'True' ? 'ok' : k.status === 'False' ? 'bad' : 'warn'), text: k.status }), h('b', { class: 'mono', text: k.reason })),
          h('div', { class: 'lg-cond-msg mono', text: k.message }));
      });
      return h('div', { class: 'lg-conds' }, rows);
    }
    function showResult(done) {
      A.clear(resultBody);
      var c = currentCause();
      var L = labels();
      if (!done) {
        resultBody.appendChild(h('div', { class: 'lg-res-wait' }, h('span', { class: 'lg-lbl', text: 'The client sees' }), h('p', { class: 'lg-muted', text: S.fail ? 'Play the request to see where it stops.' : 'Play the request to see the response.' })));
        return;
      }
      if (!c) {
        resultBody.appendChild(h('div', { class: 'lg-res-head ok' }, icon('check'), h('div', null, h('span', { class: 'lg-lbl', text: 'The client sees' }), h('b', { text: L.okLine }))));
        resultBody.appendChild(h('p', { class: 'lg-muted', text: 'Every object on the path is healthy. Gateway status shows Accepted=True and Programmed=True, and the route shows Accepted=True and ResolvedRefs=True.' }));
        resultBody.appendChild(h('p', { class: 'lg-muted' }, 'Switch on ', h('b', { text: 'Make it fail' }), ' to break a hop and see what the client and the status conditions show.'));
        return;
      }
      var sees = clientSees(c);
      resultBody.appendChild(h('div', { class: 'lg-res-head bad' }, icon('circle-alert'), h('div', null, h('span', { class: 'lg-lbl', text: 'The client sees' }), h('b', { text: sees.text }))));
      resultBody.appendChild(h('div', { class: 'lg-res-sec' }, h('span', { class: 'lg-lbl', text: 'Stops at' }), h('p', null, h('b', { text: STAGE_NAME[c.stage] }), ' · ', c.title, ' ', c.kind === 'impl' ? A.badge('impl', 'Envoy Gateway') : A.badge('std', 'Gateway API'))));
      resultBody.appendChild(h('div', { class: 'lg-res-sec' }, h('span', { class: 'lg-lbl', text: 'What status says' }), condTable(c)));
      resultBody.appendChild(h('div', { class: 'lg-res-sec' }, h('span', { class: 'lg-lbl', text: 'Usual cause' }), h('p', { text: c.why })));
      resultBody.appendChild(h('a', { class: 'lg-link-btn', href: '#/learn/troubleshooting/' + c.id.replace('-listener', '') }, 'Cause, fix and kubectl commands', icon('arrow-right')));
    }

    /* ------------------------------------------------------------ rendering state */
    function renderToggles() {
      FEATURES.forEach(function (f) {
        var b = toggleBtns[f.id], ok = f.avail(), on = featOn(f.id);
        b.disabled = !ok;
        b.setAttribute('aria-pressed', String(on));
        b.title = ok ? '' : val(f.why);
        var api = f.api();
        b._tag.textContent = api.impl ? 'Envoy GW' : api.level === 'Core' ? 'Core' : 'Extended';
        b._tag.className = 'lg-toggle-tag ' + (api.impl ? 'impl' : api.level === 'Core' ? 'core' : 'ext');
      });
      authRow.hidden = !featOn('auth');
      authSeg.set(S.authKind);
      if (S.proto === 'tls') hint.textContent = 'TLS passthrough: the Gateway cannot read the encrypted stream, so HTTP features are off. Only the SNI name routes it (TLSRoute).';
      else if (S.proto === 'tcp') hint.textContent = 'TCP: the Gateway forwards bytes. There is no host, path or header to work with, so HTTP features are off (TCPRoute).';
      else if (S.proto === 'grpc') hint.textContent = 'gRPC: routes match on service and method (GRPCRoute). Timeout and retry have no GRPCRoute field, so they use an Envoy Gateway policy.';
      else hint.textContent = '';
      hint.hidden = !hint.textContent;
      protoSeg.set(S.proto);
      failSwitch.setAttribute('aria-checked', String(S.fail)); failSwitch.classList.toggle('on', S.fail);
    }

    function renderFailPicker() {
      failCard.hidden = !S.fail;
      if (!S.fail) return;
      A.clear(failStages);
      var items = [];
      for (var st = 1; st <= 5; st++) {
        if (!C.forStage(st, S).length) continue;
        items.push({ id: String(st), label: STAGE_NAME[st] });
      }
      if (!items.some(function (i) { return i.id === String(S.failStage); })) S.failStage = parseInt(items[0].id, 10);
      var seg = A.segmented(items, String(S.failStage), function (id) { S.failStage = parseInt(id, 10); S.failCause = null; failChanged(); }, 'Hop that fails');
      failStages.appendChild(seg);
      A.clear(failCauses);
      var list = C.forStage(S.failStage, S);
      if (!list.some(function (c) { return c.id === S.failCause; })) S.failCause = list[0] && list[0].id;
      list.forEach(function (c) {
        var b = h('button', { type: 'button', class: 'lg-cause', 'aria-pressed': String(c.id === S.failCause), dataset: { id: c.id } },
          h('span', { class: 'lg-cause-t', text: c.title }), h('span', { class: 'lg-cause-s mono', text: clientSees(c).brief || clientSees(c).text }));
        b.addEventListener('click', function () { S.failCause = c.id; failChanged(); });
        failCauses.appendChild(b);
      });
    }

    function renderStage() {
      var info = stageInfo();
      pipe.setNodes(STAGE.map(function (s, i) { return Object.assign({ title: STAGE_NAME[i] }, info[i]); }));
      pipe.setEnc(encState());
      pipe.clearAttachments();
      var p = P();
      function att(id, n, o) { o.quiet = !(CH && CH.feature === id && CH.on && CH.kind === 'feature'); pipe.attach(n, id, o); }
      if (featOn('tls')) att('tls', 2, { text: 'TLS terminate', sub: 'cert from Secret', icon: 'lock', tone: 'std' });
      if (S.proto === 'tls') att('tls', 2, { text: 'TLS passthrough', sub: 'SNI only', icon: 'lock', tone: 'std' });
      if (featOn('auth')) att('auth', 3, { text: 'SecurityPolicy', sub: S.authKind, icon: 'key-round', impl: true });
      if (featOn('ratelimit')) att('ratelimit', 3, { text: 'BackendTrafficPolicy', sub: 'rateLimit 100/min', icon: 'gauge', impl: true });
      if (featOn('rewrite')) att('rewrite', 3, { text: 'Header filters', sub: 'request + response', icon: 'shuffle', tone: 'std' });
      if (featOn('mirror')) att('mirror', 3, { text: 'RequestMirror', sub: '→ ' + p.mirror, icon: 'copy-plus', tone: 'std' });
      if (featOn('timeout')) att('timeout', 3, { text: isGrpc() ? 'BackendTrafficPolicy' : 'timeouts.request', sub: '5s', icon: 'timer', tone: isGrpc() ? 'plain' : 'std', impl: isGrpc() });
      if (featOn('retry')) att('retry', 3, { text: isGrpc() ? 'BackendTrafficPolicy' : 'retry', sub: isGrpc() ? 'numRetries 3' : '3 attempts', icon: 'rotate-cw', tone: isGrpc() ? 'plain' : 'std', impl: isGrpc() });
      if (featOn('btls')) att('btls', 4, { text: 'BackendTLSPolicy', sub: 'CA + hostname', icon: 'shield-check', tone: 'std' });
      pipe.setMirror(featOn('mirror'), p.mirror + ':' + p.svcPort);
    }

    /* Feature rows: which API each capability is and where it is configured. */
    function renderFeats() {
      A.clear(featHost);
      featHost.appendChild(h('h3', { id: 'lg-feats-h', text: 'What each setting is' }));
      featHost.appendChild(h('p', { class: 'lg-muted', text: 'Settings you turned on are highlighted. Each says which API defines it, so you know what is portable between controllers and what is not.' }));
      var list = h('div', { class: 'lg-feat-list' });
      FEATURES.forEach(function (f) {
        var ok = f.avail(), on = featOn(f.id), api = f.api();
        var justNow = CH && CH.kind === 'feature' && CH.feature === f.id;
        var row = h('article', { class: 'lg-feat' + (on ? ' on' : '') + (ok ? '' : ' na') + (justNow ? ' just' : ''), dataset: { f: f.id } },
          h('div', { class: 'lg-feat-h' }, h('span', { class: 'lg-feat-ico' }, icon(f.icon)), h('b', { text: f.label }), h('span', { class: 'lg-feat-badges' }, ok ? A.apiBadges(api) : A.badge('plain', 'not available here')),
            justNow ? h('span', { class: 'lg-feat-just', text: CH.on ? 'just added' : 'just removed' }) : (on ? h('span', { class: 'lg-feat-on', text: 'on' }) : null)),
          h('p', { class: 'lg-feat-t', text: ok ? val(f.text) : val(f.why) }),
          ok ? h('p', { class: 'lg-feat-w mono' }, h('span', { text: 'Configured on ' }), h('b', { text: val(f.where_) || ('the ' + STAGE_NAME[f.where].toLowerCase()) }), h('span', { text: '  ·  ' + val(f.field) })) : null,
          ok && api.note ? h('p', { class: 'lg-feat-n', text: api.note }) : null);
        list.appendChild(row);
      });
      featHost.appendChild(list);
      featHost.appendChild(h('p', { class: 'lg-muted small', text: 'The order of the steps in the animation is for teaching. A proxy applies its filters and policies in its own fixed order. Support levels: Core is required of every implementation, Extended is portable but optional (check status.supportedFeatures on the GatewayClass), implementation-specific means only that controller defines it.' }));
    }

    var cards = {};
    function renderYaml() {
      A.clear(yamlHost); cards = {};
      var p = P();
      yamlHost.appendChild(h('h3', { id: 'lg-yamls-h', text: 'The YAML behind this' }));
      yamlHost.appendChild(h('p', { class: 'lg-muted', text: 'Lines added by the last setting you changed stay marked until the next change. Names match a dev setup: Gateway edge in gateway-system, routes in shop.' }));
      var grid = h('div', { class: 'lg-yaml-grid' });
      var gw = Y.gateway(S), rt = Y.route(S);
      var blocks = [];
      blocks.push({ k: 'gateway', t: 'Gateway', lines: gw, b: A.badge('std', 'Gateway API · Core') });
      blocks.push({ k: 'route', t: p.route, lines: rt, b: A.badge('std', 'Gateway API · ' + (S.proto === 'tls' || S.proto === 'tcp' ? 'Standard since v1.' + (S.proto === 'tls' ? '5' : '6') : 'Core')) });
      if (featOn('btls')) blocks.push({ k: 'btls', t: 'BackendTLSPolicy', lines: Y.backendTLS(S), b: A.badge('std', 'Gateway API · Extended') });
      if (featOn('auth')) blocks.push({ k: 'auth', t: 'SecurityPolicy', lines: Y.authPolicy(S), b: A.badge('impl', 'Envoy Gateway') });
      if (featOn('ratelimit')) blocks.push({ k: 'ratelimit', t: 'BackendTrafficPolicy · rate limit', lines: Y.rateLimitPolicy(S), b: A.badge('impl', 'Envoy Gateway') });
      if (isGrpc() && (featOn('timeout') || featOn('retry'))) blocks.push({ k: 'grpcpolicy', t: 'BackendTrafficPolicy · ' + [featOn('timeout') ? 'timeout' : null, featOn('retry') ? 'retry' : null].filter(Boolean).join(' + '), lines: Y.grpcTrafficPolicy(S), b: A.badge('impl', 'Envoy Gateway') });
      if (featOn('tls')) blocks.push({ k: 'ctp', t: 'ClientTrafficPolicy · optional', lines: Y.clientTrafficPolicy(), b: A.badge('impl', 'Envoy Gateway') });
      blocks.forEach(function (b) {
        var acts = null, plain = b.lines.map(function (l) { return l.t; }).join('\n');
        if (A.ctx && A.ctx.canWrite && A.ctx.openEditor) acts = h('button', { class: 'lg-copy', type: 'button', onclick: function () { A.ctx.openEditor(plain); } }, icon('file-code'), h('span', { text: 'Open in editor' }));
        var node = A.code(b.lines, { title: b.t, badge: b.b, actions: acts });
        node.dataset.card = b.k;
        grid.appendChild(node); cards[b.k] = node;
      });
      yamlHost.appendChild(grid);
      /* lines added by the last change stay marked, not only flash */
      if (CH && CH.feature && CH.on) Object.keys(cards).forEach(function (k) { cards[k].hot(CH.feature, true); });
    }
    function yamlCardFor(id) {
      var key = META[id] ? META[id].card() : 'route';
      if (id === 'tls' && !(CH && CH.on) ) key = 'gateway';
      return cards[key] || cards.route;
    }
    function yamlInView() { var r = yamlHost.getBoundingClientRect(); return r.bottom > window.innerHeight * 0.1 && r.top < window.innerHeight * 0.9; }

    /* ------------------------------------------------------------ change summary + what is on */
    function describe(id, verb, on) {
      var f = FEAT[id], m = META[id], res = typeof m.res === 'function' ? m.res() : m.res;
      return {
        head: verb + ' ' + f.label,
        tail: (on ? '→ on ' : '→ from ') + m.obj() + ' (' + res + ' · ' + val(f.field) + ')',
        api: f.api()
      };
    }
    function changeText() {
      if (!CH) return '';
      if (!CH.feature) return CH.text;
      var d = describe(CH.feature, CH.verb || (CH.on ? 'Added' : 'Removed'), CH.on);
      return d.head + ' ' + d.tail + ' · ' + apiText(d.api);
    }
    function renderMini() {
      A.clear(miniChange);
      miniChange.hidden = !CH;
      if (!CH) return;
      var go = h('button', { type: 'button', class: 'lg-btn small' }, icon('arrow-right'), h('span', { text: 'Show in the pipeline' }));
      go.addEventListener('click', function () { stageCard.scrollIntoView({ block: 'start', behavior: A.reduced() ? 'auto' : 'smooth' }); });
      miniChange.appendChild(h('span', { class: 'lg-change-mini-t', text: changeText() }));
      miniChange.appendChild(go);
    }
    function renderChange() {
      renderMini();
      A.clear(changeBox);
      var f = CH && CH.feature ? FEAT[CH.feature] : null;
      var removed = CH && CH.kind === 'feature' && !CH.on;
      changeBox.className = 'lg-change' + (!CH ? ' empty' : removed ? ' removed' : CH.feature ? ' added' : ' other');
      var ico = !CH ? 'info' : removed ? 'minus' : CH.feature ? (CH.verb === 'Showing' ? 'crosshair' : 'plus') : 'info';
      if (ico === 'crosshair') ico = 'arrow-right';
      changeBox.appendChild(h('span', { class: 'lg-change-ico' }, icon(ico)));
      var body = h('div', { class: 'lg-change-body' });
      if (!CH) {
        body.appendChild(h('span', { class: 'lg-change-t', text: 'Nothing changed yet. Turn a setting on and this line says what was added, on which object, and which API it is.' }));
      } else if (!f) {
        body.appendChild(h('span', { class: 'lg-change-t', text: CH.text }));
      } else {
        var d = describe(CH.feature, CH.verb || (CH.on ? 'Added' : 'Removed'), CH.on);
        body.appendChild(h('b', { class: 'lg-change-h', text: d.head }));
        body.appendChild(h('span', { class: 'lg-change-t', text: ' ' + d.tail }));
        body.appendChild(h('span', { class: 'lg-change-api' }, A.apiBadges(d.api)));
      }
      changeBox.appendChild(body);
      if (f) {
        var acts = h('div', { class: 'lg-change-acts' });
        var bStep = h('button', { type: 'button', class: 'lg-btn small text', dataset: { fk: 'chg-step' } }, icon('arrow-right'), h('span', { text: 'Show the step' }));
        bStep.addEventListener('click', function () { gotoFeature(CH.feature, false); });
        var bYaml = h('button', { type: 'button', class: 'lg-btn small text', dataset: { fk: 'chg-yaml' } }, icon('file-code'), h('span', { text: 'Show YAML' }));
        bYaml.addEventListener('click', function () {
          var c = yamlCardFor(CH.feature); if (!c) return;
          c.scrollIntoView({ block: 'center', behavior: A.reduced() ? 'auto' : 'smooth' });
          var pre = c.querySelector('.lg-code-pre'); if (pre) pre.focus({ preventScroll: true });
        });
        acts.appendChild(bStep); acts.appendChild(bYaml);
        changeBox.appendChild(acts);
      }
    }
    function activeList() {
      var list = ACT_ORDER.filter(function (id) { return featOn(id); });
      if (S.proto === 'tls') list.unshift('tls');
      return list;
    }
    function renderOnNow() {
      A.clear(onNow);
      onNow.appendChild(h('span', { class: 'lg-lbl lg-onnow-l', text: 'On now' }));
      var ul = h('ul', { class: 'lg-onnow-list' });
      var list = activeList();
      if (!list.length) ul.appendChild(h('li', { class: 'lg-onnow-none', text: isWeb() ? 'Nothing yet. The request runs through plain routing.' : 'None: this traffic has no HTTP-level settings.' }));
      list.forEach(function (id) {
        var f = FEAT[id], m = META[id];
        var label = id === 'tls' && S.proto === 'tls' ? 'TLS passthrough' : f.label;
        var b = h('button', { type: 'button', class: 'lg-onchip' + (CH && CH.feature === id && CH.on ? ' just' : ''), dataset: { f: id, fk: 'chip:' + id }, title: 'Go to the step where this acts' },
          icon(f.icon), h('b', { text: label }), h('small', { class: 'mono', text: 'on ' + m.obj() }));
        b.addEventListener('click', function () { gotoFeature(id, true); });
        ul.appendChild(h('li', null, b));
      });
      onNow.appendChild(ul);
      var rs = h('button', { type: 'button', class: 'lg-btn small text lg-reset', dataset: { fk: 'reset' } }, icon('rotate-ccw'), h('span', { text: 'Reset' }));
      rs.title = 'Back to HTTPS, nothing turned on, playing at 1×';
      rs.addEventListener('click', doReset);
      onNow.appendChild(rs);
    }

    /* ------------------------------------------------------------ steps and emphasis */
    function stepFor(id) {
      for (var i = 0; i < TL.length; i++) if (TL[i].ping === id) return i;
      var st = FEAT[id].where;
      for (var j = 0; j < TL.length; j++) if (TL[j].k === 'at' && TL[j].n === st) return j;
      return Math.max(0, TL.length - 1);
    }
    function failStep() {
      for (var i = 0; i < TL.length; i++) if (TL[i].tone === 'fail' && TL[i].k === 'at') return i;
      return -1;
    }
    function applyEmphasis(pulse) {
      if (!CH || !CH.feature) { pipe.clearEmphasis(); return; }
      var id = CH.feature, f = FEAT[id], rem = CH.kind === 'feature' && !CH.on;
      pipe.emphasize({ n: f.where, att: rem ? null : id, removed: rem, pulse: !!pulse, mirror: id === 'mirror' && !rem });
    }
    function seekTo(i) { clearLog(); showResult(false); pipe.seek(i); }

    /* Parts of the page are rebuilt on every change; keep keyboard focus on the same control. */
    function keepFocus(fn) {
      var a = document.activeElement, key = a && a.dataset && a.dataset.fk;
      fn();
      if (key) { var el = root.querySelector('[data-fk="' + key + '"]'); if (el && el !== document.activeElement) el.focus({ preventScroll: true }); }
    }

    /* One place applies every change: it rebuilds the views, keeps the person's play or pause choice, and either
       replays (playing) or moves to the relevant step and stays there (paused or reduced motion). */
    function refresh(ch, opt) { keepFocus(function () { refreshNow(ch, opt); }); }
    function refreshNow(ch, opt) {
      opt = opt || {};
      var keepIdx = pipe.index;
      clearTimeout(restartTimer);
      if (ch !== undefined) CH = ch;
      renderToggles(); renderFailPicker(); renderStage(); renderFeats(); renderYaml(); renderOnNow(); renderChange();
      TL = buildTimeline();
      pipe.load(TL); clearLog(); showResult(false);
      capNew.hidden = true; capStep.textContent = '';
      applyEmphasis(!!opt.pulse);
      writeStore();
      if (opt.initial) { caption.textContent = A.reduced() ? 'Reduced motion is on. Press Play or Step to go through the request one step at a time.' : (U.paused ? PAUSED_TXT : 'Press Play to follow a request.'); return; }
      if (ch !== undefined && CH) A.announce(changeText());
      if (!U.paused && !A.reduced() && !opt.stay) {
        caption.textContent = S.fail ? 'The request will stop at a hop you chose.' : 'Restarting with your change.';
        restartTimer = setTimeout(function () { lastManual = false; pipe.replay(); }, 260);
        return;
      }
      /* paused: show the step where the change acts and stay there */
      var t = -1;
      if (CH && CH.feature && ch !== undefined) t = stepFor(CH.feature);
      else if (CH && CH.seekFail && S.fail) t = failStep();
      else if (keepIdx >= 0) t = Math.min(keepIdx, TL.length - 1);
      if (t >= 0) seekTo(t);
      else caption.textContent = A.reduced() ? 'Reduced motion is on. Press Play or Step to go through the request one step at a time.' : PAUSED_TXT;
      /* never move the page: only bring the YAML block into view if the person is already looking at the YAML */
      if (CH && CH.feature && ch !== undefined && yamlInView()) { var c = yamlCardFor(CH.feature); if (c) c.scrollIntoView({ block: 'nearest', behavior: A.reduced() ? 'auto' : 'smooth' }); }
    }

    function setProto(id) {
      var before = S.proto, wasOn = FEATURES.filter(function (f) { return featOn(f.id); }).map(function (f) { return f.label; });
      var routeBefore = P().route;
      S.proto = id;
      if (id === 'http') S.tls = false; else if (id === 'https') S.tls = true; else if (id === 'grpc') S.tls = true;
      if (!isWeb()) Object.keys(S.features).forEach(function (k) { S.features[k] = false; });
      var off = FEATURES.filter(function (f) { return wasOn.indexOf(f.label) >= 0 && !featOn(f.id); }).map(function (f) { return f.label; });
      var names = { http: 'HTTP', https: 'HTTPS', grpc: 'gRPC', tls: 'TLS passthrough', tcp: 'TCP' };
      var text = 'Traffic: ' + names[before] + ' → ' + names[id] + '. Route kind ' + routeBefore + ' → ' + P().route + '.' + (off.length ? ' Turned off, not available here: ' + off.join(', ') + '.' : '');
      refresh({ kind: 'other', text: text });
    }
    function setAuthKind(id) {
      S.authKind = id;
      refresh({ kind: 'feature', feature: 'auth', on: true, verb: 'Changed method to ' + (id === 'oidc' ? 'OIDC' : 'JWT') + ' for' }, { pulse: true });
    }
    function toggle(id) {
      var f = FEAT[id]; if (!f.avail()) return;
      if (id === 'tls') {
        S.tls = !S.tls;
        if (S.proto === 'http' && S.tls) S.proto = 'https'; else if (S.proto === 'https' && !S.tls) S.proto = 'http';
      } else S.features[id] = !S.features[id];
      refresh({ kind: 'feature', feature: id, on: featOn(id) }, { pulse: true });
    }
    function failChanged() {
      var c = currentCause();
      refresh({ kind: 'other', seekFail: true, text: c ? 'Make it fail: the request stops at the ' + STAGE_NAME[c.stage].toLowerCase() + ' (' + c.title + ').' : 'Make it fail is on.' });
    }
    /* Clicking an entry in "On now" (or "Show the step") moves to the step where a setting acts. It pauses, because
       a run would move on at once and the person asked to look at this step. */
    function gotoFeature(id, fromList) {
      clearTimeout(restartTimer);
      U.paused = true; writeStore();
      CH = { kind: 'feature', feature: id, on: true, verb: 'Showing' };
      keepFocus(function () { renderFeats(); renderYaml(); renderOnNow(); renderChange(); });
      applyEmphasis(true);
      seekTo(stepFor(id));
      A.announce(changeText());
    }
    function doReset() {
      clearTimeout(restartTimer); clearStore(); defaults();
      speedSeg.set('1'); pipe.setSpeed(1);
      refresh({ kind: 'other', text: 'Reset to the defaults: HTTPS, nothing turned on, playing at 1×.' });
    }

    /* ---------- playback controls: they are the only thing that changes play or pause ---------- */
    function userPlay() {
      clearTimeout(restartTimer); U.paused = false; writeStore(); lastManual = false;
      if (pipe.finished) { clearLog(); showResult(false); pipe.replay(); } else pipe.play();
    }
    function userPause() { clearTimeout(restartTimer); U.paused = true; writeStore(); pipe.pause(); }
    btnPlay.addEventListener('click', function () { if (pipe.playing) userPause(); else userPlay(); });
    btnStep.addEventListener('click', function () {
      clearTimeout(restartTimer); U.paused = true; writeStore(); lastManual = true;
      if (pipe.finished) { clearLog(); showResult(false); pipe.seek(-1); }
      pipe.step();
    });
    btnBack.addEventListener('click', function () {
      clearTimeout(restartTimer); U.paused = true; writeStore(); lastManual = true;
      var i = pipe.index; if (i < 0) return;
      seekTo(i - 1);
      if (i - 1 < 0) caption.textContent = PAUSED_TXT;
      A.announce(i - 1 < 0 ? 'Back at the start' : 'Step ' + i + ' of ' + TL.length);
    });
    btnReplay.addEventListener('click', function () { clearTimeout(restartTimer); U.paused = false; writeStore(); lastManual = false; clearLog(); showResult(false); pipe.replay(); });
    failSwitch.addEventListener('click', function () {
      S.fail = !S.fail; S.failCause = null;
      A.announce(S.fail ? 'Make it fail is on. Choose where it breaks.' : 'Make it fail is off.');
      refresh({ kind: 'other', seekFail: true, text: S.fail ? 'Make it fail is on: choose the hop and the cause.' : 'Make it fail is off: the request succeeds.' });
    });
    /* Clicking a node in failure mode picks that hop. */
    pipe.el.addEventListener('click', function (e) {
      if (!S.fail) return;
      var n = e.target.closest && e.target.closest('.lg-node[data-stage]'); if (!n) return;
      var i = STAGE.indexOf(n.dataset.stage); if (i < 1 || !C.forStage(i, S).length) return;
      S.failStage = i; S.failCause = null; failChanged();
    });
    pipe.el.classList.add('is-picker-capable');

    refresh(undefined, { initial: true });

    /* Start playing when the pipeline scrolls into view, unless the person left it paused or reduced motion is on. */
    var io = null, started = false;
    function maybeStart() {
      if (started) return; started = true;
      if (U.paused || A.reduced()) return;
      lastManual = false; pipe.replay();
    }
    if ('IntersectionObserver' in window) {
      io = new IntersectionObserver(function (es) { es.forEach(function (e) { if (e.isIntersecting) { maybeStart(); io.disconnect(); } }); }, { threshold: 0.35 });
      io.observe(pipeHost);
    } else maybeStart();

    return {
      cleanup: function () { clearTimeout(restartTimer); if (io) io.disconnect(); pipe.destroy(); }
    };
  });
})();
