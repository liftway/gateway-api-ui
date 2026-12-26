# Gateway API UI - Roadmap

Gateway API UI is a web dashboard for the Kubernetes **Gateway API**
(`gateway.networking.k8s.io`). It makes the object graph visible and answers "why is my route
404/503?":

```
GatewayClass ──▶ Gateway (+ Listeners) ──▶ HTTP/GRPC/TLS/TCP Route ──▶ Backend (Service)
```

This file describes what exists, what we are working on and what we have deliberately left out. It is
a statement of intent, not a promise of dates.

## Goals

- One place to see every Gateway API object across namespaces, and why something is not working: the
  `Accepted`, `Programmed` and `ResolvedRefs` conditions with their reasons.
- Safe by default: read-only, non-root, minimal RBAC, authentication that does not rely on trusting
  the network.
- Two run modes from one image: local (kubeconfig) and in-cluster (ServiceAccount).
- Works with any controller that implements the Gateway API; extra depth for Envoy-based controllers.

## Non-goals

- Replacing `kubectl`, Hubble or Grafana. We link out instead of re-implementing them.
- A general Kubernetes dashboard. The scope is the Gateway API and the objects needed to explain it.
- Becoming a GitOps tool. Write mode exists for quick debugging fixes; changes you want to keep belong
  in your repository.

## Done

### 1.x

- Overview, Gateways, Routes (HTTP/GRPC/TLS/TCP), policies, AI Gateway routes, topology graph,
  detail drawer, command palette, light and dark themes.
- Live backend resolution: Services and EndpointSlices, so "route OK but zero endpoints" is visible.
- Optional Prometheus route metrics (RPS, p95, error rate) and a `/metrics` endpoint with the health
  of your Gateway API objects.
- Server-side pagination and search for 1000+ routes.
- Optional write mode (create, edit, delete) with a form and a YAML editor.
- Helm chart (published to GitHub Pages) and plain manifests.

### 2.0 (security hardening and open-source release)

- JWT authentication (`AUTH_MODE=jwt`) next to the header mode; header mode requires a real identity and
  is protected by a NetworkPolicy by default.
- Separate write authorization (`AUTH_WRITE_GROUPS`), audit log, request limits.
- Cross-site request checks (Fetch Metadata), security response headers, redacted error responses,
  input validation, bounded metrics labels.
- Hash-locked dependencies, digest-pinned base image, signed multi-arch images on GHCR, SBOM and
  provenance, CodeQL, Trivy and gitleaks in CI.
- A redesigned user interface, released together with this version.

### 2.1 (interface, in progress)

- Interactive in-app Gateway API guide.
- Plain-English explanations of condition reasons.
- Official provider logos (Envoy, Cilium, Istio, Contour) and Lucide icon files.
- List filtering by status, sorting and shareable URLs; docked detail panel; topology controls.

### 2.3 (in progress)

- Request tester: given host, path, method, headers, scheme and port, show which listener, route, rule and
  backend answer, and why the others lose (Gateway API v1.7.0 precedence; regular expressions approximate).
