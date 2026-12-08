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

The overview lists broken routes together with the exact condition reason behind each one:

![Overview with problem detection](images/gateway-api-ui-1.png)

The route list in the dark theme, with hostnames, parents, rules and backends:

![Routes in the dark theme](images/gateway-api-ui-2.png)

The topology view follows a request from GatewayClass to Gateway, Route and backend Service:

![Topology](images/gateway-api-ui-3.png)

## Features

- **Overview**: object counts, a health summary and a list of problems that surfaces the
  `Accepted`, `Programmed` and `ResolvedRefs` condition reasons behind a broken object.
- **Gateways**: listeners (host, port, protocol, TLS), addresses, attached-route counts and
  per-listener status.
- **Routes** (HTTPRoute, GRPCRoute, TLSRoute, TCPRoute): hostnames, matches, filters, weighted
  backends and resolved-reference status. The list is paginated and searchable on the server,
  so it stays usable with a thousand routes.
- **Topology**: GatewayClass, Gateway, Route and Backend as a graph, with live endpoint counts
  taken from EndpointSlices (it catches "the route is fine but has zero endpoints").
- **Detail drawer** per object: status conditions, related objects (parents, routes, backends,
  policies, each with its own health) and the raw YAML, with copy buttons for the YAML and a
  `kubectl get` command.
- **Policies**: Envoy Gateway `SecurityPolicy`, `ClientTrafficPolicy` and
  `BackendTrafficPolicy`, and Envoy AI Gateway `BackendSecurityPolicy`, with resolved targets and
  status. `AIGatewayRoute` objects have their own view.
- Optional CRDs (policies, AI Gateway, TLSRoute/TCPRoute) are detected; a missing CRD hides the
  section instead of producing an error.
- **Command palette** (Ctrl/Cmd+K) to jump to any gateway, route or policy in any namespace.
- **Traffic metrics** (optional): requests per second, p95 latency and error rate per route from
  Prometheus.
- **Write mode** (optional, off by default): create, edit and delete Gateway API objects from a
  form or a YAML editor, restricted to a configurable group of users.
- **Prometheus `/metrics`** with the dashboard's own HTTP metrics and the live health of your
  Gateway API objects, so you can alert on "a route went unhealthy".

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
  -e KUBECONFIG=/home/appuser/.kube/config ghcr.io/liftway/gateway-api-ui:2.0.0
