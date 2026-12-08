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
    summary: 'None of the route’s hostnames match the hostname of the listener it tries to attach to.',
    fix: 'Add a hostname to the route that the listener accepts (or change the listener hostname), or attach to a different listener.',
  },
  NoMatchingParent: {
    spec: true,
    summary: 'The route’s parentRef does not match any listener on the Gateway, for example a wrong sectionName or port.',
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
    summary: 'A certificate reference on a listener is invalid: the Secret may not exist, may not be a TLS Secret, or may live in another namespace without a ReferenceGrant.',
    fix: 'Create the TLS Secret (or fix its name and namespace in certificateRefs); for another namespace add a ReferenceGrant.',
  },
  InvalidKind: {
    spec: true,
    summary: 'A reference points to a group or kind that this controller does not support for that field.',
    fix: 'Use a supported kind in the reference, for example Service for a backendRef.',
  },
  UnsupportedValue: {
    spec: true,
    summary: 'A field is set to a value that the controller does not support.',
    fix: 'Read the condition message to see which field, then use a supported value or another controller.',
  },
  Pending: {
    spec: true,
    summary: 'The controller has not processed this resource yet, so the condition is not evaluated.',
    fix: 'Wait a moment. If it stays Pending, check that the GatewayClass names a controller that is installed and running.',
  },
  Invalid: {
    spec: true,
    summary: 'The resource, usually a listener, has an invalid configuration and cannot be programmed.',
    fix: 'Look at the other conditions on the same listener (for example ResolvedRefs) for the cause and fix that first.',
  },
  'No parent status': {
    spec: false,
    summary: 'No controller has written a status for this route. Its parent Gateway may not exist, or no controller handles that Gateway’s class.',
    fix: 'Check the route’s parentRefs point to an existing Gateway, and that the Gateway’s GatewayClass has a running controller.',
  },
};
