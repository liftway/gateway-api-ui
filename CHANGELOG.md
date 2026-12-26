# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## Unreleased

### Added

- Open a diagnostics bundle without a cluster: start the dashboard with
  `BUNDLE_FILE=/path/to/bundle.zip` (or `make open-bundle FILE=…` from a checkout) and it serves the
  views of the export moment — the same picture the person who exported it saw. A banner names the
  scope, export time, dashboard version and redaction state; Prometheus panels, write and export
  controls stay off. What the export does not hold (Service details, live metrics, current ages)
  says "not in this bundle" instead of showing an empty cluster.
- A hardened reader for bundle files: file size, entry count, per-entry and total unpacked size and
  the compression ratio are checked before anything is unpacked; only entries of the export layout
  are accepted (no path parts, duplicates, encryption or links), and YAML is parsed without anchors
  and aliases. A rejected file stops the start with one sentence and exit code 1; objects of unknown
  kinds are skipped and counted. Bundle mode never builds a Kubernetes client, refuses to start
  together with `WRITE_ENABLED`, and answers export requests with `400 bundle_read_only`.
- Per-user namespace visibility (`AUTH_VISIBILITY`, issue #23). `access-review` asks the apiserver with
  SubjectAccessReviews which namespaces the signed-in user may list; `static` follows a fixed group map.
  Both need `AUTH_ENABLED=true` and `AUTH_MODE=jwt`. Limited users see only their namespaces: other
  objects answer `404`, conflict findings name only the visible side, a hidden Gateway that a visible
  route attaches to appears reduced in the topology, Prometheus panels and the request tester cover only
  the user's namespaces (the tester says so), and writes into hidden namespaces
  are refused with `403` before the cluster is touched (fresh review of the real verb per request).
  `/api/me` reports `visibilityMode` and `visibleNamespaces`, and the account menu shows them. `/metrics`
  still counts the whole cluster. The chart value `auth.visibility` renders the needed
  `subjectaccessreviews` `create` rule only in `access-review` mode.
- A fake-cluster benchmark harness under `benchmarks/`: it measures the time and memory of every API
  route against a cluster of 300 namespaces, 200 Gateways, 5,000 routes with 3 rules each, 5,000
  Services and 2,000 policies, first call and cached call, and with ten concurrent browsers rotating
  50 limited users in every visibility mode. Run it with `python benchmarks/bench_api.py`.
- Watch-mode cache (default): one informer per resource keeps the objects fresh with a paged LIST
  followed by a WATCH stream, and reads are answered from an in-process store. The apiserver sees
  one open watch per resource instead of a LIST per page load. Watches that fall behind are repaired
  with a fresh list; failures retry with a bounded back-off and the store keeps its last good content.
  The page says since when it shows the last known state (`staleSince` in the API). When the cluster
  takes a read right away, the objects of that kind disappear at once.
  Until the required resources have had their first answer, read endpoints answer `503 warming_up`
  with a `Retry-After` header, and `/readyz` gates the chart's readiness probe. `/api/context` shows
  the per-informer state and `gateway_api_ui_informer_*` metrics report synced state, object counts,
  watch restarts and the last sync.
- `CACHE_MODE` (`config.cacheMode` in the chart): `watch` (default) or `ttl` — the previous
  LIST-plus-TTL behaviour, unchanged. Any other value stops the app from starting.
- `/api/context` names how listings are served as `cacheMode` (`watch`, `ttl`, or `bundle` when a
  diagnostics bundle is open).

### Changed

- The chart's readiness probe uses `/readyz` (503 while the cache is warming) instead of `/healthz`;
  `/readyz` needs no authentication, like `/healthz`.
- The per-user visibility decision is computed once per request instead of once per object ask. On a
  large cluster a single graph request asked for the same user's decision thousands of times (once
  per `backendRef`); every ask re-mapped the token claims and re-took the resolver lock.
- One cache expiry of the conflicts analysis is analysed once and shared with the concurrent
  requests that hit it, instead of every waiting browser repeating the whole cluster analysis.
- The command-palette index (`/api/index`) builds its route entries from the slim route summary
  instead of the full route view; it needs only kind, name, namespace and health.
- Diagnostics exports carry less server bookkeeping: `metadata.uid`, `metadata.resourceVersion`,
  `metadata.finalizers` and the `uid` of an `ownerReferences` entry (the owner's apiVersion, kind and
  name stay) are removed from redacted and unredacted exports alike, and the manifest counts the
  removals. A bundle holds nothing the dashboard does not show.

### Fixed