```

Mounting a kubeconfig gives the container your credentials; prefer a read-only kubeconfig for a
dedicated ServiceAccount.

## Configuration

Everything is configured with environment variables. The Helm chart exposes the same settings
as values (right-hand column of each table).

### General

| Variable | Default | Chart value | Purpose |
|---|---|---|---|
| `KUBE_CONTEXT` | current context | | kubeconfig context (local mode only) |
| `KUBECONFIG` | `~/.kube/config` | | kubeconfig path (local mode only) |
| `CACHE_TTL_SECONDS` | `5` | `config.cacheTtlSeconds` | server-side cache TTL for apiserver reads |
| `CLUSTER_NAME` | `in-cluster` | `config.clusterName` | label shown in the UI when running in a pod |
| `LOG_LEVEL` | `INFO` | `config.logLevel` | log verbosity |
| `API_DOCS_ENABLED` | `false` | `config.apiDocsEnabled` | serve OpenAPI and Swagger UI at `/api/docs` (Swagger UI loads scripts from a CDN, which the default CSP blocks) |
| `CONTENT_SECURITY_POLICY` | strict default, see below | `config.contentSecurityPolicy` | replace the `Content-Security-Policy` header |
| `ALLOWED_HOSTS` | empty (any) | `config.allowedHosts` | comma-separated Host header values the app accepts (`dash.example.com`, `*.example.com`); other requests get `400`. `/healthz` is exempt so kubelet probes keep working. See [Host header](#host-header-handling) |
| `TRUSTED_ORIGINS` | empty | `config.trustedOrigins` | extra origins allowed to send write requests, see [CSRF](#csrf-and-cross-site-requests) |

### Authentication and authorization

| Variable | Default | Chart value | Purpose |
|---|---|---|---|
| `AUTH_ENABLED` | `false` | `auth.enabled` | turn authentication and group authorization on |
| `AUTH_MODE` | `headers` | `auth.mode` | `headers` or `jwt` (only used when auth is enabled). `jwt` requires `AUTH_ENABLED=true`, otherwise the app refuses to start |
| `AUTH_ALLOWED_GROUPS` | empty | `auth.allowedGroups` | groups allowed to use the dashboard; empty means any authenticated user |
| `AUTH_WRITE_GROUPS` | empty | `auth.writeGroups` | groups allowed to modify objects; **empty means nobody** |
| `AUTH_LOGOUT_PATH` | `/logout` | `auth.logoutPath` | path the gateway intercepts to end the session (used for the logout link) |
| `AUTH_NAME_HEADER` | `X-Auth-Request-User` | `auth.headers.name` | header mode: display name |
| `AUTH_USERNAME_HEADER` | `X-Auth-Request-Preferred-Username` | `auth.headers.username` | header mode: user name |
| `AUTH_EMAIL_HEADER` | `X-Auth-Request-Email` | `auth.headers.email` | header mode: e-mail |
| `AUTH_GROUPS_HEADER` | `X-Auth-Request-Groups` | `auth.headers.groups` | header mode: groups (JSON array, base64 JSON array, or a comma-separated list) |
| `AUTH_JWT_JWKS_URL` | none | `auth.jwt.jwksUrl` | jwt mode, required: HTTPS URL of the JWKS document |
| `AUTH_JWT_ISSUER` | none | `auth.jwt.issuer` | jwt mode, required: expected `iss` |
| `AUTH_JWT_AUDIENCE` | empty | `auth.jwt.audience` | jwt mode: accepted `aud` values (comma-separated); empty means not checked |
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

### Prometheus (optional)

| Variable | Default | Chart value | Purpose |
|---|---|---|---|
| `PROMETHEUS_URL` | empty | `prometheus.url` | `http://` or `https://` base URL; enables route metrics. Anything else disables the integration. Do not put credentials in it |
| `PROMETHEUS_CA_FILE` | empty | `prometheus.caFile` | CA bundle for an HTTPS Prometheus (default: the certifi bundle). TLS verification cannot be turned off |
| `PROMETHEUS_BEARER_TOKEN_FILE` | empty | `prometheus.bearerTokenFile` | file with a bearer token, re-read on every request and only sent over HTTPS |
| `PROMETHEUS_QUERY_RPS`, `PROMETHEUS_QUERY_P95`, `PROMETHEUS_QUERY_ERROR_RATE` | Envoy Gateway defaults | `prometheus.queries.*` | PromQL templates (`{range}` and `{clusters}` are substituted) |
| `PROMETHEUS_CLUSTER_REGEX` | `^httproute/(?P<ns>[^/]+)/(?P<name>[^/]+)` | `prometheus.clusterRegex` | maps a series label to a route |
| `PROMETHEUS_TIMEOUT_SECONDS`, `PROMETHEUS_RATE_WINDOW`, `PROMETHEUS_GROUP_LABEL` | `6`, `5m`, `envoy_cluster_name` | | timeouts and query tuning |

The chart additionally has `networkPolicy.*`, `ingress.*`, `httpRoute.*`, `metrics.serviceMonitor.*`,
`autoscaling.*`, `extraEnv`, `extraVolumes` and `extraVolumeMounts`; see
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
(TLS certificate references are shown by name only). The raw object view drops `managedFields` and
the `kubectl.kubernetes.io/last-applied-configuration` annotation. If that visibility is too broad
for your cluster, restrict who can reach the dashboard with `AUTH_ALLOWED_GROUPS`.

### Authentication modes

Authentication is off by default. Turn it on with `AUTH_ENABLED=true` and choose a mode.

