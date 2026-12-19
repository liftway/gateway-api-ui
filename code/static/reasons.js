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
  'No parent status': {
    spec: false,
    summary: 'No controller has written a status for this route. Its parent Gateway may not exist, or no controller handles that Gateway’s class.',
    fix: 'Check the route’s parentRefs point to an existing Gateway, and that the Gateway’s GatewayClass has a running controller.',
  },
};
