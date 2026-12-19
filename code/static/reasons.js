/* Plain-English explanations for the condition reasons the dashboard shows.
   One place, easy to review. Every entry says what the condition means and the usual fix.
   `spec: true` means the reason is defined by the Gateway API specification
   (https://gateway-api.sigs.k8s.io/reference/spec/); `spec: false` means it is reported by
   a controller (for example Envoy Gateway) and its exact meaning depends on that controller.
   The Learn guide anchor for each entry is #/learn/troubleshooting/<reason-in-kebab-case>. */
window.GATEWAY_REASONS = {
  BackendNotFound: {
    spec: true,
    summary: 'A backendRef on the route points to a backend, usually a Service, that does not exist.',
    fix: 'Create the Service, or correct the name or namespace in the route’s backendRefs.',
  },
  PortNotFound: {
    spec: false,
    summary: 'The route’s backendRef names a port that the Service does not expose. The Gateway API does not define this reason; it is reported by the controller.',
    fix: 'Use a port that is listed in the Service’s spec.ports, or add that port to the Service.',
  },
  EndpointsNotFound: {
    spec: false,
    summary: 'The Service exists but has no ready endpoints, so there is nothing to send traffic to. The Gateway API does not define this reason; it is reported by the controller.',
    fix: 'Check that the Service selector matches running, ready Pods (kubectl get endpointslices -n <namespace>).',
  },
  NoMatchingListenerHostname: {
    spec: true,
    summary: 'The Gateway has no compatible listener whose hostname matches the route’s hostnames.',
    fix: 'Add a hostname to the route that the listener accepts (or change the listener hostname), or attach to a different listener.',
  },
  NoMatchingParent: {
    spec: true,
    summary: 'There is no matching parent: the route’s parentRef does not match a Gateway listener (for example because of its sectionName or port).',
    fix: 'Check parentRefs: the Gateway name, namespace, and the listener name (sectionName) or port.',
  },
  NotAllowedByListeners: {
    spec: true,
    summary: 'The listener’s allowedRoutes does not permit this route, because of its namespace or its kind.',
    fix: 'Change allowedRoutes on the listener (namespaces or kinds), or move the route to an allowed namespace.',
  },
  RefNotPermitted: {
    spec: true,
    summary: 'A reference to an object in another namespace is not allowed, because no ReferenceGrant permits it.',
    fix: 'Create a ReferenceGrant in the target namespace that allows this kind of reference from the route’s namespace.',
  },
  InvalidCertificateRef: {
    spec: true,
    summary: 'The listener’s TLS configuration has at least one certificateRef that is invalid or does not exist, for example a missing Secret or one in another namespace without a ReferenceGrant.',
    fix: 'Create the TLS Secret (or fix its name and namespace in certificateRefs); for another namespace add a ReferenceGrant.',
  },
  InvalidKind: {
    spec: true,
    summary: 'A rule references an unknown or unsupported group and/or kind.',
    fix: 'Use a supported kind in the reference, for example Service for a backendRef.',
  },
  UnsupportedValue: {
    spec: true,
    summary: 'A field has an enum value that the controller does not recognise.',
    fix: 'Read the condition message to see which field, then use a supported value or another controller.',
  },
  Pending: {
    spec: true,
    summary: 'A controller has not reconciled this resource yet, so the condition is still unknown.',
    fix: 'Wait a moment. If it stays Pending, check that the GatewayClass names a controller that is installed and running.',
  },
  Invalid: {
    spec: true,
    summary: 'The listener (or Gateway) is syntactically or semantically invalid and cannot be programmed.',
    fix: 'Look at the other conditions on the same listener (for example ResolvedRefs) for the cause and fix that first.',
  },
  // The four below are raised by this dashboard, not by a controller: it reads each listener's
  // certificateRefs and joins them to cert-manager Certificate objects (it never reads Secrets).
  // `guide: false` means the Learn guide has no page for them.
  CertificateExpired: {
    spec: false, guide: false,
    summary: 'The certificate behind a listener has passed its notAfter time. Clients refuse the TLS handshake, so the listener serves errors.',
    fix: 'Look at the Certificate cert-manager manages for this Secret (kubectl describe certificate -n <namespace> <name>) and its CertificateRequest, Order and Challenge to see why renewal failed. Fix that and cert-manager issues a new certificate.',
  },
  CertificateNotReady: {
    spec: false, guide: false,
    summary: 'cert-manager reports that the Certificate behind a listener is not Ready, so the Secret may be missing, stale or about to stop working.',
    fix: 'Read the Ready condition message shown above, then check the Certificate’s Issuer or ClusterIssuer and the CertificateRequest cert-manager created (kubectl describe certificate -n <namespace> <name>).',
  },
  CertificateExpiring: {
    spec: false, guide: false,
    summary: 'The certificate behind a listener expires within the warning window (CERT_EXPIRY_WARN_DAYS, 21 days by default). cert-manager normally renews at two thirds of the lifetime, so a certificate this close to expiry usually means a renewal is failing.',
    fix: 'Check the Certificate’s status and its CertificateRequest for errors (kubectl describe certificate -n <namespace> <name>). If the certificate is managed outside cert-manager, renew it before the date shown.',
  },
  CertificateHostnameMismatch: {
    spec: false, guide: false,
    summary: 'The names on the certificate (spec.dnsNames of the cert-manager Certificate) do not include this listener’s hostname, so browsers will report a name mismatch. A wildcard name such as *.example.com covers exactly one label.',
    fix: 'Add the listener hostname to the Certificate’s dnsNames, or change the listener hostname to one the certificate covers.',
  },
  // Findings of the conflict finder (code/conflicts.py). They are produced by this dashboard from the
  // specification's precedence rules, not reported by a controller, so `spec` is false; `href` points at
  // the Request tester instead of a Learn case.
  IdenticalMatch: {
    spec: false,
    summary: 'Two rules attached to the same listener have the same hostname and the same match (path, method, headers and query parameters). The specification picks one: the oldest route, then the alphabetically first namespace/name, and inside one route the first rule. The other rule is never selected for those requests, yet its route can still show Accepted.',
    fix: 'Give one of the rules a different path, method, header or query match, or delete the duplicate. If both are meant to serve the same traffic, keep one rule and list both backends in it.',
    href: '#/tester', linkText: 'Try it in the Request tester',
  },
  ShadowedRule: {
    spec: false,
    summary: 'Every match of this rule is also matched by another rule that takes the request first, so the rule is never selected and its backends receive no traffic. Only cases that can be proved are reported: a broader rule never shadows a narrower one, because the narrower match ranks higher.',
    fix: 'Change the matches of this rule so that they no longer duplicate the winning rules, or delete the rule.',
    href: '#/tester', linkText: 'Try it in the Request tester',
  },
  SharedHostname: {
    spec: false,
    summary: 'Routes from more than one namespace claim the same hostname on one listener. Their rules compete: the most specific match wins, then the oldest route. A route in one team’s namespace can take over or hide another team’s traffic.',
    fix: 'If the sharing is intended, keep the paths of each team distinct and restrict who may attach with allowedRoutes on the listener. Otherwise give each team its own hostname.',
    href: '#/tester', linkText: 'Try it in the Request tester',
  },
  ListenerConflict: {
    spec: true,
    summary: 'Two listeners of one Gateway share a port but are not allowed to: the same protocol and hostname, or protocols that cannot share a port. A controller should mark them Conflicted=True; the finding says what the controller reports.',
    fix: 'Give each listener its own port, or its own hostname. If the controller does not report Conflicted, check which listener it actually serves.',
    href: '#/tester', linkText: 'Open the Request tester',
  },
  ListenerOverlap: {
    spec: false,
    summary: 'Two listeners of one Gateway have the same port and protocol and hostnames that intersect (for example a wildcard and a specific name). The specification allows this: the listener with the most specific hostname takes a request. It is a common cause of surprise when a route attaches to the wrong listener.',
    fix: 'Check that routes use sectionName or hostnames that select the listener you mean, or give the listeners disjoint hostnames.',
    href: '#/tester', linkText: 'Open the Request tester',
  },
  TooManyRoutes: {
    spec: false,
    summary: 'This listener has more attached routes than the dashboard checks for conflicts, so none of its routes were compared with each other.',
    fix: 'Spread the routes across more listeners or Gateways. The Request tester still shows the winner for any single request.',
    href: '#/tester', linkText: 'Open the Request tester',
  },
  'No parent status': {
    spec: false,
    summary: 'No controller has written a status for this route. Its parent Gateway may not exist, or no controller handles that Gateway’s class.',
    fix: 'Check the route’s parentRefs point to an existing Gateway, and that the Gateway’s GatewayClass has a running controller.',
  },
  'Stale status': {
    spec: true,
    summary: 'The status shown was written for an earlier version of the object: the conditions’ observedGeneration is lower than metadata.generation. The conditions may not describe the current configuration.',
    fix: 'Refresh after a few seconds. If it stays, check that the controller is running and reconciling, and that the object’s gatewayClassName or parentRefs still point at something that controller owns.',
  },
};
