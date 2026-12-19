/* Gateway API guide: failure cases.
   One entry per way a request can stop. Used by Troubleshooting (the cards) and by Request flow ("Make it fail").
   `kind: 'std'` means the condition reason is defined by the Gateway API. `kind: 'impl'` means the controller
   (here Envoy Gateway) defines it, so another controller may report something else.
   Messages marked real: true were read from the dev cluster (Envoy Gateway v1.10); the others show the shape only. */
(function () {
  'use strict';
  var GL = window.GatewayLearn = window.GatewayLearn || {};
  var Y = GL.yaml = GL.yaml || {};

  function jp(kind, name, ns, path) {
    return 'kubectl ' + (ns ? '-n ' + ns + ' ' : '') + 'get ' + kind + ' ' + name + " -o jsonpath='{range " + path + ".conditions[*]}{.type}={.status} {.reason}: {.message}{\"\\n\"}{end}'";
  }
  function routeStatus(kind, name, ns) { return jp(kind, name, ns, '.status.parents[*]'); }

  var CASES = [
    /* ---------------------------------------------------------- Gateway */
    {
      id: 'pending', stage: 1, kind: 'std', sees: { text: 'Connection timed out', code: null, drop: true },
      symptoms: ['route-not-attached', 'connect'],
      title: 'Pending: nothing has reconciled this object',
      reason: 'Pending', ctype: 'Accepted / Programmed',
      cond: [
        { obj: 'Gateway gateway-system/legacy', type: 'Accepted', status: 'Unknown', reason: 'Pending', message: 'Waiting for controller', real: true },
        { obj: 'Gateway gateway-system/legacy', type: 'Programmed', status: 'Unknown', reason: 'Pending', message: 'Waiting for controller', real: true }
      ],
      why: 'No controller has picked this Gateway up. The usual cause is a gatewayClassName that points to a GatewayClass whose controller is not running, or to a class that does not exist.',
      fix: ['Check that the GatewayClass exists and shows Accepted=True.', 'Check that the controller named in spec.controllerName is installed and running.', 'If you meant another class, set the right gatewayClassName.'],
      confirm: ['kubectl get gatewayclass', 'kubectl get gatewayclass <name> -o jsonpath=\'{.spec.controllerName}\'', 'kubectl -n gateway-system get gateway legacy -o jsonpath=\'{.spec.gatewayClassName}\''],
      note: 'In the dev cluster the class "orphan-class" names a controller that is not installed, so every Gateway that uses it stays Pending.'
    },
    {
      id: 'address-not-assigned', stage: 1, kind: 'std', sees: { text: 'Connection timed out', code: null, drop: true },
      symptoms: ['connect'],
      title: 'The Gateway has no address yet',
      reason: 'AddressNotAssigned', ctype: 'Programmed',
      cond: [{ obj: 'Gateway gateway-system/edge', type: 'Programmed', status: 'False', reason: 'AddressNotAssigned', message: 'No addresses have been assigned to the Gateway', real: false }],
      why: 'The controller accepted the Gateway but the network has not given it an address. Typical causes: the LoadBalancer Service is still pending, there is no load balancer implementation in the cluster, or the address pool is exhausted.',
      fix: ['Look at the Service the controller created for this Gateway and read its events.', 'On a local cluster, install a load balancer (for example MetalLB or the one your distribution ships).', 'Free an address or enlarge the pool if it is exhausted.'],
      confirm: ['kubectl -n gateway-system get gateway edge', 'kubectl -n envoy-gateway-system get svc', 'kubectl -n envoy-gateway-system describe svc <service>'],
      note: 'The reason AddressNotAssigned is defined by the Gateway API. The Service name and namespace depend on the controller.'
    },
    {
      id: 'invalid', stage: 1, kind: 'std', sees: { text: 'Connection fails (refused or reset)', code: null, drop: true },
      symptoms: ['tls', 'connect'],
      title: 'Invalid: the Gateway or a listener is not valid',
      reason: 'Invalid', ctype: 'Programmed',
      cond: [
        { obj: 'Gateway gateway-system/edge, listener https', type: 'ResolvedRefs', status: 'False', reason: 'InvalidCertificateRef', message: 'No valid secrets exist: certificate refs 0: Secret gateway-system/example-com-tls does not exist.', real: true },
        { obj: 'Gateway gateway-system/edge, listener https', type: 'Programmed', status: 'False', reason: 'Invalid', message: 'Listener is invalid, see other Conditions for details.', real: true }
      ],
      why: 'Invalid is the summary. It says the listener cannot be programmed and points you to the other conditions on the same listener. Read ResolvedRefs and Accepted first: they name the field that is wrong.',
      fix: ['Run kubectl get gateway -o yaml and read status.listeners[].conditions.', 'Fix what the other condition names (a certificate reference, a port, a protocol, a hostname).', 'The listener turns Programmed=True when the controller has pushed it to the proxy.'],
      confirm: ['kubectl -n gateway-system get gateway edge -o jsonpath=\'{range .status.listeners[*]}{.name}{"\\n"}{range .conditions[*]}  {.type}={.status} {.reason}: {.message}{"\\n"}{end}{end}\''],
      note: 'Gateway API: Invalid is used on Programmed and Accepted when the object is syntactically or semantically invalid.'
    },
    /* --------------------------------------------------------- Listener */
    {
      id: 'invalid-certificate-ref', stage: 2, kind: 'std', sees: { text: 'TLS handshake failure', code: null, tls: true },
      symptoms: ['tls'],
      title: 'Invalid certificate reference',
      reason: 'InvalidCertificateRef', ctype: 'ResolvedRefs (listener)',
      cond: [
        { obj: 'Gateway gateway-system/edge, listener https', type: 'ResolvedRefs', status: 'False', reason: 'InvalidCertificateRef', message: 'No valid secrets exist: certificate refs 0: Secret gateway-system/example-com-tls does not exist.', real: true },
        { obj: 'Gateway gateway-system/edge, listener https', type: 'Programmed', status: 'False', reason: 'Invalid', message: 'Listener is invalid, see other Conditions for details.', real: true }
      ],
      why: 'A certificateRef on the HTTPS or TLS listener points to a Secret that does not exist, is not of type kubernetes.io/tls, or holds malformed data. The listener cannot serve TLS, so clients fail during the handshake.',
      fix: ['Create the Secret in the Gateway namespace, or fix the name in tls.certificateRefs.', 'Check that the Secret is type kubernetes.io/tls with tls.crt and tls.key.', 'If the Secret lives in another namespace, add a ReferenceGrant (see ref-not-permitted).'],
      confirm: ['kubectl -n gateway-system get secret example-com-tls', 'kubectl -n gateway-system get secret example-com-tls -o jsonpath=\'{.type}\'', 'openssl s_client -connect <gateway-address>:443 -servername shop.example.com </dev/null'],
      yaml: [{ title: 'Gateway listener with a certificate', lines: 'gatewayTls' }],
      note: 'What the client sees depends on the controller: a TLS alert, a reset, or a refused connection. The condition is the reliable signal.'
    },
    {
      id: 'no-listener', stage: 2, kind: 'std', sees: { text: 'Connection refused', code: null, drop: true },
      symptoms: ['tls', 'connect'],
      title: 'No listener for this port',
      reason: 'No condition', ctype: 'none',
      cond: [],
      why: 'The client connects to a port or protocol that no listener uses. Nothing is wrong with any status: the Gateway is healthy, the listener just is not there.',
      fix: ['List the listeners and their ports with kubectl get gateway -o yaml.', 'Connect to a port that has a listener, or add a listener for this port.', 'Remember that the Service the controller creates exposes only the listener ports.'],
      confirm: ['kubectl -n gateway-system get gateway edge -o jsonpath=\'{range .spec.listeners[*]}{.name} {.protocol} {.port}{"\\n"}{end}\'', 'kubectl -n gateway-system get gateway edge -o jsonpath=\'{.status.addresses}\''],
      note: 'Check this one first when you see "connection refused": it never shows up in status.'
    },
    {
      id: 'ref-not-permitted-listener', hidden: true, stage: 2, kind: 'std', sees: { text: 'TLS handshake failure', code: null, tls: true },
      symptoms: ['tls', 'one-namespace'],
      title: 'Certificate in another namespace without a ReferenceGrant',
      reason: 'RefNotPermitted', ctype: 'ResolvedRefs (listener)',
      cond: [{ obj: 'Gateway gateway-system/edge, listener https', type: 'ResolvedRefs', status: 'False', reason: 'RefNotPermitted', message: 'Reference to Secret cert-store/example-com-tls is not permitted by any ReferenceGrant', real: false }],
      why: 'The listener references a Secret in another namespace and nothing in that namespace allows it. A cross-namespace reference needs a ReferenceGrant in the namespace of the target.',
      fix: ['Create a ReferenceGrant in the Secret\'s namespace that lists Gateway (from gateway-system) and Secret (to) with the Secret name.', 'Or move the Secret into the Gateway namespace.'],
      confirm: ['kubectl -n cert-store get referencegrant', 'kubectl -n cert-store get referencegrant -o yaml'],
      yaml: [{ title: 'Gateway with a cross-namespace certificate', lines: 'gatewayTlsCrossNs' }, { title: 'ReferenceGrant in the Secret namespace', lines: 'certGrant' }]
    },
    /* ------------------------------------------------------------ Route */
    {
      id: 'no-matching-listener-hostname', stage: 3, kind: 'std', sees: { text: '404 Not Found', code: 404 },
      symptoms: ['404', 'route-not-attached'],
      title: 'No matching listener hostname',
      reason: 'NoMatchingListenerHostname', ctype: 'Accepted (route)',
      cond: [{ obj: 'HTTPRoute internal-tools/docs', type: 'Accepted', status: 'False', reason: 'NoMatchingListenerHostname', message: 'There were no hostname intersections between the HTTPRoute and this parent ref\'s Listener(s).', real: true }],
      why: 'The route is allowed to attach, but its hostnames do not overlap with the hostname of any listener it targets. A listener with hostname "*.example.com" accepts "docs.example.com" but not "docs.public.example.org".',
      fix: ['Change spec.hostnames on the route so it falls under a listener hostname.', 'Or change the listener hostname (or remove it to accept any host).', 'Hostnames are matched as exact names or as a leading wildcard label.'],
      confirm: [routeStatus('httproute', 'docs', 'internal-tools'), 'kubectl -n gateway-system get gateway edge -o jsonpath=\'{range .spec.listeners[*]}{.name} {.hostname}{"\\n"}{end}\''],
      yaml: [{ title: 'Route hostname inside the listener hostname', lines: 'routeFixHostname' }]
    },
    {
      id: 'not-allowed-by-listeners', stage: 3, kind: 'std', sees: { text: '404 Not Found', code: 404 },
      symptoms: ['404', 'route-not-attached', 'one-namespace'],
      title: 'Not allowed by listeners',
      reason: 'NotAllowedByListeners', ctype: 'Accepted (route)',
      cond: [{ obj: 'HTTPRoute payments/ledger', type: 'Accepted', status: 'False', reason: 'NotAllowedByListeners', message: 'No listener of Gateway gateway-system/internal allows routes from namespace payments', real: false }],
      why: 'The listener\'s allowedRoutes does not permit this route. The default is namespaces.from: Same, so a route in another namespace is ignored unless the Gateway owner opens the listener to it (All, or a Selector that matches the namespace). kinds can also exclude the route kind.',
      fix: ['Ask the Gateway owner to set allowedRoutes.namespaces.from to Selector and label or name your namespace.', 'Prefer a selector on kubernetes.io/metadata.name: it is set by Kubernetes and cannot be edited.', 'If the route kind is the problem, add it to allowedRoutes.kinds.'],
      confirm: [routeStatus('httproute', 'ledger', 'payments'), 'kubectl -n gateway-system get gateway internal -o jsonpath=\'{range .spec.listeners[*]}{.name} {.allowedRoutes}{"\\n"}{end}\'', 'kubectl get ns payments --show-labels'],
      yaml: [{ title: 'Listener that accepts routes from named namespaces', lines: 'allowSelector' }],
      note: 'This is the usual answer to "it works in one namespace only".'
    },
    {
      id: 'no-matching-parent', stage: 3, kind: 'std', sees: { text: '404 Not Found', code: 404 },
      symptoms: ['404', 'route-not-attached'],
      title: 'No matching parent',
      reason: 'NoMatchingParent', ctype: 'Accepted (route)',
      cond: [{ obj: 'HTTPRoute shop/orders', type: 'Accepted', status: 'False', reason: 'NoMatchingParent', message: 'No listener named "web" on Gateway gateway-system/edge', real: false }],
      why: 'The parentRef is fine (the Gateway exists) but its sectionName or port matches no listener. A typo in sectionName is the most common cause.',
      fix: ['Compare parentRefs[].sectionName and port with the listener names and ports on the Gateway.', 'Remove sectionName to attach to every listener that accepts the route.'],
      confirm: [routeStatus('httproute', 'orders', 'shop'), 'kubectl -n gateway-system get gateway edge -o jsonpath=\'{range .spec.listeners[*]}{.name} {.port}{"\\n"}{end}\''],
      yaml: [{ title: 'parentRef that names an existing listener', lines: 'sectionName' }]
    },
    {
      id: 'no-parent-status', stage: 3, kind: 'std', sees: { text: '404 Not Found', code: 404 },
      symptoms: ['404', 'route-not-attached'],
      title: 'The route has no parent status at all',
      reason: 'status.parents is empty', ctype: 'none',
      cond: [],
      why: 'A controller only writes status on routes that point to a Gateway it owns. If the Gateway does not exist, or belongs to a class owned by another controller, nobody reports anything. The Gateway API requires controllers to stay silent on objects outside their scope.',
      fix: ['Check that parentRefs[].name, namespace and kind point to a real Gateway.', 'Check that the Gateway\'s GatewayClass is handled by the controller you expect.', 'Wait a few seconds: a new route can take a moment to get its first status.'],
      confirm: ['kubectl -n internal-tools get httproute old-admin -o jsonpath=\'{.spec.parentRefs}\'', 'kubectl get gateway -A', 'kubectl -n internal-tools get httproute old-admin -o jsonpath=\'{.status}\''],
      note: 'In the dev cluster the route old-admin shows this: its parentRef names a Gateway that is not there.'
    },
    {
      id: 'stale-status', stage: 3, kind: 'std', sees: { text: '404 Not Found', code: 404 },
      symptoms: ['404'],
      title: 'The status is older than the spec',
      reason: 'status.observedGeneration < metadata.generation', ctype: 'none',
      cond: [],
      why: 'Every condition carries observedGeneration, the metadata.generation the controller last processed. When it is lower than the object\'s own generation, the controller has not seen the latest edit, so the conditions describe the previous version. A new path or hostname may still answer 404 because the proxy runs the old configuration.',
      fix: ['Wait a few seconds and read the status again: a busy controller catches up.', 'If it stays behind, check that the controller is running and reconciling (its logs and restarts).', 'Check that the gatewayClassName or parentRefs still point at something that controller owns.'],
      confirm: ['kubectl -n internal-tools get httproute old-admin -o jsonpath=\'{.metadata.generation}\'', 'kubectl -n internal-tools get httproute old-admin -o jsonpath=\'{range .status.parents[*].conditions[*]}{.type} observedGeneration={.observedGeneration}{"\\n"}{end}\''],
      note: 'Older controllers do not set observedGeneration. The dashboard does not judge those conditions.'
    },
    {
      id: 'no-route-match', stage: 3, kind: 'std', sees: { text: '404 Not Found', code: 404 },
      symptoms: ['404'],
      title: 'No rule matches the request',
      reason: 'No condition', ctype: 'none',
      cond: [{ obj: 'HTTPRoute shop/orders', type: 'Accepted', status: 'True', reason: 'Accepted', message: 'Route is accepted', real: false }],
      why: 'Every condition is True and the answer is still 404: the request simply matches no rule. Common causes are a wrong path prefix, a header or method the rule requires, or a Host header that differs from spec.hostnames.',
      fix: ['Replay the request with curl -v and the exact Host header.', 'Check matches[].path (PathPrefix /orders also matches /orders/1 but not /order).', 'Remember that the most specific match wins, not the first one in the file.'],
      confirm: ['curl -v -H "Host: shop.example.com" http://<gateway-address>/orders', 'kubectl -n shop get httproute orders -o jsonpath=\'{.spec.rules}\'']
    },
    {
      id: 'unauthorized', stage: 3, kind: 'impl', needs: 'auth', sees: { text: '401 Unauthorized', code: 401 },
      symptoms: ['401'],
      title: 'Authentication rejects the request',
      reason: 'No condition', ctype: 'none',
      cond: [{ obj: 'SecurityPolicy shop/orders-jwt', type: 'Accepted', status: 'True', reason: 'Accepted', message: 'Policy has been accepted.', real: false }],
      why: 'The policy works as designed: the request has no valid token. A SecurityPolicy is an Envoy Gateway resource (implementation-specific). The Gateway API itself only defines an Experimental ExternalAuth filter on HTTPRoute.',
      fix: ['Send a valid token: curl -H "Authorization: Bearer <token>".', 'If valid tokens are rejected, compare issuer and JWKS URI in the policy with the token.', 'Check that the policy status is Accepted and that its targetRef names the route.'],
      confirm: ['kubectl -n shop get securitypolicy orders-jwt -o jsonpath=\'{range .status.ancestors[*].conditions[*]}{.type}={.status} {.reason}{"\\n"}{end}\'', 'kubectl -n envoy-gateway-system logs deploy/envoy-gateway | tail']
    },
    {
      id: 'rate-limited', stage: 3, kind: 'impl', needs: 'ratelimit', sees: { text: '429 Too Many Requests', code: 429 },
      symptoms: ['429'],
      title: 'Rate limit exceeded',
      reason: 'No condition', ctype: 'none',
      cond: [{ obj: 'BackendTrafficPolicy shop/orders-rate-limit', type: 'Accepted', status: 'True', reason: 'Accepted', message: 'Policy has been accepted.', real: false }],
      why: 'The client sent more requests than the limit allows, so the proxy answers 429 itself. Rate limiting is not part of the Gateway API: in Envoy Gateway it is a BackendTrafficPolicy. Local limits are counted per proxy replica, global limits need a shared Redis.',
      fix: ['Slow the client down or raise the limit.', 'With several proxy replicas, local limits multiply: use a global limit if you need one shared budget.'],
      confirm: ['kubectl -n shop get backendtrafficpolicy orders-rate-limit -o yaml', 'curl -i http://<gateway-address>/orders   # look for 429 and rate-limit headers']
    },
    /* ---------------------------------------------------------- Backend */
    {
      id: 'backend-not-found', stage: 4, kind: 'std', sees: { text: '500 Internal Server Error', code: 500 },
      symptoms: ['500'],
      title: 'Backend not found',
      reason: 'BackendNotFound', ctype: 'ResolvedRefs (route)',
      cond: [{ obj: 'HTTPRoute shop/recommendations', type: 'ResolvedRefs', status: 'False', reason: 'BackendNotFound', message: 'Failed to process route rule 0 backendRef 0: service shop/recommendations not found.', real: true }],
      why: 'A backendRef names a Service that does not exist in that namespace. The route is accepted, but the Gateway API requires a 500 for the share of traffic that would have gone to an invalid backendRef.',
      fix: ['Create the Service, or correct the name (and namespace) in backendRefs.', 'Services are looked up in the route namespace unless backendRef.namespace is set.'],
      confirm: [routeStatus('httproute', 'recommendations', 'shop'), 'kubectl -n shop get svc recommendations'],
      yaml: [{ title: 'Route that points to an existing Service', lines: 'routeFixBackend' }]
    },
    {
      id: 'port-not-found', stage: 4, kind: 'impl', sees: { text: '500 Internal Server Error', code: 500 },
      symptoms: ['500'],
      title: 'Port not found on the Service',
      reason: 'PortNotFound', ctype: 'ResolvedRefs (route)',
      cond: [{ obj: 'HTTPRoute shop/cart', type: 'ResolvedRefs', status: 'False', reason: 'PortNotFound', message: 'Failed to process route rule 0 backendRef 0: TCP Port 9999 not found on Service shop/cart.', real: true }],
      why: 'backendRef.port must be one of the Service ports (port, not targetPort). Envoy Gateway reports PortNotFound for this. The Gateway API does not define that reason: other controllers may use BackendNotFound or another reason.',
      fix: ['Open the Service and copy the port from spec.ports[].port.', 'Use the Service port, not the container port.'],
      confirm: [routeStatus('httproute', 'cart', 'shop'), 'kubectl -n shop get svc cart -o jsonpath=\'{.spec.ports}\''],
      note: 'The reason PortNotFound is implementation-specific (Envoy Gateway). The failure itself, a 500, is required by the Gateway API.'
    },
    {
      id: 'ref-not-permitted', stage: 4, kind: 'std', sees: { text: '500 Internal Server Error', code: 500 },
      symptoms: ['500', 'one-namespace'],
      title: 'Reference not permitted',
      reason: 'RefNotPermitted', ctype: 'ResolvedRefs (route)',
      cond: [{ obj: 'HTTPRoute shop/checkout', type: 'ResolvedRefs', status: 'False', reason: 'RefNotPermitted', message: 'Backend ref to Service payments/ledger not permitted by any ReferenceGrant', real: false }],
      why: 'The route points to a Service in another namespace and the owner of that namespace has not granted it. Without a ReferenceGrant in the target namespace the reference is refused, and requests to it get a 500.',
      fix: ['In the namespace of the Service, create a ReferenceGrant: from (group, kind, namespace of the route) and to (group, kind, optionally the name of the Service).', 'Keep the grant narrow: name the Service instead of allowing every Service.'],
      confirm: [routeStatus('httproute', 'checkout', 'payments'), 'kubectl -n payments get referencegrant -o yaml'],
      yaml: [{ title: 'ReferenceGrant in the namespace of the Service', lines: 'referenceGrant' }]
    },
    {
      id: 'invalid-kind', stage: 4, kind: 'std', sees: { text: '500 Internal Server Error', code: 500 },
      symptoms: ['500'],
      title: 'Invalid kind in a backendRef',
      reason: 'InvalidKind', ctype: 'ResolvedRefs (route)',
      cond: [{ obj: 'HTTPRoute shop/orders', type: 'ResolvedRefs', status: 'False', reason: 'InvalidKind', message: 'Unsupported backendRef kind "Deployment"', real: false }],
      why: 'backendRef.group and kind default to Service (core group). Anything else must be a kind the controller supports as a backend, such as an Envoy Gateway Backend. A Deployment or a Pod is not a valid backend.',
      fix: ['Point backendRefs at a Service.', 'If you use another kind on purpose, check that your controller supports it and that the group is set.'],
      confirm: [routeStatus('httproute', 'orders', 'shop'), 'kubectl -n shop get httproute orders -o jsonpath=\'{.spec.rules[*].backendRefs}\'']
    },
    {
      id: 'unsupported-value', stage: 3, kind: 'std', sees: { text: '500 Internal Server Error', code: 500 },
      symptoms: ['500'],
      title: 'Unsupported value',
      reason: 'UnsupportedValue', ctype: 'Accepted (route or listener)',
      cond: [{ obj: 'HTTPRoute shop/orders', type: 'Accepted', status: 'False', reason: 'UnsupportedValue', message: 'Unsupported regular expression in path match', real: false }],
      why: 'A field holds a value the controller does not recognise or supports only partly. Examples: a RegularExpression match (implementation-specific support), a filter type that is not implemented, an Extended feature the controller does not offer.',
      fix: ['Read the condition message: it names the field.', 'Check the controller\'s supported features (GatewayClass status.supportedFeatures) and its documentation.', 'Use a Core or widely supported alternative, for example PathPrefix instead of RegularExpression.'],
      confirm: [routeStatus('httproute', 'orders', 'shop'), 'kubectl get gatewayclass <name> -o jsonpath=\'{.status.supportedFeatures}\''],
      note: 'The route is rejected or partly rejected, so what the client sees depends on which rules still work. Often it is a 404 or a 500.'
    },
    {
      id: 'endpoints-not-found', stage: 4, kind: 'impl', sees: { text: '503 Service Unavailable', code: 503 },
      symptoms: ['503'],
      title: 'No ready endpoints',
      reason: 'EndpointsNotFound', ctype: 'BackendsAvailable (Envoy Gateway)',
      cond: [{ obj: 'HTTPRoute shop/search', type: 'BackendsAvailable', status: 'False', reason: 'EndpointsNotFound', message: 'Failed to find endpoints: no ready endpoints for the related Service shop/search.', real: true }],
      why: 'The Service exists and the route is valid, but no Pod behind it is Ready. Selector mismatch, failing readiness probes, or zero replicas all look the same. Envoy Gateway reports this as its own condition type, BackendsAvailable, and answers 503. ResolvedRefs stays True.',
      fix: ['Check that the Service selector matches the Pod labels.', 'Check that Pods are Running and Ready, and look at their readiness probes.', 'Scale the Deployment up if it is at zero.'],
      confirm: ['kubectl -n shop get endpointslices -l kubernetes.io/service-name=search', 'kubectl -n shop get pods -l <selector> -o wide', 'kubectl -n shop describe svc search'],
      note: 'BackendsAvailable and EndpointsNotFound are Envoy Gateway names. The Gateway API has no condition for "no ready endpoints".'
    },
    {
      id: 'backend-tls-failed', stage: 4, kind: 'std', needs: 'btls', sees: { text: '503 Service Unavailable', code: 503 },
      symptoms: ['503'],
      title: 'Backend TLS validation fails',
      reason: 'InvalidCACertificateRef / handshake error', ctype: 'BackendTLSPolicy status',
      cond: [{ obj: 'BackendTLSPolicy shop/orders-tls', type: 'ResolvedRefs', status: 'False', reason: 'InvalidCACertificateRef', message: 'ConfigMap shop/orders-ca not found', real: false }],
      why: 'A BackendTLSPolicy makes the Gateway verify the Pod certificate. If the CA ConfigMap is missing, the CA does not sign the certificate, or validation.hostname does not match a name in it, the proxy cannot open the upstream connection and answers 503.',
      fix: ['Create the ConfigMap with ca.crt, or fix caCertificateRefs.', 'Set validation.hostname to a name that is in the Pod certificate (subject alternative names).', 'Read the policy status: status.ancestors[].conditions.'],
      confirm: ['kubectl -n shop get backendtlspolicy orders-tls -o jsonpath=\'{range .status.ancestors[*].conditions[*]}{.type}={.status} {.reason}: {.message}{"\\n"}{end}\'', 'kubectl -n shop get configmap orders-ca']
    },
    /* -------------------------------------------------------------- Pod */
    {
      id: 'upstream-reset', stage: 5, kind: 'impl', sees: { text: '503 Service Unavailable', code: 503 },
      symptoms: ['503'],
      title: 'The Pod resets the connection',
      reason: 'No condition', ctype: 'none',
      cond: [],
      why: 'The route and the Service are fine, the Pod accepts the connection and drops it, or it is restarting. Envoy shows "upstream connect error or disconnect/reset before headers" and answers 503. No status condition explains it: look at the Pod.',
      fix: ['Read the Pod logs and events (crash loops, OOM kills, failing probes).', 'Add a retry for connection errors if the failures are short-lived (see Request flow).', 'Check that the container listens on the targetPort of the Service.'],
      confirm: ['kubectl -n shop get pods', 'kubectl -n shop logs <pod> --previous', 'kubectl -n shop describe pod <pod>']
    },
    {
      id: 'upstream-timeout', stage: 5, kind: 'std', needs: 'timeout', sees: { text: '504 Gateway Timeout', code: 504 },
      symptoms: ['504'],
      title: 'The Pod answers too slowly',
      reason: 'No condition', ctype: 'none',
      cond: [],
      why: 'The request exceeded timeouts.request, so the Gateway gave up and returned a timeout error. Envoy answers 504. HTTPRoute timeouts are Extended support in the Standard channel (feature HTTPRouteRequestTimeout).',
      fix: ['Find out why the Pod is slow: look at its logs, CPU throttling and downstream calls.', 'Raise timeouts.request only if the work really takes that long. "0s" disables the timeout.', 'Keep timeouts.request at or above timeouts.backendRequest, and remember that retries share the request budget.'],
      confirm: ['kubectl -n shop get httproute orders -o jsonpath=\'{.spec.rules[*].timeouts}\'', 'kubectl -n shop top pod']
    },
    {
      id: 'app-error', stage: 5, kind: 'std', sees: { text: '500 from the application', code: 500 },
      symptoms: ['500'],
      title: 'The application itself returns 500',
      reason: 'No condition', ctype: 'none',
      cond: [],
      why: 'The request got all the way to the Pod and the application failed. The Gateway forwards the response unchanged. All Gateway API conditions are True. Retry rules do not help unless they list the status code.',
      fix: ['Read the application logs.', 'Compare with a request that goes straight to the Service (kubectl port-forward) to rule out the Gateway.'],
      confirm: ['kubectl -n shop logs deploy/orders', 'kubectl -n shop port-forward svc/orders 8080:8080']
    }
  ];

  var SYMPTOMS = [
    { id: '404', label: '404 Not Found', hint: 'The Gateway answers but finds no route' },
    { id: '503', label: '503 Service Unavailable', hint: 'A backend is not reachable' },
    { id: '500', label: '500 Internal Server Error', hint: 'A reference is broken, or the app failed' },
    { id: '504', label: '504 Gateway Timeout', hint: 'The Pod is too slow' },
    { id: 'tls', label: 'TLS or connection error', hint: 'The handshake fails or the port is closed' },
    { id: 'route-not-attached', label: 'Route not attached', hint: 'The route has no Accepted=True parent' },
    { id: 'one-namespace', label: 'Works in one namespace only', hint: 'Cross-namespace references' },
    { id: '401', label: '401 / 403', hint: 'A policy rejects the request' },
    { id: '429', label: '429 Too Many Requests', hint: 'A rate limit applies' },
    { id: 'connect', label: 'Connection times out', hint: 'No address, nothing programmed' }
  ];

  var byId = {};
  CASES.forEach(function (c) { byId[c.id] = c; });

  /* The Request flow "make it fail" menu: causes per stage, shown when they apply to the current setup. */
  GL.cases = {
    list: CASES,
    byId: byId,
    symptoms: SYMPTOMS,
    forStage: function (stage, s) {
      return CASES.filter(function (c) {
        if (c.stage !== stage || c.hidden) return false;
        if (c.needs && !(s.features || {})[c.needs]) return false;
        if (s.proto === 'tcp' && c.stage === 3 && c.id !== 'no-matching-parent' && c.id !== 'not-allowed-by-listeners' && c.id !== 'no-parent-status') return false;
        if (s.proto === 'tcp' && c.id === 'no-matching-listener-hostname') return false;
        if ((s.proto === 'tcp') && (c.id === 'invalid-certificate-ref' || c.id === 'unsupported-value')) return false;
        if (c.id === 'invalid-certificate-ref' && s.proto !== 'tls' && !s.tls) return false;
        if (c.id === 'invalid-certificate-ref' && s.proto === 'tls') return false; // passthrough has no certificate on the Gateway
        if ((s.proto === 'tls' || s.proto === 'tcp') && (c.id === 'upstream-timeout' || c.id === 'app-error' || c.id === 'rate-limited' || c.id === 'unauthorized' || c.id === 'no-route-match')) return false;
        if (c.id === 'upstream-timeout' && s.proto === 'grpc') return !!(s.features || {}).timeout;
        return true;
      });
    }
  };
  /* Plain-text recipe for the YAML snippets named in a case. */
  GL.cases.yamlFor = function (name) { return (Y.troubleshooting || {})[name] || []; };
})();