**`jwt`: the app verifies the token.** Every `/api/*` request must carry a bearer JWT. The app checks
the signature against the keys in `AUTH_JWT_JWKS_URL`, requires `exp`, checks the issuer and
(optionally) the audience, and accepts only asymmetric algorithms: `none` and the `HS*` family are
never accepted, which also rules out the "sign with the public key as an HMAC secret" attack. The
JWKS is fetched over HTTPS with a timeout and cached; a token with an unknown `kid` triggers at most
one refresh per 30 seconds. If the keys cannot be fetched, requests fail with `503`, never open. Because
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

`/healthz`, `/metrics` and the static files stay open (for probes, Prometheus and the single-page app);
`/api/me` always answers so the UI can show its "access denied" screen. `/metrics` exposes counts of
objects by health, not their names. A failed authorization answers `403` without echoing the caller's
groups.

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
- every attempt is logged at INFO on the `gateway-api-ui.audit` logger as one JSON line with actor,
  verb, kind, namespace, name and result. Manifest contents are never logged;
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
- `kind`, `name`, `namespace` and metrics `keys` parameters are validated against Kubernetes naming rules.
- `/api/refresh` invalidates the cache at most once per second.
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
| Should work | NGINX Gateway Fabric, Istio, Traefik, Kong, HAProxy, Contour, GKE Gateway, AWS Gateway controllers | The standard objects are read the same way and the UI recognises these controllers by name for the provider badge. Policy views and the default Prometheus queries are Envoy-specific; for other controllers set your own `PROMETHEUS_QUERY_*` |

The automated tests (`pytest`) use a fake Kubernetes client, so no controller is exercised by CI.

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
| `gatewayapi_ui_http_requests_total` | `method`, `path`, `status` | requests; `path` is the route template or `other` |
| `gatewayapi_ui_http_request_duration_seconds` | `method`, `path` | request latency |

Example alert: `sum(gatewayapi_routes{health="error"}) > 0`. With the Prometheus Operator, enable the
ServiceMonitor with `--set metrics.serviceMonitor.enabled=true`.

## API

JSON endpoints under `/api/*`, used by the single-page app. They are not a stable public API.

| Endpoint | Returns |
|---|---|
| `GET /api/me` | identity, `allowed`, `canWrite`, logout path |
| `GET /api/context` | connection mode, context, Kubernetes version, effective write state |
| `GET /api/overview`, `/api/graph` | overview and topology (optional `namespace`) |
| `GET /api/routes`, `/api/gateways`, `/api/gatewayclasses`, `/api/policies` | filterable, sortable lists, see below |
| `GET /api/object?kind=&name=&namespace=` | one object as JSON and YAML, plus its rolled-up `health` (and `listenerConditions` for Gateways) |
| `GET /api/capabilities` | what the cluster serves: `bundle` (installed Gateway API version and channel, read from the CRD annotations; `null` when the CRDs cannot be read), `upstreamRelease` (the release the `channel` field refers to, currently v1.7.0), and per kind `version` (first served version found by probing, `null` when the CRD is missing or unreadable), `servedVersions` and `installedChannel` (from the CRD; `null` when unreadable), `channel` (`standard` for Gateway API kinds in the upstream release, `implementation` for Envoy Gateway / AI Gateway kinds); plus each GatewayClass's `supportedFeatures` |
| `GET /api/related?kind=&name=&namespace=` | neighbours with health |
| `GET /api/metrics/routes`, `/api/metrics/route`, `/api/metrics/check` | Prometheus-backed route metrics and diagnostics |
| `POST /api/apply`, `DELETE /api/object` | write mode only. `POST /api/apply?dryRun=true` has the apiserver validate the manifest (server-side dry run) and changes nothing; it needs the same authorization and is audit-logged with a `(dry-run)` verb suffix |
| `POST /api/refresh` | drop the server-side cache (rate limited) |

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
`metadata.creationTimestamp`). Pagination applies after filtering and sorting.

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
single-page app (Alpine.js and Lucide, vendored) with handwritten CSS and no build step.

## License

[Apache License 2.0](LICENSE). Bundled third-party material is listed in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