- Conflicting and shadowed routes: identical matches, rules that can never be selected, hostnames shared by
  namespaces and overlapping listeners, with both objects linked in Problems, the Routes list and the detail
  panel (cross-checked with the controller's `Conflicted` condition).

### 2.5 (diagnostics bundles)

- Export a namespace or one Gateway with its routes, policies and certificates as a single ZIP, from
  the dashboard (`Download diagnostics`), always without credentials and redacted by default
  (released in 2.5.0).

### 2.6 (per-user namespace visibility)

- Open a bundle without a cluster: start the dashboard with `BUNDLE_FILE=bundle.zip` and it serves the
  views of the export moment — with a hardened reader (size, entry count and zip-bomb limits applied
  before unpacking) and honest "not in this bundle" answers where the export holds no data.
- Per-user namespace visibility (`AUTH_VISIBILITY`): a signed-in user sees only the namespaces they may
  read — decided by the apiserver with SubjectAccessReviews (`access-review`) or by a fixed group map
  (`static`). Objects elsewhere answer `404`, conflict findings name only the visible side (their
  truncation count covers only Gateways the user can see), writes are
  refused before the cluster is touched, and the account menu shows the user their namespace list.
  Audited against cross-tenant disclosure; the proofs live in `tests/test_visibility_leaks.py`,
  `tests/test_visibility_groups.py` and `tests/test_group_lookalike.py`.
  This closes what used to be listed under "left out" as *per-user authorization of reads*: reads now
  follow the user's own rights instead of the ServiceAccount's. Writes still act with the
  ServiceAccount (see *Per-namespace write scoping* below).
- **Watch-based live updates**: one informer per resource (a paged LIST, then a WATCH stream) keeps an
  in-process store fresh; reads no longer poll with LISTs. Falls back to the previous TTL behaviour with
  `CACHE_MODE=ttl`, and to timed lists per resource when the RBAC forbids watching. While the cache
  warms up, read endpoints and the diagnostics export answer `503 warming_up` instead of showing a
  half-empty cluster, and per-user decisions made then fail closed and are retried within seconds;
  a failing informer retries with a growing back-off and keeps serving its last good content.

## Next

- **Debugging depth**: cross-namespace
  `ReferenceGrant` validation ("does this route actually have permission?", which would also let the
  listener certificate view check a certificate in another namespace; it is "Not checked" today); per-object event
  timeline; more "why is this broken?" explanations (the common reasons are covered today).
- **Deep links** to Hubble, Grafana or Kiali for the selected route.
- **ListenerSet support.** ListenerSets (standard channel since Gateway API v1.7) let other teams attach
  listeners to a Gateway. They are detected today (capabilities, read-only RBAC) but have no list, detail
  or topology view, and their listeners are not counted in Gateway health.
- **Provider logos for GKE Gateway and AWS Gateway.** They show a neutral icon until an official asset
  with usable terms is found. Logos for NGINX, Traefik, Kong and HAProxy are shipped (see
  `code/static/vendor/logos/README.md`).
- **Listener-level traffic metrics** for routes without a resolvable backend; today such routes show
  "No traffic data".
- **Browser and assistive-technology verification.** The interface has been tested in Chromium only
  (Firefox and Safari are untested) and has not been tested with a screen reader.
- **Chart as an OCI artifact** on GHCR in addition to the GitHub Pages repository.

## Planned default change (next major)

Two opt-in chart values from 2.x become the default in the next major version, with a migration note
in its release notes (changing them in 2.x would break existing installs):

- `metrics.separatePort=true`: `/metrics` moves off the user-facing port. Scrape configs that use the
  main port must switch to the `metrics` Service port.
- `networkPolicy.strict=true`: header mode trusts only `networkPolicy.from`; installs that rely on
  same-namespace trust must name their proxy there.

## Left out on purpose (for now)

These were considered and consciously deferred; each one is a candidate for a future release.

- **Strict CSP without `'unsafe-eval'`.** The vendored Alpine.js build evaluates template expressions
  with `new Function`, so the default policy needs `'unsafe-eval'`. Moving to the CSP-compatible
  Alpine build (or another framework) removes it; it needs a UI migration. Tracked as the main
  remaining item of the security model.
- **Per-namespace write scoping.** Write mode currently acts with the dashboard's ServiceAccount on
  every namespace its ClusterRole covers. Options: map groups to namespaces, impersonate the user, or
  generate per-namespace Roles. (Per-user authorization of *reads* is done, see the visibility
  entry above.)
- **Multi-cluster.** One instance talks to one cluster (one kubeconfig context or the in-cluster
  config). A cluster switcher or federation is not planned until single-cluster use is solid.
- **Built-in OIDC login.** The app verifies tokens but does not run a login flow; that stays with your
  gateway or oauth2-proxy.
- **Event timeline and ReferenceGrant checks** (see "Next").

## Architecture in one picture

```
 Kubernetes API ──▶ gateway-api-ui (FastAPI)  ◀── browser (single-page app)
  Gateway API CRDs   • kubeconfig or ServiceAccount
  Services, EPSlices • normalises objects into views and a graph
  policy CRDs        • same-origin JSON API at /api/*
                     • auth: none | trusted-proxy headers | verified JWT
```

- **Backend**: Python, FastAPI, the official Kubernetes client. Watch-mode informers keep an in-process
  store fresh (TTL-cached LISTs remain available via `CACHE_MODE=ttl`). Tolerates missing CRDs.
- **Frontend**: static single-page app (Alpine.js, Lucide icon files, handwritten CSS), no build step.
- **Packaging**: one non-root image (`ghcr.io/liftway/gateway-api-ui`), Helm chart and plain manifests.