- A decision on which namespaces a user may see, made while the cache was still warming up, read the
  empty store as a definitive answer and was cached as a complete "no namespaces" for a whole cache
  window: whoever signed in during warm-up saw nothing for up to a minute even after the data
  arrived. A decision without a first answer is now cached as incomplete and retried within seconds
  (issue #20).
- While an informer re-listed its resource (after a watch fell behind, or on its periodic repair),
  reads answered `503 warming_up` although the store still held the resource's last good content.
  A resource keeps its served state across a re-list; only a resource with no answer yet, or one
  that is gone, reads as warming (issue #20).
- A watch stream that kept breaking retried with the same short pause every time, because each new
  stream reset the failure count. The back-off now grows per failed cycle up to its one-minute
  ceiling and starts again only when a cycle has lived longer than that (issue #20).
- In poll fallback a read made right after a write could return the state from before the write for
  one cache TTL, because the list after a write was served from the apiserver's watch cache and the
  "read exactly once" flag was never consumed. Poll reads now read exactly after a write, like the
  other modes (issue #20).
- `GET /api/diagnostics?namespace=…` or `?gateway=…` exported a bundle that silently lacked objects
  while the cache was warming up. The export form now answers `503 warming_up` like the data routes;
  the plain form, which only reports, stays up (issue #20).
- A `Subscription` taken beyond the internal limit was returned live but was never told anything, so
  a consumer would have waited forever; it now comes back closed, and `pop()` answers an empty
  signal at once.
- A redacted export keeps the label key `kubernetes.io/metadata.name` whole. The redactor kept the
  domain `kubernetes.io` but then replaced `metadata.name` behind the slash with a host placeholder,
  which broke label selectors and namespace allow-lists in the exported objects.

### Security

- The allow-list and the write groups (`AUTH_ALLOWED_GROUPS`, `AUTH_WRITE_GROUPS`) matched group names
  after a full Unicode case fold, so a token group spelled with a look-alike character (the Kelvin sign
  U+212A for a plain `k`) counted as the configured group. Only a user who can choose the name of a group
  in the identity provider could use this, and only with `AUTH_MODE=jwt`. Names now match without regard
  to the case of ASCII letters only. A configured name with other letters, for example Cyrillic, must now
  be written in the case the token carries.

## 2.5.0 - 2026-12-25

### Added

- Diagnostics bundles: **Download diagnostics** on the Gateways view (one namespace) and in the
  details of a Gateway saves the objects in scope as one ZIP, for someone who cannot see the cluster.
  Credentials are always removed; hostnames, addresses and namespaces are redacted unless you turn
  that off. The API is `GET /api/diagnostics?namespace=…` or `?gateway=namespace/name`.

### Changed

- Applies and deletes give up on the apiserver after 15 seconds. Because the change may still
  have taken effect, the answer then says the result is unknown and to check the object,
  instead of reporting a failure; the audit line records `unknown:timeout`. A dry run that
  times out keeps a plain failure answer, since it cannot change anything.
- Escape in the auto-refresh and the account menu now returns the focus to the menu button
  instead of dropping it on the page body.
- The Helm chart has a values schema: `helm install`, `upgrade` and `lint` refuse unknown keys and
  wrong types and name the key. **Before you upgrade**, run `helm template` with your values: a key
  that did nothing until now is an error.

### Changed

- An apply or a delete ends after 15 seconds without an answer of the Kubernetes API. The dashboard
  then says that the object may have been changed and that you should look at it; the audit log says
  `unknown:timeout`.

### Fixed

- A read of the Kubernetes API really ends after 30 seconds: it was repeated up to three times.
- Related objects and the topology do not take a parent of another API group for a Gateway, as the
  request tester and the conflict finder already did.
- Escape in the refresh and account menus returns the focus to the button.

## 2.4.1 - 2026-12-25

Fixes found by a check of 2.4.0. The API is the same.

### Security

- The route form of the editor quotes every value it writes. A route with a line break in a hostname, a path
  or a header could add its own fields, or a second object, to the YAML that a person with write access then
  applied from the form.
- The chart refuses `networkPolicy.allowSameNamespace=false` with an empty `networkPolicy.from`. Kubernetes
  reads such a policy as "admit every source", the opposite of what was asked. **If you use this
  combination, `helm upgrade` now stops with a message**: name the pods that may reach the dashboard in
  `networkPolicy.from`, or remove the setting.
- With write mode on, the ClusterRole no longer has the `patch` verb, which the dashboard never used.
- A line break in the path of a refused cross-site request can no longer forge a line of the log.
- A delete of an unsupported kind leaves an audit line, as an apply of one does.

### Fixed

- A token whose algorithm does not match its key is answered with 401. It was a 500.
- One object with `spec`, `metadata` or a list set to `null` no longer breaks the pages and the API.
- Reads of the Kubernetes API end after 30 seconds. One request without an answer blocked everyone who
  waited for the same list.
- The request tester and the conflict finder skip a route whose parent is a `Gateway` of another API group.
- A listener that names the same Secret twice no longer makes Prometheus reject all metrics of the
  dashboard.
- Keyboard and screen reader: the closed menu on a phone is out of the tab order; the menu and the namespace
  filter give the focus back when they close; the highlighted result of a search is announced; the "Updated"
  text is not announced every second; the "Access denied" page takes the focus.
- A long gateway or route name no longer makes the page wider than the screen; the sort buttons and the
  access badge are at least 24px high.

## 2.4.0 - 2026-12-24

An interface release: the look of the Liftway console 0.7 in both themes. No breaking changes and no
configuration changes; the API is the same.

### Changed

- New look, the same as the Liftway console 0.7: a grey sidebar next to a white work area, one-line page
  headings, a single strip of numbers on the Overview, sections and tables divided by thin lines instead
  of cards, softer borders, 14px text and the console's palette in both themes. Nothing else changes:
  every page, link, keyboard shortcut and API answer works as before.
- Search and the cluster status moved from the sidebar to the top bar. The context name and the
  Kubernetes version are in the pop-up of the access badge ("Read-only" or "Write").

### Fixed

- On a phone the result of the request tester no longer makes the page wider than the screen.

## 2.3.0 - 2026-12-19

A request tester, a conflict finder for routes and listeners, a Diagnostics view that tells "not allowed"
from "nothing there", listener certificate expiry from cert-manager (without reading Secrets), stale status
detection, a richer audit line and more chart controls. No breaking changes and no configuration is
required: the stricter chart settings (`networkPolicy.strict`, `metrics.separatePort`) are opt-in. With your
own ClusterRole, add the read rule for `certificates.cert-manager.io` to see certificate expiry (see Added).

### Added

- `AUTH_JWT_JWKS_CA_FILE` (chart value `auth.jwt.jwksCaFile`): PEM CA bundle used to verify an identity
  provider behind a private CA. The app refuses to start if the file is missing or not a CA bundle.
  Verification stays mandatory and cannot be disabled.
- Chart: `image.digest` pins the image as `repository@digest` (the tag is then ignored); a malformed
  digest fails the render.
- Chart: `podDisruptionBudget.*` renders a PodDisruptionBudget (off by default).
- Chart: `topologySpreadConstraints` and `priorityClassName` for the pod spec.
- Chart: `metrics.prometheusRule.*` renders a PrometheusRule with alerts for a failing scrape and for
  Gateways or routes in error (off by default).
- The audit line now also records `time` (UTC), `subject` (the token's `sub` in jwt mode, null in headers
  mode), `groups`, `client` (the connection's peer address and the unverified `X-Forwarded-For` entries)
  and `requestId`. Existing keys are unchanged.
- `X-Request-Id`: accepted when it is a short safe token, generated otherwise, returned on every
  response and used in the audit line and in related server log lines.
- Stale status: an object whose conditions have an `observedGeneration` lower than `metadata.generation`
  is no longer shown as healthy. An `ok` becomes `unknown` with a "Stale status" reason (a Learn case
  and explanation are included); `error` and `warn` keep their level. A route whose `parentRefs` include
  a Gateway that never reported is `unknown` too and the Problems list names it. The detail panel
  shows both next to the conditions. The API adds
  `generation`, `observedGeneration`, `stale` (all list and object views) and `unreportedParents`
  (routes). Existing fields are unchanged. The Troubleshooting guide now has 23 cases.
- Request tester (`#/tester`, sidebar and `g` then `q`): a form for host, path and query, method, scheme,
  optional port and headers that shows which listener, route, rule and backend would answer the request,
  hop by hop, and why every other listener and route lost. It follows the Gateway API v1.7.0 text for
  hostname wildcards, `allowedRoutes` and rule precedence (HTTPRoute and GRPCRoute). The result carries the
  winner's backends (weights, ready endpoints), filters and the policies that target it. The request is in the
  URL, so it can be shared. Nothing is sent to any gateway. Regular expressions are evaluated with Python's
  `re` in a bounded child process and marked approximate.
- `GET /api/trace?host=&path=&method=&scheme=&port=&header=Name:Value`, with the same authentication and
  validation as the other endpoints (limits are in the README).
- Additive fields: `allowedKinds` on Gateway listeners and `name` and `matchSpecs` (structured matches) on
  route rules.
- Conflicting and shadowed routes: identical matches (the specification's tie-break names the winner), rules
  that can never be selected, hostnames claimed by routes of different namespaces, and overlapping or
  conflicting listeners of one Gateway cross-checked with the controller's `Conflicted` condition. Shown in
  Problems as warnings (with their own explanations), as a badge on the Routes list, and as a Conflicts block
  in the route and Gateway detail panel that links the other object and opens the Request tester with a
  request that demonstrates it. Listener overlaps the specification allows (wildcard versus exact hostname) are `info` findings in `/api/conflicts` only, not problems. A listener with more than 2,000 attached routes is not checked and says so.
- `GET /api/conflicts?namespace=&type=` (same authentication and validation as the other endpoints). The
  findings are also in `/api/overview` (`problems`, `conflicts`), a `conflicts` count on `/api/routes` items
  and `conflicts` in `/api/object` for routes and Gateways.
- Diagnostics view (`#/diagnostics`, `g` then `d`) and `GET /api/diagnostics`: for each resource the
  dashboard lists, whether the CRD is installed and the served version, whether LIST is allowed, the last
  success and the last error class (class and HTTP status only, never an error body). For a resource the
  ServiceAccount cannot read it prints the missing ClusterRole rule, ready to paste, built from the
  chart's ClusterRole. Open to anyone who may use the dashboard, like the other reads.
- Views whose data is incomplete carry `incomplete: [...]` and show a banner naming what could not be read,
  with a link to Diagnostics. A forbidden or failing LIST no longer looks like "no routes" or "zero
  endpoints".
- Metrics `gatewayapi_resource_readable{resource}` and `gatewayapi_list_failures_total{resource,class}`.
- Listener certificates: for every HTTPS and TLS (Terminate) listener the detail panel shows the
  certificate behind each `certificateRef`: names covered, issuer, `notAfter` and days left, the Ready
  condition, and whether the names cover the listener hostname (a wildcard covers one label). The Gateways
  list has a Certificate column with the nearest expiry (on screens 1600 px wide and up). It reads
  cert-manager `Certificate` objects (an optional CRD) and joins them to the listener's Secret by
  namespace and name; the dashboard still does not read Secrets, because RBAC cannot limit a Secret `get`
  to `tls.crt`. Without cert-manager, with no Certificate for the Secret, without permission, or for a
  cross-namespace reference (ReferenceGrants are not checked yet) the view says the expiry is unknown and
  why.
- Problems: an expired or not Ready listener certificate is an error; one that expires within
  `CERT_EXPIRY_WARN_DAYS` or does not cover the listener hostname is a warning. They appear under the
  Gateway in the Overview, with a plain-English explanation. The Gateway's own health is unchanged.
- Setting `CERT_EXPIRY_WARN_DAYS` (chart `config.certExpiryWarnDays`, default 21, whole days 1 to 3650; an
  invalid value stops the app from starting).
- Metric `gatewayapi_listener_certificate_expiry_seconds{namespace,gateway,listener,secret}`: seconds until
  `notAfter`, negative when expired, only for certificates that were found.
- RBAC: the chart ClusterRole and `deploy/rbac.yaml` gain `get`, `list` and `watch` on
  `certificates.cert-manager.io`, and nothing else. Diagnostics lists Certificate and prints the rule when it
  is forbidden. With your own ClusterRole, add that rule; without it the certificate state is "Not allowed".

### Changed

- The sidebar brand mark and the favicon use the new Liftway logo. The README screenshots show it.
- Read LISTs (gateway and policy objects, namespaces, Services, EndpointSlices) are served from the
  apiserver watch cache (`resourceVersion=0`) instead of a quorum read from etcd, which is cheaper on
  large clusters. Shown data can trail the cluster by a moment in addition to `CACHE_TTL_SECONDS`.
  Writes and the read before a replace are unchanged, and for 10 seconds after a write made through
  the dashboard or a requested refresh the reads are exact, so a change is visible at once.
- Topology and the Related tab tell "Service not found" (an error on the route) from "Services could not
  be listed" (unknown); the same for EndpointSlices. A backend whose Service is not in the listed
  namespace filter is no longer called missing. A backend with a Service that is not found is now `error`
  in the graph (it was `unknown`), as it already was in Related.
- `GET /api/object` answers "object not found; <kind> objects could not be listed" with `incomplete`
  when the kind could not be read, instead of a plain "object not found".
- In an empty state caused by data that could not be read ("Nothing could be shown", and the same in
  Topology) the button is now "Open Diagnostics" instead of "Read the guide".
- Runtime dependency `fastapi` 0.165.2 → 0.168.3.

### Fixed

- Negative-polarity conditions (`Conflicted`, `Detached`, `OverlappingTLSConfig` on Gateways and listeners,
  `PartiallyInvalid` on routes) were read with the wrong sign: the healthy `Conflicted=False` showed as a
  warning and `Conflicted=True` was not flagged. `True` is now the problem and `False` is healthy.

### Security

- A start-up warning is logged in `AUTH_MODE=jwt` when `AUTH_JWT_AUDIENCE` is empty, because any token
  of the issuer is then accepted, including tokens issued to other applications.
- `/api/me` no longer returns `allowedGroups` to callers who are not signed in.
- Chart: `networkPolicy.strict=true` (opt-in) makes header mode trust only `networkPolicy.from`: the
  same-namespace peer is dropped, and the render fails when `networkPolicy.from` is empty or the policy
  is disabled. The default is unchanged and becomes the default in the next major version.
- `METRICS_PORT` and chart `metrics.separatePort` / `metrics.port` (opt-in) serve `/metrics` and
  `/healthz` on a second port that the HTTPRoute and Ingress never reference; the main port then
  answers `404` for `/metrics`. The ServiceMonitor and NetworkPolicy follow the port. The default is
  unchanged and becomes the default in the next major version.
- `helm install` notes warn while header mode trusts the whole namespace, and while `/metrics` is on
  the public port behind a route or Ingress.

## 2.2.0 - 2026-12-08

Official logos for four more gateway controllers, and a single release workflow. No breaking changes
and no configuration changes.

### Added

- Official provider logos for Traefik, NGINX (and NGINX Gateway Fabric), Kong and HAProxy, unmodified,
  with their sources, hashes and trademark pages in `code/static/vendor/logos/README.md` and
  `THIRD_PARTY_NOTICES.md`. Kong's separate dark-background mark is used in the dark theme. GKE Gateway
  and AWS Gateway still show the neutral icon.

### Changed

- Releasing is now a single workflow (`release.yml`). Merging a version bump to `main` builds and
  signs the image on GHCR, verifies it, creates the annotated tag `v<version>` and the GitHub Release
  (notes from this file), and only then publishes the Helm chart, so the published chart can no longer
  point at an image that does not exist. Pushing a tag by hand no longer releases anything.
  `release-image.yml` and `release-chart.yaml` are gone. Pull requests that change the chart version are
  checked by a release guard (`scripts/release_tools.py`).

## 2.1.0 - 2026-12-08

An interface release: an interactive Gateway API guide inside the UI, real icon and logo assets,
a reworked user experience, and server-side filtering for the lists. No breaking changes and no
configuration changes; the API additions are additive.

### Added

- Gateway API guide at `#/learn`: six interactive topics (Request flow, Objects and roles, Choosing,
  Traffic splitting, Capabilities, Troubleshooting) on sample data. Written against Gateway API
  v1.7.0 and Envoy Gateway v1.10. Cases link from the Problems list and the detail panel
  (`#/learn/troubleshooting/<reason>`).
- Plain-English explanations of condition reasons, shown on demand in Problems and in the detail
  panel.
- Status filter chips with counts, sortable columns, an Age column and filter and sort state in
  the URL for every list.
- Keyboard shortcuts dialog (`?`) and `g` chords for navigation.
- Per-listener conditions in the Gateway detail panel.
- Topology: "Only problems", gateway filter, zoom and fit, legend and path highlight.
- Write mode: Validate (apiserver dry run) in the editor; the delete confirmation lists what refers
  to the object.
- Provider status in the Overview Providers panel when the backend reports it.
- Official provider logos (Envoy, Cilium, Istio, Contour) and Lucide icon files, with sources
  recorded in `THIRD_PARTY_NOTICES.md`. Geist fonts.
- `GET /api/routes`, `/api/gateways`, `/api/gatewayclasses` and `/api/policies` accept `status`
  (repeatable or comma-separated `error|warn|unknown|ok`), `sort` (`name|namespace|status|age`) and `order`,
  and return `counts` (`all`, `error`, `warn`, `unknown`, `ok`, computed before the status filter) and
  `total`. Gateways, gateway classes and policies also accept `q`, and optionally `limit`/`offset`
  (default: everything). Every item has `createdAt`. All of it runs on the cached lists.

### Changed

- Detail view is a docked, non-modal side panel on wide screens; a sheet with a focus trap on
  narrow ones.
- The header has one control style, a labelled Auto-refresh control and an "Updated" label.
- Providers moved from the sidebar to the Overview; the sidebar health bar was removed.
- Route metrics use µs, ms and s and show "No traffic data" for routes without series.
- Icons are drawn from SVG files with a CSS mask. The runtime icon script (`lucide.min.js`) and
  CSS-drawn glyphs were removed, as were the hand-made provider logos.

### Fixed

- `/api/providers`: a provider's `health` is now the worst of its classes and gateways (error, warn,
  unknown, ok); it is `ok` only if something is `ok` and nothing is worse, and `unknown` when all members
  are unknown (it used to report `ok`). Providers gain `counts` (`error`, `warn`, `unknown`, `ok`) over
  their gateways.
- The keyboard shortcuts dialog lists `g` then `c` (Gateway Classes), which already worked.

## 2.0.0 - 2026-12-08

The first release under the `liftway` GitHub organisation, and a security hardening release. It
contains breaking changes; read "Breaking changes and migration" before upgrading.

### Security

- **New: JWT authentication (`AUTH_MODE=jwt`).** The app verifies a bearer token itself: signature
  against a JWKS fetched over HTTPS (cached, with a timeout), `exp`, issuer, optional audience.
  Only asymmetric algorithms are accepted (RS256/384/512, ES256/384/512, optionally PS*); `none` and
  `HS*` never are. A JWKS outage fails closed (`503`). Works with Envoy Gateway `forwardAccessToken`
  and oauth2-proxy. Groups, user name and e-mail come from configurable claims.
- **Header mode now requires a real identity.** A request counts as authenticated only if a user name,
  username or e-mail header is non-empty; a groups header alone no longer authenticates. A startup
  warning explains that header mode is only safe when nothing but the trusted proxy can reach the pod.
- **Read and write authorization are separate.** `AUTH_WRITE_GROUPS` gates `POST /api/apply` and
  `DELETE /api/object`; an empty list denies all writes. `WRITE_ENABLED=true` without authentication
  is ignored (with a warning) unless `WRITE_ALLOW_UNAUTHENTICATED=true`. `/api/context` reports the
  effective write state; `/api/me` gained `canWrite` (and `authMode`).
- **Audit log.** Every write attempt is logged as one structured INFO line on
  `gateway-api-ui.audit` (actor, verb, kind, namespace, name, result); manifests are never logged.
- **Apply limits.** Manifests are limited to 256 KiB and 20 documents; YAML aliases are rejected;
  every document must be a mapping with a valid `kind` and name.
- **CSRF.** Every mutating request, including `POST /api/refresh`, is rejected when `Sec-Fetch-Site` is
  neither `same-origin` nor `none`, and the Origin/Referer host check also rejects opaque origins.
  `TRUSTED_ORIGINS` accepts full origins or bare hosts.
- **Security response headers** on every response: Content-Security-Policy (overridable with
  `CONTENT_SECURITY_POLICY`), `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy`,
  `Cross-Origin-Opener-Policy`, `Permissions-Policy`, and `Cache-Control: no-store` on `/api/*`.
  The CSP needs `'unsafe-eval'` for the vendored Alpine.js (known limitation, see the roadmap).
- **No information leaks in errors.** Responses carry a short message and a stable `code`; exception
  text, kubeconfig errors, Prometheus errors and the caller's group list are no longer returned.
  `/api/metrics/check` strips credentials from the Prometheus URL. Apply and delete failures return
  only the apiserver's `reason` and `message`.
- **Bounded metric labels.** The request-path label is the matched route template, or `other`;
  unknown HTTP methods are bucketed too.
- **Input validation.** `kind`, `name` and `namespace` on every endpoint that takes them are checked
  against Kubernetes naming rules (`400` otherwise).
- **Prometheus client.** Only `http://` and `https://` URLs; TLS verification can no longer silently
  fall back to "off". New `PROMETHEUS_CA_FILE` and `PROMETHEUS_BEARER_TOKEN_FILE`.
- **Smaller items.** `/api/docs` and `/api/openapi.json` are off unless `API_DOCS_ENABLED=true`;
  `POST /api/refresh` invalidates the cache at most once per second; the raw object view drops the
  `kubectl.kubernetes.io/last-applied-configuration` annotation as well as `managedFields`.
- **Dependencies.** FastAPI and Starlette moved to current releases (the previous Starlette had 14
  known vulnerabilities, including file-serving ones). Requirements are pinned with hashes
  (`code/requirements.in` compiled with `uv pip compile --generate-hashes`), the image installs with
  `--require-hashes`, and the base image is pinned by digest.

### Added

- `GET /api/capabilities`: served version and channel of each known kind, and each GatewayClass's
  supported features. The chart and `deploy/rbac.yaml` gain read-only access to `backendtlspolicies`
  (ReferenceGrant already shared the Gateway API rule, including its write verbs when write mode is on).
- `/api/capabilities` also reports the installed Gateway API `bundle` (version and channel from the CRD
  annotations), `upstreamRelease`, per-kind `servedVersions` and `installedChannel`, and ListenerSet.
  The chart and `deploy/rbac.yaml` allow `get` on the named CRDs only (no listing) and read-only access to
  `listenersets`; ListenerSets are detected but not yet displayed (see the roadmap).
- `POST /api/apply?dryRun=true` (server-side dry run, same authorization and limits, audit verb suffix
  `(dry-run)`); apply responses carry `dryRun`.
- `/api/object` returns the rolled-up `health` (and `listenerConditions` for Gateways).
- `ALLOWED_HOSTS` / `config.allowedHosts` and regression tests for malformed `Host` headers.
- Health roll-up: `Unknown` or missing conditions are `unknown`, never `ok`; the overview lists unknown
  items and GatewayClasses and names failing listeners.
- Helm values `auth.mode`, `auth.jwt.*`, `auth.writeGroups`, `write.allowUnauthenticated`,
  `networkPolicy.acknowledgeHeaderModeRisk`, `config.apiDocsEnabled`, `config.contentSecurityPolicy`,
  `config.trustedOrigins`, `prometheus.caFile`, `prometheus.bearerTokenFile`, `extraVolumes`,
  `extraVolumeMounts`.
- A pytest suite (authentication, authorization, CSRF, headers, validation, error redaction, metrics
  labels, chart rendering) and ruff configuration.
- Community files: contributing guide, security policy, code of conduct, issue and pull request
  templates, Dependabot configuration, third-party notices.
- CI: lint, tests, chart matrix, pip-audit, gitleaks, Trivy (filesystem and image), CodeQL; image
  releases to GHCR with SBOM, provenance and a keyless cosign signature.

### Fixed

- TLSRoute, TCPRoute and UDPRoute are probed at `v1` first (they graduated to the standard channel in
  Gateway API v1.7); clusters on v1.7 serve no `v1alpha2` for them, so they were previously invisible.

### Changed

- The container image moved to `ghcr.io/liftway/gateway-api-ui`; the chart's `appVersion` is now a real
  version (`2.0.0`) instead of `latest`, and the image tag defaults to it. Plain manifests in `deploy/`
  use the same image and no longer use `:latest`.
- The dev server (`make dev`, `make run`) binds to `127.0.0.1` instead of `0.0.0.0`.
- The image is built in two stages and ships without `pip`, `setuptools` and `wheel` (the app installs
  nothing at runtime, and pip's vendored `urllib3`/`msgpack` triggered scanner findings); the runtime
  stage runs `apt-get upgrade` so OS security fixes newer than the pinned base digest are included.
- Python 3.13 base image (`python:3.13-slim-trixie`).
- `uvicorn[standard]` is replaced by plain `uvicorn` (fewer dependencies in the image).

### Breaking changes and migration

1. **Image location.** Docker Hub is no longer used. Replace `wacken/gateway-api-ui` with
   `ghcr.io/liftway/gateway-api-ui` (tag `2.0.0`). With the chart this is the new default; if you set
   `image.repository` yourself, change it. Releases up to 1.1.0 stay on Docker Hub.
2. **Helm repository.** The chart is published at `https://liftway.github.io/gateway-api-ui`:
   `helm repo add gateway-api-ui https://liftway.github.io/gateway-api-ui` (the old URL under the
   previous account stops receiving releases).
3. **Write mode needs authorization.** `write.enabled=true` now fails at render time unless
   `auth.enabled=true` (or `write.allowUnauthenticated=true`), and writes are denied until
   `auth.writeGroups` lists at least one group. Set `auth.enabled=true` and `auth.writeGroups`, or for a
   local kubeconfig run `WRITE_ALLOW_UNAUTHENTICATED=true`. The UI keeps working: `/api/context` still
   reports `writeEnabled`, which now means "write mode is in force".
4. **Header mode and the NetworkPolicy.** With `auth.enabled=true` and `auth.mode=headers` the chart now
   renders a NetworkPolicy by default, restricting ingress to the release namespace plus
   `networkPolicy.from`. Add the namespace of your gateway's proxy pods (and Prometheus if it scrapes
   the pod directly) to `networkPolicy.from`, or the dashboard becomes unreachable. To opt out, set
   `networkPolicy.enabled=false` **and** `networkPolicy.acknowledgeHeaderModeRisk=true`. Better: switch
   to `auth.mode=jwt`, which does not need network isolation.
5. **Authentication semantics in header mode.** A request with only a groups header is now
   unauthenticated (`401`). Make sure your proxy also forwards a user, username or e-mail header.
6. **API documentation endpoints are off.** Set `config.apiDocsEnabled=true` (and a CSP that allows the
   CDN) if you relied on `/api/docs`.
7. **Error bodies changed.** Errors keep a `detail` string and now include a `code`. Clients that parsed
   exception text from `detail` or the old `groups` field of a `403` must be updated.
8. **Security headers.** A strict Content-Security-Policy is sent on every response. Until the redesigned
   UI (which removes the inline script and the Google Fonts link) is deployed, the old UI's inline script
   and web font are blocked; set `config.contentSecurityPolicy` to relax the policy for the old UI.

### Migration note

Earlier releases were published under the maintainer's personal account (image `wacken/gateway-api-ui`
on Docker Hub, Helm repository `wacken89.github.io/gateway-api-ui`). Those locations are not updated
after 1.1.0.

## v1.1.0

The dashboard grows an optional **write mode** and **Prometheus route metrics**, scales to
1000+ routes, and gets a round of security hardening. Everything new is opt-in and off by
default — a plain `helm upgrade` with no value changes behaves exactly like v1.0.0.

### Added
- **Write mode** (`write.enabled` / `WRITE_ENABLED=true`) — create, edit and delete Gateway API
  objects from the UI via a guided form or raw YAML (`POST /api/apply`, `DELETE /api/object`),
  gated by RBAC and the existing auth. A **New** button and per-object **Edit** / **Delete**
  appear in the drawer only when enabled.
- **Multi-rule route form** — handles HTTPRoutes with multiple rules, each with its own path,
  backends, **URLRewrite** (replace-prefix), **set request headers** and **timeouts**. Also
  covers GRPCRoute, TLSRoute and TCPRoute, with searchable gateway / listener / service pickers.
  Objects the form can't model still open as YAML.
- **Prometheus route metrics** (`prometheus.url` / `PROMETHEUS_URL`) — RPS / p95 latency /
  error-rate + sparkline on route cards, and a **Metrics tab** in the drawer with full
  time-series charts (selectable 15m–6h window). Queries are templated to fit any metrics
  pipeline and scoped to only the routes on screen, so neither the browser nor Prometheus is
  hit with everything at once. `/api/metrics/check` reports reachability for troubleshooting.
- **Scales to 1000+ routes** — the Routes view is server-paginated (slim payloads, infinite
  scroll) with server-side search; full per-rule detail loads lazily in the drawer.
- **`NetworkPolicy`** (`networkPolicy.enabled`, off by default) — restricts direct Service access
  to the same namespace plus explicit peers you list (your gateway's Envoy proxy, Prometheus),
  so identity headers can't be forged by bypassing the gateway.

### Changed
- ClusterRole/ClusterRoleBinding are now named `<release>` instead of `<release>-readonly` (the
  same object now carries write verbs when `write.enabled=true`). **Upgrade note:** this leaves
  the old `-readonly`-suffixed ClusterRole/Binding orphaned in the cluster — Helm no longer
  manages them; delete them manually once you've confirmed the new ones are in place.

### Fixed (hardening)
- Route-metrics query params (`namespace`, `name`, `keys`) are now strictly validated —
  previously crafted values could break out of the PromQL label selector.
- Write endpoints (`/api/apply`, `DELETE /api/object`) now reject cross-origin requests
  (Origin/Referer vs Host check) as defense-in-depth alongside the existing JSON-only,
  no-CORS posture.
- The apiserver cache no longer stampedes on TTL expiry: concurrent refreshes of the same key
  now collapse into a single upstream request (singleflight).
- Prometheus queries reuse a pooled HTTP client (keep-alive, `certifi`-verified TLS) instead of
  opening a new connection per request.

## v1.0.0 — Initial release

First public release of **Gateway API UI** — a read-only web dashboard for the Kubernetes
**Gateway API** (`gateway.networking.k8s.io`). A spiritual successor to the old Traefik dashboard
for Envoy-based gateways (Cilium, Envoy Gateway, NGINX, Istio, …), including the Envoy AI Gateway.

### Highlights

- **Overview** — counts, health summary, and a *problems* list that surfaces the exact
  `Accepted` / `Programmed` / `ResolvedRefs` condition reason behind a broken route.
- **Gateways / Routes / Policies** — listeners (host/port/protocol/TLS), HTTP/GRPC/TLS/TCP routes
  (matches, filters, weighted backends), and Envoy/AI policies with resolved `targetRef`s.
- **Topology** — GatewayClass → Gateway → Route → Backend graph with hover highlighting, live
  endpoint counts (catches "route OK but 0 endpoints"), and click-through.
- **Detail drawer** — Summary (conditions), Related (clickable neighbours with health), raw YAML,
  plus copy-YAML / copy-`kubectl`.
- **⌘K command palette** and keyboard/a11y-first UX (focus trap, `aria-*`, reduced-motion), light/dark.

### Run modes

One image, two modes: **local** via `~/.kube/config`, or **in-cluster** via a ServiceAccount with a
minimal read-only ClusterRole (`get`/`list`/`watch` only). Tolerates missing CRDs (TLS/TCP routes,
Envoy AI Gateway, policies) by hiding those sections.

### Authentication & authorization

Auth is handled at the edge (Envoy Gateway + Keycloak OIDC). The app reads the forwarded identity
headers and enforces an optional Keycloak **group allowlist** (`AUTH_ENABLED` / `AUTH_ALLOWED_GROUPS`),
with a user header, logout, and *Access denied* screen. Group claims forwarded as base64-encoded
JSON are decoded automatically.

### Observability

Prometheus `/metrics` exposes UI HTTP metrics **and** live Gateway API state
(`gatewayapi_gateways{health}`, `gatewayapi_routes{type,health}`, `gatewayapi_policies{kind,health}`,
…) so you can alert on unhealthy routes. A `ServiceMonitor` ships in the Helm chart.

### Install

Published as a multi-arch image (`linux/amd64` and `linux/arm64`) and a Helm chart. These locations
changed in 2.0.0; see the migration notes there.

### Notes

- Read-only by design; runs non-root with a read-only root filesystem and dropped capabilities.
- Build-free frontend (vanilla Alpine.js + handcrafted CSS); no Node/Tailwind step.
- Licensed under Apache-2.0.
