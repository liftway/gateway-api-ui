# Gateway API UI

A web dashboard for the Kubernetes [Gateway API](https://gateway-api.sigs.k8s.io/). It shows
the whole object graph in one place and answers the question you usually have when something
breaks: **why is my route returning 404 or 503?**

Gateway API UI is built and maintained by the team behind [Liftway](https://liftway.dev) and
released under the Apache License 2.0.

```
GatewayClass ──▶ Gateway (+ Listeners) ──▶ HTTP / gRPC / TLS / TCP Route ──▶ Backend Service
```

It is read-only by default. Write mode (create, replace, delete) is opt-in and requires
authentication; see [Security model](#security-model) before enabling it.

## Screenshots

The Overview lists what is broken, with the controller's message and a plain-English explanation
of each reason on demand:

![Overview with the Problems list and an open explanation](images/overview.png)

The Routes list with status chips. The detail panel docks beside the list and shows the
conditions and their explanations:

![Routes list with the detail panel docked on the right](images/routes-panel.png)

The same view in the dark theme:

![Routes list and detail panel in the dark theme](images/routes-dark.png)

The topology follows a request from GatewayClass to Gateway, Route and backend Service:

![Topology graph from gateway classes to backends](images/topology.png)

The Gateway API guide has six interactive topics. Request flow, paused with TLS termination,
authentication and Backend TLS turned on:

![Guide, Request flow topic](images/guide-request-flow.png)

Traffic splitting, a lab with weight sliders and a live request simulation:

![Guide, Traffic splitting topic](images/guide-traffic-splitting.png)

The screenshots show the dashboard against a test cluster with sample objects. The guide topics
use built-in sample data.

## Features

- **Overview**: counts of gateways, routes and classes, the share of healthy objects, routes by
  type and a Providers panel. The **Problems** list groups broken objects by severity. Each row
  shows the condition reason and the message the controller reported. "Why?" opens a plain-English
  explanation of the reason and the usual fix, with a link to the matching case in the
  [guide](#gateway-api-guide). Explanations cover the common reasons; for others the controller's
  message is shown on its own.
- **Gateways**: listeners (host, port, protocol, TLS), addresses, attached-route counts and
  per-listener status. The detail panel lists each listener's conditions, with failing ones marked.
- **Routes** (HTTPRoute, GRPCRoute, TLSRoute, TCPRoute): hostnames, matches, filters, weighted
  backends and resolved-reference status.
- **Lists**: status filter chips with counts (All, Errors, Warnings, Unknown, Healthy), a text
  filter, sortable columns, an Age column and rows that open as a whole. Filter and sort state is
  kept in the URL, so a list view can be shared (for example `#/routes?status=error&sort=name:desc`).
  Empty states say why a list is empty.
- **Diagnostics bundle**: a Download diagnostics button in the Gateway drawer and on the Gateways
  view (one namespace) saves the objects in scope as one ZIP for someone who cannot see the
  cluster. Hostnames, addresses and namespaces are redacted by default. See
  [Diagnostics bundles](#diagnostics-bundles) for what the archive holds and what stays readable.
- **Detail panel** per object: status conditions, related objects (parents, routes, backends,
  policies, each with its own health), the raw YAML with copy buttons, and a `kubectl get` command.
- **Stale status and silent parents**: an object whose conditions carry an `observedGeneration` lower
  than `metadata.generation` is shown as `unknown` with a "Stale status" reason, because its status
  describes an earlier version. A route with several `parentRefs` where one never reported (for
  example a typo in the Gateway name) is `unknown` too, and the Problems list names the missing parent.
  On screens 1280 px wide or more it docks beside the list without blocking it; arrow keys in the
  table move the selection and the panel follows. On narrower screens it opens as a sheet with a
  focus trap. While it is docked, some optional table columns are hidden.
- **Topology**: GatewayClass, Gateway, Route and Backend as a graph, with live endpoint counts
  taken from EndpointSlices (it catches "the route is fine but has zero endpoints"). Controls:
  **Only problems**, a gateway filter, zoom and fit-to-view, and a legend. Hovering or focusing a
  node highlights its path (ancestors and descendants) and dims the rest; Enter opens the node.
- **Request tester**: describe a request (host, path and query, method, scheme, optional port and
  headers) and see which listener, route, rule and backend would answer it, hop by hop, and why every
  other candidate lost (wrong port or protocol, hostname without intersection, `allowedRoutes`
  namespace or kind, no matching rule, or outranked on a named precedence step). It follows the Gateway
  API v1.7.0 text: listener and route hostname wildcard rules, `allowedRoutes`, and the rule precedence of
  HTTPRoute (Exact path, longest prefix, method, header matches, query param matches, oldest route,
  `namespace/name`) and GRPCRoute (service, method, headers). The winner shows its backends with
  weights, traffic share and ready endpoints, its filters and the policies that target it. Nothing is
  sent to any gateway; the result is computed from the cached objects. `RegularExpression` matches are
  implementation-specific, so they are evaluated with Python's `re` in a bounded sandbox and the result
  is labelled **approximate**. The URL carries the request (`#/tester?host=shop.example.com&path=/cart`),
  so a result can be shared. Limits: the port is the Gateway listener port (load balancer mappings are
  not applied); ReferenceGrants, filter behaviour and policy merging are not evaluated; TLSRoute and
  TCPRoute are not evaluated.
- **Conflicting and shadowed routes**: a check across the routes attached to each listener, shown in
  **Problems** as warnings (allowed listener overlaps are only information in `/api/conflicts`), as a badge on the affected rows of the Routes list and as a **Conflicts**
  block in the route (and Gateway) detail panel that names the other object, links to it and, where one
  is easy to build, opens the Request tester with a request that shows the conflict. It reports
  **identical matches** (same route hostname and same path, method, headers and query parameters: the
  specification keeps the oldest route, then the alphabetically first `namespace/name`, and inside one
  route the first rule, so the other rule is silently ignored), **shadowed rules** (every match of a rule
  is lost to other rules), **hostnames claimed by routes of different namespaces**, and **overlapping or
  conflicting listeners** of one Gateway, cross-checked with the `Conflicted` condition the controller
  reports (the finding says when dashboard and controller disagree). Only what can be proved is
  reported: a broader rule never shadows a narrower one, because the narrower match ranks higher, and
  regular expressions are compared by identical text only and never reported as shadowed. Routes are
  grouped by listener and route hostname first; a listener with more than 2,000 attached routes is not
  checked and gets one "too many routes" finding. Results are computed from the cached objects, like
  the Request tester.
- **Policies**: Envoy Gateway `SecurityPolicy`, `ClientTrafficPolicy` and
  `BackendTrafficPolicy`, and Envoy AI Gateway `BackendSecurityPolicy`, with resolved targets and
  status. `AIGatewayRoute` objects have their own view.
- Optional CRDs (policies, AI Gateway, TLSRoute/TCPRoute) are detected; a missing CRD hides the
  section instead of producing an error.
- **Diagnostics**: tells "the dashboard is not allowed to read this" from "there is nothing there". For
  each resource it lists (GatewayClass, Gateway, the route kinds, the policy kinds, Namespace, Service,
  EndpointSlice, and cert-manager's Certificate) it shows whether the CRD is installed and which version is served, whether LIST is
  allowed, when it last succeeded and the class of the last error. For a resource it may not read it
  prints the missing ClusterRole rule, ready to paste. A view built from something that could not be
  read shows a banner naming it, with a link to Diagnostics; Topology and the Related tab say "Service
  not found" (an error) apart from "Services could not be listed" (unknown). See
  [Troubleshooting](#troubleshooting).
- **Listener certificates**: for every HTTPS and TLS (Terminate) listener the detail panel shows the
  certificate behind each `certificateRef`: the names it covers, its issuer, when it expires and how many
  days are left, whether cert-manager reports it Ready, and whether the names cover the listener hostname
  (`*.example.com` covers one label). The Gateways list shows the nearest expiry on screens 1600 px wide and up. An expired or not Ready
  certificate is an error and one that expires within `CERT_EXPIRY_WARN_DAYS` (21 by default) or does not
  match the hostname is a warning, both in the Overview's Problems list. It reads cert-manager
  `Certificate` objects, never Secrets; see [Listener certificates](#listener-certificates).
- **Providers**: the controller behind each GatewayClass is detected and shown with the project's
  official logo where one is shipped (Envoy, Cilium, Istio, Contour, Traefik, NGINX, Kong, HAProxy).
  Other controllers (GKE Gateway, AWS Gateway, unknown ones) show a neutral icon. See [Third-party assets](#third-party-assets).
- **Command palette** and keyboard shortcuts, see [Keyboard shortcuts](#keyboard-shortcuts).
- **Traffic metrics** (optional): requests per second, p95 latency and error rate (5xx) per route
  from Prometheus. Latency is shown in µs, ms or s as appropriate. The Metrics tab states the
  source and window and offers a keyboard read-out of each chart. A route with no series shows
  "No traffic data" with an explanation instead of empty charts.
- **Write mode** (optional, off by default): create, edit and delete Gateway API objects from a
  form or a YAML editor, restricted to a configurable group of users. **Validate** asks the
  apiserver for a server-side dry run and shows its verdict without changing anything. Deleting
  asks for confirmation and lists the objects that refer to the target; for a Gateway or
  GatewayClass you must type its name.
- **Gateway API guide**: an interactive guide to the API, built into the UI. See
  [Gateway API guide](#gateway-api-guide).
- **Themes**: light and dark. The theme follows the system setting until you choose one.
- **Accessibility**: status is shown as an icon and a word, not by colour alone; a "Skip to content"
  link; a visible focus ring; dialogs trap focus and close with Esc; animations in the
  guide do not autoplay and stop when the system asks for reduced motion. The guide was tested with
  the keyboard only. It has not been tested with a screen reader (see the [roadmap](ROADMAP.md)).
- **Prometheus `/metrics`** with the dashboard's own HTTP metrics and the live health of your
  Gateway API objects, so you can alert on "a route went unhealthy".

### Keyboard shortcuts

Press `?` in the app to see this list.

| Keys | Action |
|---|---|
| `⌘K` / `Ctrl K` | Open the command palette: search gateways, routes and policies in every namespace |
| `/` | Focus the list filter |
| `g` then `o`, `t`, `g`, `r`, `p`, `l` | Go to Overview, Topology, Gateways, Routes, Policies, the guide |
| `g` then `c`, `q` | Go to Gateway Classes, the Request tester |
| `↑` `↓` | Move the selection in a focused table |
| `Enter` | Open the selected row |
| `Esc` | Close the detail panel, palette or dialog |
| `⌘↵` / `Ctrl ↵` | Apply, in the write-mode editor |

## Gateway API guide

Open it from "Gateway API guide" in the sidebar, or press `g` then `l`. It exists because the API
has many objects and the failure modes are not obvious: a request passes a Gateway, a listener, a
route and a backend, and each hop can fail for a different reason. The guide shows that path and lets
you change it.

Six topics:

- **Request flow**: an animated request from client to Pod. Choose the protocol (HTTP, HTTPS, gRPC,
  TLS passthrough, TCP) and turn on settings such as TLS termination, Backend TLS, authentication,
  header rewrite, timeout, retry, rate limit and mirroring. Each shows which object it is
  configured on and the YAML behind it. "Make it fail" stops the request at a hop and shows what
  the client sees and which condition is reported.
- **Objects and roles**: an interactive map of the resource model (including ListenerSet,
  ReferenceGrant and BackendTLSPolicy), who owns which object, and how routes and backends cross
  namespaces with `allowedRoutes` and `ReferenceGrant`.
- **Choosing**: which route kind fits which traffic, one shared Gateway or one per team, and a
  mapping from Ingress concepts and common ingress-nginx annotations to Gateway API, with the gaps
  stated.
- **Traffic splitting**: weight sliders, canary, blue-green, header-based and mirroring scenarios,
  a request simulation and YAML that updates as you move the sliders.
- **Capabilities**: support levels and release channels, a filterable feature matrix, and what this
  cluster has installed (bundle version and channel, resources, features reported by each
  GatewayClass), read from `/api/capabilities`.
- **Troubleshooting**: 23 cases. Start from the symptom (404, 503, a TLS error, a route that is not
  attached) or from the condition reason. Each case animates the failing hop, shows what status
  says, the usual cause, the fix and the `kubectl` commands to confirm it. The Problems list and
  the detail panel link to the matching case.

The guide uses sample data and never reads or changes your cluster, except that Capabilities reads
`/api/capabilities`. Every capability is labelled either as standard Gateway API, with its release
channel and support level, or as implementation-specific (Envoy Gateway is the example). The guide
was written against Gateway API v1.7.0 and Envoy Gateway v1.10; its footer says so, and text that
depends on a version says "since v1.x". The YAML examples were validated with
`kubectl apply --dry-run=server`.

Links: `#/learn/<topic>` opens a topic (`request-flow`, `objects`, `choosing`, `traffic-splitting`,
`capabilities`, `troubleshooting`). `#/learn/troubleshooting/<reason>` opens one case, for example
`#/learn/troubleshooting/backend-not-found`; the reason is the condition reason in kebab case.

Limits:

- The HTTP status codes shown for some failure cases come from Envoy Gateway's documentation and
  source, not from live requests for every case. The exact form of a TLS failure depends on the
  controller.
- The ingress-nginx annotation table was built from the Gateway API reference and covers common
  annotations, not all of them.
- Request flow is long on phones.
- It has been tested in Chromium only.

## Third-party assets

The interface uses unmodified Lucide icon files, Geist fonts and Alpine.js, and shows official
official project logos (Envoy, Cilium, Istio, Contour, Traefik, NGINX, Kong, HAProxy). Logos are
trademarks of their owners and appear only to identify a controller; a rights holder can ask for
a logo to be removed by opening an issue. Licences, sources and versions
are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Quick start

### Helm (in-cluster)

```bash
helm repo add gateway-api-ui https://liftway.github.io/gateway-api-ui
helm repo update
helm install gateway-api-ui gateway-api-ui/gateway-api-ui \
  --namespace gateway-api-ui --create-namespace

kubectl -n gateway-api-ui port-forward svc/gateway-api-ui 8000:80
# open http://localhost:8000
```

The image is `ghcr.io/liftway/gateway-api-ui`; the tag defaults to the chart's `appVersion`.
Out of the box the chart installs a read-only ClusterRole, a non-root Deployment with a read-only
root filesystem and a ClusterIP Service, with authentication off. That is fine behind
`kubectl port-forward`. Before exposing the dashboard through an Ingress or HTTPRoute, enable
authentication ([Security model](#security-model)).

Availability and supply chain, all off by default: `image.digest` pins the image as
`repository@digest` (take the digest from the release notes or from `cosign verify`; the tag is then
ignored), `podDisruptionBudget.enabled` renders a PodDisruptionBudget so a node drain cannot take every
replica, and `topologySpreadConstraints` and `priorityClassName` are passed to the pod spec.

You can also install from a checkout: `helm install gateway-api-ui ./charts/gateway-api-ui -n gateway-api-ui --create-namespace`.

### Plain manifests

```bash
kubectl apply -f deploy/
kubectl -n gateway-api-ui port-forward svc/gateway-api-ui 8000:80
```

`deploy/` holds the same read-only setup as the chart defaults (ServiceAccount and ClusterRole,
Deployment and Service) plus `httproute.yaml`, an example HTTPRoute with placeholder gateway and
host names: edit or delete it before applying the directory.

### Run locally from a kubeconfig

```bash
python -m venv .venv && . .venv/bin/activate
make install            # pip install --require-hashes -r code/requirements.txt
make dev                # uvicorn with autoreload on http://127.0.0.1:8000
```

The app uses your current kubeconfig context; pick another one with `KUBE_CONTEXT=my-cluster make dev`.
With the container image:

```bash
docker run --rm -p 8000:8000 -v "$HOME/.kube:/home/appuser/.kube:ro" \
  -e KUBECONFIG=/home/appuser/.kube/config ghcr.io/liftway/gateway-api-ui:2.5.0
```

Mounting a kubeconfig gives the container your credentials; prefer a read-only kubeconfig for a
dedicated ServiceAccount.

### Open a diagnostics bundle

Someone sent you a bundle (`Download diagnostics`) but has no way to show you the cluster? Start the
dashboard on the file instead. It then serves the views of the export moment and never talks to a
cluster — no kubeconfig, no ServiceAccount, no network:

```bash
docker run --rm --network none -p 127.0.0.1:8000:8000 \
  -v "$PWD/diag-team-a.zip:/data/bundle.zip:ro" \
  -e BUNDLE_FILE=/data/bundle.zip \
  ghcr.io/liftway/gateway-api-ui:2.5.0
# open http://127.0.0.1:8000
```

From a checkout, `make open-bundle FILE=diag-team-a.zip` does the same. The top of every page shows
what you are looking at: the scope, the export time, the dashboard version that made it and whether
it was redacted. Views answer from the bundle only: what the export did not hold says "not in this
bundle" (Services' details, live metrics, current ages) instead of pretending the cluster is empty,
Prometheus panels stay off, and there are no write or export buttons. A file that is not a
well-formed bundle stops the start with one sentence.

## Configuration

Everything is configured with environment variables. The Helm chart exposes the same settings
as values (right-hand column of each table).

### General

| Variable | Default | Chart value | Purpose |
|---|---|---|---|
| `KUBE_CONTEXT` | current context | | kubeconfig context (local mode only) |
| `KUBECONFIG` | `~/.kube/config` | | kubeconfig path (local mode only) |
| `CACHE_MODE` | `watch` | `config.cacheMode` | how reads are cached: `watch` keeps one informer (a paged LIST, then a WATCH stream) per resource and answers reads from an in-process store; `ttl` makes plain LISTs cached for `CACHE_TTL_SECONDS`, exactly the behaviour of earlier releases. Any other value stops the app from starting. See [Cache and freshness](#cache-and-freshness) |
| `CACHE_TTL_SECONDS` | `5` | `config.cacheTtlSeconds` | server-side cache TTL for apiserver reads in `ttl` mode (the LISTs are served from the apiserver watch cache, so data can trail the cluster by a moment on top of this). Not used in `watch` mode |
| `CERT_EXPIRY_WARN_DAYS` | `21` | `config.certExpiryWarnDays` | a listener certificate that expires within this many days is a warning in Problems. Whole days, 1 to 3650; any other value stops the app from starting, so a typo cannot turn the warning off. See [Listener certificates](#listener-certificates) |
| `CLUSTER_NAME` | `in-cluster` | `config.clusterName` | label shown in the UI when running in a pod |
| `LOG_LEVEL` | `INFO` | `config.logLevel` | log verbosity |
| `API_DOCS_ENABLED` | `false` | `config.apiDocsEnabled` | serve OpenAPI and Swagger UI at `/api/docs` (Swagger UI loads scripts from a CDN, which the default CSP blocks) |
| `CONTENT_SECURITY_POLICY` | strict default, see below | `config.contentSecurityPolicy` | replace the `Content-Security-Policy` header |
| `ALLOWED_HOSTS` | empty (any) | `config.allowedHosts` | comma-separated Host header values the app accepts (`dash.example.com`, `*.example.com`); other requests get `400`. `/healthz` is exempt so kubelet probes keep working. See [Host header](#host-header-handling) |
| `METRICS_PORT` | empty (off) | `metrics.separatePort`, `metrics.port` | serve `/metrics` and `/healthz` on a second port (1-65535, not 8000) instead of `/metrics` on the main port, which then answers `404`. See [Metrics](#metrics) |
| `TRUSTED_ORIGINS` | empty | `config.trustedOrigins` | extra origins allowed to send write requests, see [CSRF](#csrf-and-cross-site-requests) |

### Authentication and authorization

| Variable | Default | Chart value | Purpose |
|---|---|---|---|
| `AUTH_ENABLED` | `false` | `auth.enabled` | turn authentication and group authorization on |
| `AUTH_MODE` | `headers` | `auth.mode` | `headers` or `jwt` (only used when auth is enabled). `jwt` requires `AUTH_ENABLED=true`, otherwise the app refuses to start |
| `AUTH_ALLOWED_GROUPS` | empty | `auth.allowedGroups` | groups allowed to use the dashboard; empty means any authenticated user; names match case-insensitively (ASCII only) and ignore a leading `/` |
| `AUTH_WRITE_GROUPS` | empty | `auth.writeGroups` | groups allowed to modify objects; **empty means nobody**; names match like `AUTH_ALLOWED_GROUPS` |
| `AUTH_LOGOUT_PATH` | `/logout` | `auth.logoutPath` | path the gateway intercepts to end the session (used for the logout link) |
| `AUTH_VISIBILITY` | `all` | `auth.visibility` | `all`, `access-review` or `static`; the per-user modes need `AUTH_ENABLED=true` + `AUTH_MODE=jwt`, otherwise the app refuses to start. See [Per-user namespace visibility](#per-user-namespace-visibility) |
| `AUTH_VISIBILITY_USERNAME_CLAIM` | `sub` | `auth.visibilityUsernameClaim` | per-user modes: token claim with the user name the apiserver review asks about (mirrors `--oidc-username-claim`) |
| `AUTH_VISIBILITY_USERNAME_PREFIX` | empty | `auth.visibilityUsernamePrefix` | per-user modes: prefix prepended to that name so it matches your RBAC bindings (mirrors `--oidc-username-prefix`) |
| `AUTH_VISIBILITY_GROUPS_CLAIM` | `groups` | `auth.visibilityGroupsClaim` | per-user modes: token claim with the groups for the review (mirrors `--oidc-groups-claim`) |
| `AUTH_VISIBILITY_GROUPS_PREFIX` | empty | `auth.visibilityGroupsPrefix` | per-user modes: prefix prepended to each group (mirrors `--oidc-groups-prefix`) |
| `AUTH_VISIBILITY_CACHE_SECONDS` | `60` | `auth.visibilityCacheSeconds` | per-user modes: seconds a user's answer is cached; incomplete answers are kept only 5 s |
| `AUTH_VISIBILITY_STATIC_GROUPS` | empty | `auth.visibilityStaticGroups` | `static` mode only: group name → list of namespace names and label selector objects; names match case-insensitively (ASCII only) and ignore a leading `/` |
| `AUTH_NAME_HEADER` | `X-Auth-Request-User` | `auth.headers.name` | header mode: display name |
| `AUTH_USERNAME_HEADER` | `X-Auth-Request-Preferred-Username` | `auth.headers.username` | header mode: user name |
| `AUTH_EMAIL_HEADER` | `X-Auth-Request-Email` | `auth.headers.email` | header mode: e-mail |
| `AUTH_GROUPS_HEADER` | `X-Auth-Request-Groups` | `auth.headers.groups` | header mode: groups (JSON array, base64 JSON array, or a comma-separated list) |
| `AUTH_JWT_JWKS_URL` | none | `auth.jwt.jwksUrl` | jwt mode, required: HTTPS URL of the JWKS document |
| `AUTH_JWT_ISSUER` | none | `auth.jwt.issuer` | jwt mode, required: expected `iss` |
| `AUTH_JWT_AUDIENCE` | empty | `auth.jwt.audience` | jwt mode: accepted `aud` values (comma-separated); empty means not checked |
| `AUTH_JWT_JWKS_CA_FILE` | empty (public CAs) | `auth.jwt.jwksCaFile` | jwt mode: path to a PEM CA bundle for an identity provider behind a private CA; the app refuses to start if the file is missing or invalid. TLS verification cannot be turned off |
| `AUTH_JWT_HEADER` | `Authorization` | `auth.jwt.header` | jwt mode: header carrying the token (`Bearer <jwt>` or the bare token) |
| `AUTH_JWT_GROUPS_CLAIM` | `groups` | `auth.jwt.groupsClaim` | jwt mode: claim with the groups (list or comma-separated string; dotted paths such as `realm_access.roles` work) |
| `AUTH_JWT_NAME_CLAIM` | `name` | `auth.jwt.nameClaim` | jwt mode: display-name claim |
| `AUTH_JWT_USERNAME_CLAIM` | `preferred_username` | `auth.jwt.usernameClaim` | jwt mode: user-name claim |
| `AUTH_JWT_EMAIL_CLAIM` | `email` | `auth.jwt.emailClaim` | jwt mode: e-mail claim |
| `AUTH_JWT_ALGORITHMS` | `RS256,RS384,RS512,ES256,ES384,ES512` | `auth.jwt.algorithms` | accepted signature algorithms; only RS*, ES* and PS* can be listed |
| `AUTH_JWT_LEEWAY_SECONDS` | `10` | | clock-skew tolerance for `exp` and `nbf` |
| `AUTH_JWT_JWKS_TTL_SECONDS` | `300` | | how long fetched keys are cached |
| `AUTH_JWT_JWKS_TIMEOUT_SECONDS` | `5` | | timeout of the JWKS request |

### Write mode

| Variable | Default | Chart value | Purpose |
|---|---|---|---|
| `WRITE_ENABLED` | `false` | `write.enabled` | allow create, replace and delete (the chart also adds the write verbs to the ClusterRole) |
| `WRITE_ALLOW_UNAUTHENTICATED` | `false` | `write.allowUnauthenticated` | allow write mode when `AUTH_ENABLED=false`. Without it, `WRITE_ENABLED=true` has no effect and a warning is logged |

### Diagnostics bundle (no cluster)

| Variable | Default | Chart value | Purpose |
|---|---|---|---|
| `BUNDLE_FILE` | empty | | path to a bundle ZIP to open instead of a cluster, see [Open a diagnostics bundle](#open-a-diagnostics-bundle). The app refuses to start when it is combined with `WRITE_ENABLED` (a bundle is read-only by definition) and answers export and metrics endpoints with `400` |

### Prometheus (optional)

| Variable | Default | Chart value | Purpose |
|---|---|---|---|
| `PROMETHEUS_URL` | empty | `prometheus.url` | `http://` or `https://` base URL; enables route metrics. Anything else disables the integration. Do not put credentials in it |
| `PROMETHEUS_CA_FILE` | empty | `prometheus.caFile` | CA bundle for an HTTPS Prometheus (default: the certifi bundle). TLS verification cannot be turned off |
| `PROMETHEUS_BEARER_TOKEN_FILE` | empty | `prometheus.bearerTokenFile` | file with a bearer token, re-read on every request and only sent over HTTPS |
| `PROMETHEUS_QUERY_RPS`, `PROMETHEUS_QUERY_P95`, `PROMETHEUS_QUERY_ERROR_RATE` | Envoy Gateway defaults | `prometheus.queries.*` | PromQL templates (`{range}` and `{clusters}` are substituted) |
| `PROMETHEUS_CLUSTER_REGEX` | `^httproute/(?P<ns>[^/]+)/(?P<name>[^/]+)` | `prometheus.clusterRegex` | maps a series label to a route |
| `PROMETHEUS_TIMEOUT_SECONDS`, `PROMETHEUS_RATE_WINDOW`, `PROMETHEUS_GROUP_LABEL` | `6`, `5m`, `envoy_cluster_name` | | timeouts and query tuning |

Two chart values tighten the exposure and are off by default (the defaults change in the next major
version, see the [roadmap](ROADMAP.md)): `networkPolicy.strict` (header mode trusts only
`networkPolicy.from`, see the [security model](#security-model)) and `metrics.separatePort` (`/metrics`
on its own port, see [Metrics](#metrics)).

The chart additionally has `networkPolicy.*`, `ingress.*`, `httpRoute.*`, `metrics.serviceMonitor.*`,
`metrics.prometheusRule.*`, `autoscaling.*`, `podDisruptionBudget.*`, `topologySpreadConstraints`,
`priorityClassName`, `image.digest`, `extraEnv`, `extraVolumes` and `extraVolumeMounts`; see
[values.yaml](charts/gateway-api-ui/values.yaml).

## Security model

### Read-only by default

With default settings the app only issues `get`, `list` and `watch` requests, the chart's ClusterRole
contains only those verbs, and the write endpoints answer `403`. The container runs as a non-root
user with a read-only root filesystem, no capabilities and the `RuntimeDefault` seccomp profile.

### What the dashboard can see

The dashboard lists Gateway API objects, the supported policy CRDs, Services and EndpointSlices
**cluster-wide**, and namespaces, using its ServiceAccount. It may also `get` (by name, never list) the
CustomResourceDefinitions of those kinds to report the installed Gateway API version and channel; if that
is denied the capabilities view simply shows less. Everyone who may use the dashboard sees
all of them, including hostnames, backend names and the raw object YAML. It does not read Secrets
(TLS certificate references are shown by name only; see [Listener certificates](#listener-certificates)
for how expiry is shown without reading them). The raw object view drops `managedFields` and
the `kubectl.kubernetes.io/last-applied-configuration` annotation. If that visibility is too broad
for your cluster, restrict who can reach the dashboard with `AUTH_ALLOWED_GROUPS`, or give each
user only their own namespaces with `AUTH_VISIBILITY` (see
[Per-user namespace visibility](#per-user-namespace-visibility)).

### Cache and freshness

In the default `watch` cache mode every resource is kept fresh by one informer: a paged LIST once,
then a WATCH stream from that list's position. Reads are answered from an in-process store, so the
apiserver sees one open watch per resource instead of a LIST per page load, and what is shown trails
the cluster by at most the stream (usually well under a second). A watch that falls behind (HTTP 410)
is repaired with a fresh LIST; other failures retry with a back-off that grows to about half a
minute, and the store keeps its last good content while the informer recovers. The page then says since
when it shows the last known state, and `incomplete` in the API answers carries it as `staleSince`. Optional CRDs that the cluster
does not have (or that are installed later) are detected by version discovery and never block the app.
Writes, and the read made before a replace, go to the apiserver directly and are exact.

In `ttl` mode there are no informers: reads are LISTs cached for `CACHE_TTL_SECONDS`, exactly the
behaviour of earlier releases. For 10 seconds after a write made through the dashboard, or after
**Refresh**, reads skip the watch cache as well, so the change is visible at once.

Until every required resource has had its first answer, read endpoints answer `503` with
`{"code": "warming_up"}` and a `Retry-After` header; `/readyz` answers `503` for the kubelet probe.
The export form of `/api/diagnostics` (`?namespace=`/`?gateway=`) warms with the data routes, so a
bundle exported during warm-up is refused instead of silently lacking objects; the plain form, which
only reports, stays up. A per-user visibility decision made during warm-up counts as incomplete and
is retried within seconds, so nobody who signs in during warm-up is pinned to "no namespaces" for a
whole cache window. `/api/context` names the serving mode as `cacheMode` and shows the warm-up state
and a per-informer state table (the table only to users who see the whole cluster).

Diagnostics is read-only and follows the same rule as every other read: anyone who may use the dashboard
may open it, including a user without write rights. It shows which API groups and resources the
dashboard's ServiceAccount can list, the HTTP status and a short error class of a failed LIST (for example
`forbidden`, `server_error`, `timeout`), and the RBAC rule to add. It never shows an apiserver error body,
object names or other cluster data.

### Per-user namespace visibility

By default every signed-in user sees the whole cluster. `AUTH_VISIBILITY` can narrow that to the
namespaces each user may really use. It requires `AUTH_ENABLED=true` and `AUTH_MODE=jwt`: the
decision is made per user, from a verified token, and header-mode groups are only as trustworthy
as the network around the pod. The app refuses to start otherwise.

**`access-review`: the apiserver decides.** For the signed-in user, the app asks the apiserver with
[SubjectAccessReviews](https://kubernetes.io/docs/reference/kubernetes-api/authorization-resources/subject-access-review-v1/)
whether they may `list` HTTPRoutes in each namespace that holds Gateway API objects (one cluster-wide
review first, then one per candidate namespace; the reviews carry the user and groups from the token,
so the answer is your own RBAC, not the dashboard's ServiceAccount). A user who may list routes
cluster-wide sees everything; otherwise they see exactly the namespaces that answered yes. The
ClusterRole needs one extra rule for this mode (`create` on `subjectaccessreviews`); the chart adds
it only when `auth.visibility=access-review`.

**`static`: you decide.** `AUTH_VISIBILITY_STATIC_GROUPS` maps a group name to the namespaces its
members see, as namespace names and label selector objects (for example
`{"/platform-team": ["team-a", "team-b"], "/tenant-support": [{"matchLabels": {"tenant": "support"}}]}`).
A user in several groups sees the union. Groups are matched the same way everywhere — the
allow-list, the write groups and this map: leading `/` and case are ignored, ASCII letters only, so
a group spelled with a Unicode look-alike character (the Kelvin sign `K` for a plain `k`, for
example) does not match. Label values are strings (`"true"`, not
`true`), and an empty selector is refused: it would open every namespace.

What a limited user gets: lists, counts, the topology graph and the request tester show only their
namespaces; objects elsewhere answer `404` as if they did not exist, and so do conflict findings that
would name them (a conflict is reported when it involves something the user can see, with the other
side named as "a route in a namespace you cannot see"). The analysis `truncated` count covers only
findings cut on Gateways in their namespaces: the whole-cluster number would tell them how busy the
hidden namespaces are. A Gateway in a hidden namespace that a visible
route attaches to appears in the topology only, with its name, class, health and the ports the route
uses. A
backend Service in a hidden namespace is shown as "in a namespace you cannot see", not as missing. The
request tester judges only what the user can see and says so: with one shared Gateway in a namespace of
the platform team, tenants need `list` on HTTPRoutes there to use it. Prometheus panels are limited the
same way. Writes into a
namespace the user cannot see are refused with `403` before the cluster is touched — in
`access-review` mode with a fresh review of the real verb (`create` and `update` for an apply,
`delete` for a delete) on every request, so a cached read answer can never widen a write.
`/metrics` keeps reporting the whole cluster (counts only, no names), because Prometheus scrapes it
with the dashboard's ServiceAccount. The response time of the conflict analysis also grows with the whole
cluster. The account menu shows the user their mode and namespace list
(`/api/me` reports `visibilityMode` and `visibleNamespaces`); the Refresh button re-asks the user's
own answer at most once per 5 seconds.

The answers are cached per user for `AUTH_VISIBILITY_CACHE_SECONDS` (default 60), so a right that was
taken away can still show objects for that long. When a review fails or times out, its namespace stays
hidden and the answer is kept for 5 seconds only. Why a specific write was refused is recorded in the
audit log, never in the response.

The user name and the groups are taken from the token exactly or not at all: a name with invisible
characters, one longer than 256 characters and any name that starts with `system:` after the prefix
sees nothing. Set the same claims and prefixes as the API server uses. With `BUNDLE_FILE` the per-user
modes are refused at the start.

### Listener certificates

For each HTTPS or TLS (Terminate) listener the dashboard shows when its certificate expires, without
reading any Secret. Kubernetes RBAC cannot limit a `get` on a Secret to its `tls.crt`, so a ServiceAccount
that may read the certificate can read every private key in the namespace, or in the cluster. Instead the
dashboard lists cert-manager `Certificate` objects (`cert-manager.io/v1`, read-only: `get`, `list` and
`watch` on `certificates` and nothing else) and joins each one to the listener's `certificateRefs` by the
Secret's namespace and name (`spec.secretName`). What it shows is what cert-manager says it issued into
that Secret: `status.notAfter`, `status.notBefore`, the `Ready` condition, `spec.dnsNames` and
`spec.issuerRef`. There is no opt-in mode that reads Secrets.

Each certificate has one state:

| State | Meaning | Problems |
|---|---|---|
| Valid | Ready, covers the listener hostname, expires later than the warning window | |
| Expiring soon | expires within `CERT_EXPIRY_WARN_DAYS` (inclusive) | warning |
| Hostname mismatch | none of the certificate's names covers the listener hostname. A wildcard such as `*.example.com` covers exactly one label (`a.example.com`, not `example.com` or `a.b.example.com`); a wildcard listener hostname needs the same wildcard name. A listener with no hostname is not compared | warning |
| Expired | `notAfter` has passed | error |
| Not ready | cert-manager reports the `Ready` condition false, or none yet; the condition message is shown | error |
| No Certificate found | no Certificate in the Gateway's namespace has this Secret, so the expiry is unknown: the Secret may have been issued outside cert-manager | |
| cert-manager not installed | the `Certificate` CRD is absent, so the expiry is unknown | |
| Not allowed | the ServiceAccount may not list Certificates (Diagnostics prints the rule to add) | |
| Could not be read | listing Certificates failed for another reason | |
| Not checked | the reference points to a Secret in another namespace, which only works when a ReferenceGrant allows it, and the dashboard does not check ReferenceGrants yet; or it is not a core Secret reference | |

The unknown states say nothing about the certificate and raise no problem. A certificate can have more
than one problem (for example expired and not ready); the Problems list shows each of them under the
Gateway. If several Certificates name the same Secret, the Ready one with the latest expiry is shown.
The state describes the Certificate object: if someone replaces the Secret's contents by hand, cert-manager's
status does not follow. The Gateway's own health is not changed by certificate problems.

With the Helm chart the ClusterRole already has the `certificates` rule (`rbac.create=true`); with your own
ClusterRole add it from `deploy/rbac.yaml`. A cluster without cert-manager needs nothing: the rule is
harmless and the view says that expiry is unknown and why.

The metric `gatewayapi_listener_certificate_expiry_seconds` (see [Metrics](#metrics)) carries the same
number, for alerts that do not need the UI.

### Authentication modes

Authentication is off by default. Turn it on with `AUTH_ENABLED=true` and choose a mode.

**`jwt`: the app verifies the token.** Every `/api/*` request must carry a bearer JWT. The app checks
the signature against the keys in `AUTH_JWT_JWKS_URL`, requires `exp`, checks the issuer and
(optionally) the audience, and accepts only asymmetric algorithms: `none` and the `HS*` family are
never accepted, which also rules out the "sign with the public key as an HMAC secret" attack. The
JWKS is fetched over HTTPS with a timeout and cached; a token with an unknown `kid` triggers at most
one refresh per 30 seconds. An identity provider behind a private CA is supported with
`AUTH_JWT_JWKS_CA_FILE`; certificate verification is always on and cannot be disabled. Setting
`AUTH_JWT_AUDIENCE` is strongly recommended: without it any token of the issuer is accepted, including
tokens issued to other applications, and the app logs a warning at startup. If the keys cannot be fetched, requests fail with `503`, never open. Because
the app does its own verification, forged identity headers are ignored and no network isolation is
required. This works with Envoy Gateway's OIDC `forwardAccessToken` option and with oauth2-proxy
configured to pass the token on in a header (point `AUTH_JWT_HEADER` at that header). Use this mode
when you can.

**`headers` (default when auth is enabled).** A trusted proxy authenticates the user and forwards
identity in `X-Auth-Request-*` headers. The app cannot verify those headers. **This mode is only safe
when nothing except the trusted proxy can reach the pod**: any other pod that can open a connection to
the Service can send forged headers and become any user in any group. The app logs a warning at
startup, requires a non-empty user identity (name, username or e-mail) before treating a request as
authenticated, and the Helm chart renders a `NetworkPolicy` for this mode. You must add the namespace
of your gateway's proxy pods to `networkPolicy.from`, or the dashboard becomes unreachable through the
gateway. You can opt out of the policy with `networkPolicy.enabled=false` together with
`networkPolicy.acknowledgeHeaderModeRisk=true` if you isolate the pod another way. Without the
acknowledgement the chart renders the policy anyway.

By default the policy also admits every pod in the release namespace (`networkPolicy.allowSameNamespace`),
so any pod next to the dashboard can present identity headers, including a group from
`auth.writeGroups`. To trust only the proxy, set `networkPolicy.strict=true` (opt-in; it becomes the
default in the next major version). It switches the same-namespace peer off, requires
`networkPolicy.from` to name the proxy (the render fails with a message when it is empty, or when
`networkPolicy.enabled=false`) and has no effect with `AUTH_MODE=jwt`. Add your Prometheus namespace to
`networkPolicy.from` too if it scrapes the pod. `helm install` prints a warning in its notes while the
weaker setting is in effect.

`/healthz`, `/metrics` and the static files stay open (for probes, Prometheus and the single-page app);
`/api/me` always answers so the UI can show its "access denied" screen (without the allow-list, unless
the caller is signed in). `/metrics` exposes counts of objects by health, not their names. By default it
is served on the same port as the dashboard, so a route or Ingress that sends every path to the Service
exposes it on the user-facing hostname; set `metrics.separatePort=true` to move it to a second port (see
[Metrics](#metrics)). A failed authorization answers `403` without echoing the caller's groups.

Example for Envoy Gateway (header mode; adapt it for `forwardAccessToken` and `AUTH_MODE=jwt`):

```yaml
apiVersion: gateway.envoyproxy.io/v1alpha1
kind: SecurityPolicy
metadata:
  name: gateway-api-ui-oidc
spec:
  targetRefs:
    - group: gateway.networking.k8s.io
      kind: HTTPRoute
      name: gateway-api-ui
  oidc:
    provider:
      issuer: https://idp.example.com/realms/main
    clientID: gateway-api-ui
    clientSecret: { name: gateway-api-ui-oidc }
    scopes: ["openid", "profile", "email", "groups"]
    logoutPath: /logout
    forwardAccessToken: true        # lets AUTH_MODE=jwt verify the token itself
  jwt:
    providers:
      - name: idp
        issuer: https://idp.example.com/realms/main
        remoteJWKS: { uri: https://idp.example.com/realms/main/protocol/openid-connect/certs }
        claimToHeaders:             # only needed for header mode
          - { claim: name,               header: X-Auth-Request-User }
          - { claim: preferred_username, header: X-Auth-Request-Preferred-Username }
          - { claim: email,              header: X-Auth-Request-Email }
          - { claim: groups,             header: X-Auth-Request-Groups }
```

### Write mode and its risks

`WRITE_ENABLED=true` lets users create, replace and delete Gateway API and policy objects
(`POST /api/apply`, `DELETE /api/object`). A mistaken or malicious change to a Gateway, route or
SecurityPolicy can take traffic down or open access to a backend, so the app puts several gates in front
of it:

- authentication must be enabled; with `AUTH_ENABLED=false` write mode stays off (a warning explains
  why) unless you set `WRITE_ALLOW_UNAUTHENTICATED=true`, which is only meant for a local kubeconfig;
- the user must be in `AUTH_WRITE_GROUPS`. If that list is empty, every write is denied;
- cross-site requests are rejected ([below](#csrf-and-cross-site-requests));
- a manifest is limited to 256 KiB and 20 documents, YAML anchors and aliases are rejected, and
  `kind`, names and namespaces are validated;
- every attempt is logged at INFO on the `gateway-api-ui.audit` logger as one JSON line (`audit {...}`)
  with `actor`, `verb`, `kind`, `namespace`, `name`, `result`, `time` (UTC, RFC 3339, milliseconds),
  `subject`, `groups` (sorted, at most 50), `client` and `requestId`. `subject` is the token's `sub`
  claim in jwt mode and null in headers mode, where no identity is verified by the app. `client.peer` is
  the address the connection came from (the proxy, when there is one); `client.forwardedFor` lists the
  `X-Forwarded-For` entries (at most 5, each cleaned and cut to 64 characters) exactly as the proxy or
  caller sent them: the app does not verify them. `requestId` matches the `X-Request-Id` response header
  and the access log of your gateway. Manifest contents are never logged;
- the ClusterRole receives write verbs only when `write.enabled` is set, and the chart refuses to render
  write mode without authentication.

Writes use the dashboard's ServiceAccount, not the user's own permissions: anyone in `AUTH_WRITE_GROUPS`
can change every object the ClusterRole covers, in every namespace. Per-namespace scoping is on the
[roadmap](ROADMAP.md). `/api/context` reports the effective write state and `/api/me` reports `canWrite`
for the current user.

### CSRF and cross-site requests

Every mutating request to `/api/*` (including `POST /api/refresh`) is checked:

1. If the browser sent `Sec-Fetch-Site`, it must be `same-origin` or `none`; `same-site` and
   `cross-site` are rejected.
2. If `Origin` (or, when absent, `Referer`) is present, its host and port must equal the request's
   `Host`. The scheme is ignored because TLS is normally terminated in front of the app; default ports
   are treated as absent. `Origin: null` is rejected.
3. `TRUSTED_ORIGINS` lists exceptions for step 2 when a proxy rewrites `Host`. An entry with a scheme
   (`https://ui.example.com`) must match the full origin; an entry without one (`ui.example.com:8443`)
   matches the host and port with any scheme. Trusted origins do not override step 1.

A request that carries none of `Sec-Fetch-Site`, `Origin` and `Referer` is treated as a non-browser
client (curl, scripts) and passes this check; it still needs authentication and write authorization.
`POST /api/apply` also requires `Content-Type: application/json`.

### Host header handling

All authentication, authorization, CSRF and metrics decisions use the request path from the ASGI
scope, never a URL rebuilt from the `Host` or `X-Forwarded-Host` headers. (Older Starlette releases
derived `request.url.path` from `Host`, so a header such as `Host: victim/api/me?x=` could make the
guard look at a different path than the router; the upgrade fixes the library and the app no longer
depends on it. Regression tests cover malformed `Host` and `X-Forwarded-Host` values in header and JWT
mode.) As an additional layer set `ALLOWED_HOSTS` to the host names the dashboard is served under;
requests with any other `Host` are rejected with `400`, except `GET /healthz`. The app does not use
`X-Forwarded-Host`.

### Response headers and the CSP limitation

Every response carries a `Content-Security-Policy`, `X-Content-Type-Options: nosniff`,
`X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cross-Origin-Opener-Policy: same-origin` and a
restrictive `Permissions-Policy`; `/api/*` responses also carry `Cache-Control: no-store`. The default policy is:

```
default-src 'self'; script-src 'self' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data:;
font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'
```

**Known limitation:** `script-src` contains `'unsafe-eval'` because the vendored Alpine.js build evaluates
template expressions with `new Function`. That weakens the protection a CSP gives against cross-site
scripting. Inline scripts are not allowed. A policy without `unsafe-eval` needs a CSP-compatible Alpine
build and is on the [roadmap](ROADMAP.md). Replace the whole policy with `CONTENT_SECURITY_POLICY` if your
deployment needs something different.

### Other hardening

- Error responses carry a short message and a stable `code`, never exception text, kubeconfig details,
  Prometheus URLs or group lists. Details are logged on the server. For apply and delete failures the
  response includes the apiserver's `reason` and `message`.
- Every response carries an `X-Request-Id` header. A request's own `X-Request-Id` is kept when it is a
  short safe token (1 to 64 characters of `A-Z a-z 0-9 . _ -`) and replaced by a generated id otherwise.
  The id appears in the audit line and in the server log lines for blocked and failed requests.
- `/api/me` does not disclose `AUTH_ALLOWED_GROUPS` to callers who are not signed in (`allowedGroups`
  is empty). A signed-in user who is not allowed still gets the list, so the UI can say which groups
  grant access.
- `kind`, `name`, `namespace` and metrics `keys` parameters are validated against Kubernetes naming rules.
- `/api/refresh` acts at most once per second: it invalidates the cache (`ttl` mode) or wakes a
  failing informer's back-off (`watch` mode; a healthy informer is not interrupted).
- The request tester validates every input (see its limits) and never sends traffic. Regular expressions
  from route objects are run in a short-lived child process with time, CPU and count limits, so a
  catastrophic pattern cannot stall the server.
- The Prometheus label for the request path is the matched route template, so random URLs cannot create
  unlimited metric series.
- Dependencies are pinned with hashes (`code/requirements.txt`) and the base image is pinned by digest.

To report a vulnerability see [SECURITY.md](SECURITY.md).

## Supported gateway controllers

ListenerSets (`gateway.networking.k8s.io`, standard since Gateway API v1.7) are detected and reported
by `/api/capabilities`, but not yet displayed; see the [roadmap](ROADMAP.md).

The dashboard reads standard Gateway API objects (`gateway.networking.k8s.io`: `GatewayClass`, `Gateway`,
`HTTPRoute`, `GRPCRoute`, `TLSRoute`, `TCPRoute`; it tries `v1` first and falls back to `v1beta1` or
`v1alpha2`) plus core `Service` and `EndpointSlice`. It does not depend on a specific controller for that.

| | Controllers | What that means |
|---|---|---|
| Tested | **Envoy Gateway**, including its `SecurityPolicy`, `ClientTrafficPolicy` and `BackendTrafficPolicy` CRDs | Checked against a live cluster for this release (read-only paths). The default Prometheus queries target Envoy's per-cluster stats as exposed by Envoy Gateway |
| Used by the maintainers | Cilium Gateway API, Envoy AI Gateway (`AIGatewayRoute`, `BackendSecurityPolicy`) | Developed against clusters running them; not covered by automated tests |
| Should work | NGINX Gateway Fabric, Istio, Traefik, Kong, HAProxy, Contour, GKE Gateway, AWS Gateway controllers | The standard objects are read the same way and the UI recognises these controllers by name. Logos are shipped for Envoy, Cilium, Istio, Contour, Traefik, NGINX, Kong and HAProxy; GKE Gateway and AWS Gateway show a neutral icon. Policy views and the default Prometheus queries are Envoy-specific; for other controllers set your own `PROMETHEUS_QUERY_*` |

The automated tests (`pytest`) use a fake Kubernetes client, so no controller is exercised by CI.

## Scale and measured limits

Measured with the fake-cluster benchmark (`python benchmarks/bench_api.py`) on 300 namespaces, 200
Gateways, 5,000 routes with 3 rules, 5,000 Services and 2,000 policies (Ryzen 9 7950X3D, 125 GB,
Python 3.13). One browser, warm cache: namespace-scoped reads 1–5 ms, full-cluster views 5–560 ms
(`/api/graph` ≈ 0.56 s, 3.9 MB body); the first call after a cache expiry adds one conflicts
analysis (0.3–0.9 s). Peak memory per request under 65 MB, server process ~560 MB RSS. Ten
concurrent browsers: `/api/graph` p95 ≈ 1.8 s with a limited view and ≈ 10 s in `all` mode or with
200 ms reviews, `/api/routes` p95 0.7–5.7 s, `/api/gateways` p95
45–712 ms, `/api/me` over 700 req/s. Per-user decisions are cached 60 s and cost one round of
reviews per user: ~0.25 s cold with 5 ms reviews, ~8 s with 200 ms reviews (a review deadline can
leave parts of a cold user's first view hidden until the decision completes); `static` adds no
measurable cost.

## Metrics

`/metrics` exposes the dashboard's own HTTP metrics and the current state of the Gateway API objects,
read from the cached client at scrape time:

| Metric | Labels | Meaning |
|---|---|---|
| `gatewayapi_scrape_ok` | | 1 if the apiserver was reachable |
| `gatewayapi_gateways` | `health` | Gateways by health (`ok`, `warn`, `error`, `unknown`) |
| `gatewayapi_gatewayclasses` | `health` | GatewayClasses by health |
| `gatewayapi_routes` | `type`, `health` | Routes by type and health |
| `gatewayapi_policies` | `kind`, `health` | policies by kind and health |
| `gatewayapi_listeners_total` | | Gateway listeners |
| `gatewayapi_attached_routes_total` | | routes attached across all listeners |
| `gatewayapi_listener_certificate_expiry_seconds` | `namespace`, `gateway`, `listener`, `secret` | seconds until the cert-manager Certificate behind a listener's `certificateRef` expires (`notAfter`), negative once expired. Only for certificates that were found: a listener whose certificate is unknown has no series |
| `gatewayapi_resource_readable` | `resource` | 1 if the latest LIST of the resource succeeded (or its CRD is absent), 0 if it failed. `resource` is `<api group>/<plural>`, with `core` for the core group |
| `gatewayapi_list_failures_total` | `resource`, `class` | failed LISTs since the process started, by error class: `forbidden`, `unauthorized`, `server_error`, `timeout`, `rate_limited`, `connection`, `tls`, `client_error`, `other` |
| `gateway_api_ui_informer_synced` | `resource` | watch mode only: 1 once the resource has a first definitive answer, 0 while it is still warming |
| `gateway_api_ui_informer_objects` | `resource` | watch mode only: objects currently held in the store for the resource |
| `gateway_api_ui_informer_restarts_total` | `resource` | watch mode only: watch streams re-opened after a failure (a silent or broken stream), not counting normal re-watches |
| `gateway_api_ui_informer_last_sync_seconds` | `resource` | watch mode only: seconds since the store was last replaced from a full list. A scrape reads only in-process state and never calls the apiserver |
| `gatewayapi_ui_http_requests_total` | `method`, `path`, `status` | requests; `path` is the route template or `other` |
| `gatewayapi_ui_http_request_duration_seconds` | `method`, `path` | request latency |

By default `/metrics` is served on the main port, the one the chart's HTTPRoute and Ingress send user
traffic to. `--set metrics.separatePort=true` (env `METRICS_PORT`, port `metrics.port`, default `8081`)
serves `/metrics` and `/healthz` on a second container port and Service port that the route and
Ingress never reference; the main port then answers `404` for `/metrics`. The ServiceMonitor follows
the port in use and the chart's NetworkPolicy opens it. Probes keep using the main port (which still
serves `/healthz`); point them at `port: metrics` if you want them off it too. The second listener
serves nothing else and is not counted in the request metrics. The default changes in the next major
version.

Example alerts: `sum(gatewayapi_routes{health="error"}) > 0`,
`gatewayapi_listener_certificate_expiry_seconds < 14 * 86400` for a certificate that is close to expiry, and
`gatewayapi_resource_readable == 0` for a dashboard that has lost a permission. With the Prometheus Operator, enable the
ServiceMonitor with `--set metrics.serviceMonitor.enabled=true`.

`--set metrics.prometheusRule.enabled=true` renders a PrometheusRule with three alerts, scoped to the
release's Service and namespace and aggregated across replicas. `for`, `severity`, `labels` and
`extraRules` are configurable under `metrics.prometheusRule`.

| Alert | Fires when |
|---|---|
| `GatewayApiUiScrapeFailing` | `gatewayapi_scrape_ok` is 0: the dashboard cannot read the apiserver |
| `GatewayApiGatewaysInError` | any Gateway has `health="error"` |
| `GatewayApiRoutesInError` | any route has `health="error"` (one alert per route type) |

## API

JSON endpoints under `/api/*`, used by the single-page app. They are not a stable public API.

| Endpoint | Returns |
|---|---|
| `GET /api/me` | identity, `allowed`, `canWrite`, logout path; `allowedGroups` is empty for callers who are not signed in; with per-user visibility also `visibilityMode` and `visibleNamespaces` (null = whole cluster) |
| `GET /api/context` | connection mode, context, Kubernetes version, effective write state, `cacheMode` (`watch`, `ttl` or `bundle`); in watch mode also `warming` (null once warm) and, for a user who sees the whole cluster, `informers`, the state of each resource (`resource`, `synced`, `objects`, `restarts`, `lastEvent`, `lastSync`, `lastError`, `watch`); with `BUNDLE_FILE` set, `bundle` (scope, exportedAt, dashboardVersion, redacted, skipped count) and `metricsEnabled: false` |
| `GET /api/overview`, `/api/graph` | overview and topology (optional `namespace`) |
| `GET /api/routes`, `/api/gateways`, `/api/gatewayclasses`, `/api/policies` | filterable, sortable lists, see below |
| `GET /api/gateways` (certificates) | each listener that terminates TLS carries `certificates`, one entry per `certificateRef`: `state`, `health`, `issues`, `secret`, `certificate`, `names`, `issuer`, `notBefore`, `notAfter`, `secondsLeft`, `daysLeft`, `ready`, `covered` and a `message`. The Gateway carries `certHealth` and `certExpiry` (the nearest expiry, or why it is unknown). Additive: the Gateway's `health` is unchanged |
| `GET /api/object?kind=&name=&namespace=` | one object as JSON and YAML, plus its rolled-up `health`, `stale`, `generation` and `observedGeneration` (and `listenerConditions` and `certificates` by listener name for Gateways, `unreportedParents` for routes) |
| `GET /api/capabilities` | what the cluster serves: `bundle` (installed Gateway API version and channel, read from the CRD annotations; `null` when the CRDs cannot be read), `upstreamRelease` (the release the `channel` field refers to, currently v1.7.0), and per kind `version` (first served version found by probing, `null` when the CRD is missing or unreadable), `servedVersions` and `installedChannel` (from the CRD; `null` when unreadable), `channel` (`standard` for Gateway API kinds in the upstream release, `implementation` for Envoy Gateway / AI Gateway kinds); plus each GatewayClass's `supportedFeatures` |
| `GET /api/related?kind=&name=&namespace=` | neighbours with health. A backend carries a `note` when its state is "Service not found" (health `error`) or "Services could not be listed" (health `unknown`) |
| `GET /api/diagnostics` | per resource the dashboard lists: `state` (`ok`, `absent`, `forbidden`, `error`, `unknown`), `version` (served version, `null` if absent), `listAllowed` (`true`, `false`, or `null` when unknown), `lastSuccess`, `lastError` (`class`, HTTP `status`, time), `failingScopes`, and for a forbidden resource `rule` / `ruleYaml`; plus `summary` and `missingRulesYaml`, the rules to add to the ClusterRole. Probes with a one-item read, cached for `CACHE_TTL_SECONDS`. Same access as the other read endpoints |
| `GET /api/diagnostics?namespace=&redact=` | a diagnostics bundle for one namespace (or `?gateway=namespace/name` for one gateway) as one downloadable ZIP, see [Diagnostics bundles](#diagnostics-bundles). Exactly one of `namespace` and `gateway` is required; `redact` defaults to `true`. A scope that does not fit the limits is refused with `413` and a sentence that says how to narrow it. Exports are audit-logged like writes. Without `namespace` or `gateway` the endpoint returns the access ledger below. In watch mode the export form answers `503 warming_up` like the data routes until the cache is warm. In bundle mode every export request is refused with `400` (`code: bundle_read_only`) and the ledger answers from the export moment |
| `GET /api/trace?host=&path=&method=&scheme=&port=&header=Name:Value` | the request tester: every Gateway, listener and route considered with its verdict and reason, the winning rule, its backends (weight, share, ready endpoints) and the policies in effect, see below |
| `GET /api/conflicts?namespace=&type=` | conflicting and shadowed routes and overlapping listeners (findings with both objects, a stable `id` and the winner), see below. The same findings are folded into `/api/overview` (`problems`, `conflicts`), `/api/routes` (a `conflicts` count per route) and `/api/object` (`conflicts` for routes and Gateways) |
| `GET /api/metrics/routes`, `/api/metrics/route`, `/api/metrics/check` | Prometheus-backed route metrics and diagnostics |
| `POST /api/apply`, `DELETE /api/object` | write mode only. `POST /api/apply?dryRun=true` has the apiserver validate the manifest (server-side dry run) and changes nothing; it needs the same authorization and is audit-logged with a `(dry-run)` verb suffix |
| `POST /api/refresh` | drop the server-side cache (rate limited). In watch mode there is nothing to drop: it only interrupts a failing informer's back-off so the next try happens now; healthy informers are left alone |

Views built from lists carry `incomplete`: a list of `{resource, label, class, status}` for everything they
read whose latest LIST failed (empty when all is well). `/api/overview`, `/api/graph`, the list endpoints,
`/api/index`, `/api/related`, `/api/providers`, `/api/namespaces`, `/api/services` and `/api/ai/routes` have
it. `/api/object` answers `404` with `incomplete` instead of "object not found" when the kind could not be
listed. A missing CRD is not a gap; only a failed read is.

### List endpoints: status filter, sort, counts

`/api/routes`, `/api/gateways`, `/api/gatewayclasses` and `/api/policies` filter, count and sort on the
server, from the cached lists (no extra apiserver calls). All parameters are optional and validated
(`400` with `code: invalid_parameter`).

| Parameter | Values | Meaning |
|---|---|---|
| `status` | `error`, `warn`, `unknown`, `ok` | keep only these health values; repeat it or comma-separate: `?status=error,warn` |
| `sort` | `name`, `namespace`, `status`, `age` | without `sort` the existing order is kept (routes: namespace, name). `status` orders error, warn, unknown, ok, then namespace and name; `age` uses `createdAt` |
| `order` | `asc` (default), `desc` | for `age`, `asc` is **youngest first** and `desc` oldest first; items without a creation time are always last |
| `q` | text | case-insensitive substring of name or namespace (routes also match hostnames and parent/backend names, as before) |
| `limit`, `offset` | integers | routes: page size (default 100, max 1000) as before. The other lists return everything unless `limit` is given |
| `namespace`, `type` | | unchanged (`type` is routes only) |

Every list response carries `counts: {all, error, warn, unknown, ok}`, computed over the `namespace`, `type`
and `q` scope **before** the status filter (so filter chips can show how many of each exist), and `total`,
the number of items after all filters. Items carry `health` and `createdAt` (RFC 3339, from
`metadata.creationTimestamp`), plus `generation`, `observedGeneration` and `stale` (and `unreportedParents`
on routes). A stale item that would be `ok` is reported as `unknown`. Pagination applies after filtering and sorting.

### Request tester endpoint

`GET /api/trace` judges a described request against the cached objects of the whole cluster (the
namespace filter does not apply) and sends no traffic. It needs the same authentication and group
authorization as every other `/api/*` endpoint. Invalid input is `400` with `code: invalid_parameter`
and `detail: "invalid <parameter>"`.

| Parameter | Meaning and limits |
|---|---|
| `host` | required; a hostname (the port of a `host:port` is ignored, as the specification says), at most 253 characters |
| `path` | default `/`; must start with `/`, printable ASCII without spaces or `#`, at most 2048 characters. A `?query` part is parsed (at most 100 parameters) |
| `method` | default `GET`; one of GET, HEAD, POST, PUT, DELETE, CONNECT, OPTIONS, TRACE, PATCH |
| `scheme` | `http` (default) or `https`; selects HTTP or HTTPS listeners |
| `port` | optional listener port, 1 to 65535; without it every port is considered |
| `header` | repeatable `Name:Value`, at most 20, name at most 100 characters (token characters), value at most 1024 printable ASCII characters. `Content-Type: application/grpc` makes it a gRPC request, which is matched against GRPCRoutes only |

The response has `outcome` (`matched`, `no_rule`, `no_route`, `no_listener`, `no_gateway`), a `summary`,
`approximate`, `notes`, and per Gateway: its `listeners` (verdict `candidate` or `rejected` with a `code`
and `reason`), its `routes` (verdict `winner`, `outranked`, `no_match`, `not_evaluated` or `rejected`
with a `reason`; rule and match checks for attached routes) and the `winner` (listener, route, rule,
`precedence` values, `backends`, `filters`, `policies`). `otherRoutes` lists routes whose parent Gateway
does not exist. Regular expressions run in a short-lived child process (`python -I -S`) with a 0.1 s
timer per expression, a 1.5 s limit per request, at most 200 expressions and 512 characters per pattern;
a pattern that exceeds a limit is reported as not evaluated.

### Conflicts endpoint

`GET /api/conflicts` analyses the whole cluster from the cached objects and writes nothing. It needs
the same authentication and group authorization as every other `/api/*` endpoint. `namespace` and `type`
only narrow what is returned (a finding is kept when it names an object of that namespace); an unknown
`type` is `400` with `code: invalid_parameter`. The response has `findings`, `counts` (`total`,
`byType`, `bySeverity`), `truncated`, `skippedListeners`, `limits` and `types`. Each finding has a stable `id`, a
`type`, `severity` (`warn`, or `info` for an allowed listener overlap), `title`, `message`, `gateway`, `listeners`, `hostnames`, `objects`
(`kind`, `namespace`, `name`, `rule` and `match` as 0-based indexes, and a `role`: `winner`, `loser`,
`shadowed`, `shadowing`, `claims`, `listener`), `tester` (the `/api/trace` parameters of a request that
demonstrates it, or `null`) and, for listeners, `controller` with the agreement between the dashboard and
the controller's `Conflicted` condition (`agree`, `dashboard_only`, `controller_only`).

| Type | Meaning |
|---|---|
| `identical_match` | two rules on routes attached to the same listener with the same route hostname and the same match; `tieBreak` says which wins and why |
| `shadowed_rule` | a rule whose every match is lost to matches of other rules; narrow by design, see above |
| `cross_namespace_hostname` | one route hostname claimed by routes of two or more namespaces on a listener |
| `listener_overlap` | listeners of one Gateway on the same port: `conflict: true` (severity `warn`) for the same protocol and hostname or incompatible protocols (HTTPS and TLS may share a port); an overlap of hostnames that the specification allows is `conflict: false` with severity `info` (it stays in this endpoint only, and is not a problem, not counted in the overview or the badges) unless the controller reports it as `Conflicted=True`, which is a `warn` disagreement. Also reported alone when the controller says `Conflicted=True` and the dashboard finds no cause |
| `too_many_routes` | the listener has more attached routes than the limit, so its routes were not compared |

Limits: at most 2,000 attached routes are checked per listener (more produces one `too_many_routes`
finding), at most 1,000 findings are returned (`truncated` counts the rest; for a user with per-user
visibility it counts only the cuts on Gateways they can see), a hostname claim names at
most 10 routes and a shadowed rule at most 5 shadowing rules. Matching is linear in the number of
matches (canonical keys in a dictionary), so 2,000 routes on one listener are analysed in well under a
second. Routes that omit `hostnames` are grouped apart from routes that name the listener's hostname,
and a wildcard hostname is a different group from an exact one: the specification ranks the more
specific hostname before any match is looked at, so those rules never compete.

### Diagnostics bundles

`GET /api/diagnostics?namespace=team-a` returns the objects of one namespace as a ZIP.
`?gateway=team-a/gw` returns one Gateway with its class, the routes attached to it from any
namespace, the policies on them and the certificates its listeners use. The archive holds:

- `manifest.json`: the format version, the dashboard version and the Kubernetes server version it was
  made from, the time, the scope, object counts, what was removed, what could not be read and why,
  which certificates were read, how much was redacted, and the limits the export applied;
- `objects/`: one YAML file per object;
- `health.json`: the computed health with the conditions that carry the reasons;
- `services.json`: ready endpoints of the services in scope (`null`: no EndpointSlice was seen);
- `capabilities.json` and `config.json`: what the cluster serves, and which dashboard features are on.

These never enter a bundle, with or without redaction: `managedFields`, the last-applied annotation,
labels and annotations outside a short allow-list, Secret payloads, and values that are credentials
by their name or shape (an `Authorization` header in a filter, `Bearer …`, a user and password in a
URL). Server bookkeeping the views never render stays out too: `metadata.uid`,
`metadata.resourceVersion`, `metadata.finalizers` and the `uid` of an `ownerReferences` entry (the
owner's apiVersion, kind and name stay, so the relation is still readable).

With `redact=true`, the default, hostnames become `host-N.example`, addresses `192.0.2.N` or
`2001:db8::N`, mail addresses `user-N@mail.example` and namespaces `namespace-N`, also inside regular
expressions and status messages. One value has the same placeholder in every file, and the mapping is
not kept anywhere. **Names of objects, services and Secrets stay**, and so does free text: a
route called `payroll-migration` is still called that (only a name that equals a namespace
changes with it). Domains of known controllers and API groups
stay as well, and so do the label key `kubernetes.io/metadata.name` (a field name, not a host) and
an object's creation time and generation, from which the views judge ages and staleness. Read the
bundle before you send it to anyone.

A bundle holds at most 400 objects and 16 MiB; a bigger scope is refused with `413`. Every export is
in the audit log: who, which scope, redacted or not, size.

#### Opening a bundle

The same image opens a bundle without a cluster: start it with `BUNDLE_FILE=/path/bundle.zip` (see
[Open a diagnostics bundle](#open-a-diagnostics-bundle)). The dashboard then serves every read view
from the archive and shows a banner with scope, export time, dashboard version and redaction state.

- The archive is read as untrusted input: before anything is unpacked, the reader checks the file
  size (32 MiB), the entry count (500), each entry's unpacked size (16 MiB), the total (24 MiB) and
  the compression ratio against a zip bomb; entries must have the exact export names, without path
  parts, duplicates, encryption or links. YAML is parsed without anchors and aliases. A file that
  fails any check stops the start with one sentence, never a traceback.
- `formatVersion` in `manifest.json` must not be newer than this dashboard understands (version 1
  today); an older archive without the field still opens. A newer format is refused with a hint to
  update the dashboard.
- Objects the dashboard does not know (a newer kind, or a renamed resource) are skipped and counted
  in the banner data (`/api/context`, field `skipped`); the rest of the bundle still opens.
- The bundle holds the truth of the export moment: health, certificate expiry and ages are judged at
  the export time, and what was not exported (Services' specs, namespace labels, live metrics) says
  so instead of showing an empty cluster.
- The bundle mode never builds a Kubernetes client, so opening a file cannot reach a cluster; write
  endpoints refuse every request and `BUNDLE_FILE` together with `WRITE_ENABLED` refuses to start.

## Troubleshooting

**A view is empty, or every backend shows zero endpoints, but the objects exist.** Open **Diagnostics**
(`#/diagnostics`, `g` then `d`). A resource marked **Not allowed** is one the dashboard's ServiceAccount cannot
list: it looks like an empty list unless you check here. Views that depend on it show a banner naming it.
Copy the rules from "Missing permissions" into the ClusterRole the dashboard uses, press **Refresh**, and
Diagnostics turns green. With the Helm chart the ClusterRole already has them (`rbac.create=true`); if you
use your own, or `rbac.create=false`, the rules are the read rules from `deploy/rbac.yaml`.

| Diagnostics says | Meaning | What to do |
|---|---|---|
| Readable | the LIST works | nothing; if a view is still empty, there really is nothing there |
| Not allowed (HTTP 403) | RBAC refuses the LIST | add the printed rule; for a namespace-scoped install, the cluster-wide LIST will stay forbidden, which is expected, and the per-namespace views still work |
| Not installed | the CRD is absent | fine for optional kinds (policies, AI Gateway, TLS/TCP/UDP routes); install the CRDs for a required one |
| Missing (a required resource) | GatewayClass, Gateway or HTTPRoute CRD is absent | install the Gateway API CRDs |
| Error (`server_error`, `timeout`, `connection`) | the apiserver or the network failed | transient errors recover by themselves on the next read; if it persists check the apiserver and the NetworkPolicy |

**A listener certificate says "expiry unknown".** The dashboard reads cert-manager `Certificate` objects, not
Secrets, so it needs one for the Secret. "cert-manager not installed" means the `Certificate` CRD is absent;
"No Certificate found" means cert-manager has no Certificate with that `spec.secretName` in the Gateway's
namespace (a certificate issued by hand or by another tool); "Not allowed" means the ClusterRole lacks the
`certificates` rule shown in Diagnostics; "Not checked" is a reference to a Secret in another namespace. None
of these is a problem with the certificate itself.

In Topology a backend whose Service is **not found** is an error, and one whose Service state is **unknown**
means the Services (or EndpointSlices) could not be listed, which says nothing about the route itself.

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) for the full workflow.

```bash
uv venv --python 3.13 && . .venv/bin/activate
uv pip install --require-hashes -r code/requirements.txt -r code/requirements-dev.txt
ruff check .
pytest                      # the chart tests need helm on the PATH
node --check code/static/app.js
helm lint charts/gateway-api-ui
```

The backend is Python 3.13 with FastAPI and the official Kubernetes client. The frontend is a static
single-page app (Alpine.js, vendored, and Lucide icon files) with handwritten CSS and no build step.

## License

[Apache License 2.0](LICENSE). Copyright 2026 The Liftway Authors; see [NOTICE](NOTICE). Bundled
third-party material is listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
