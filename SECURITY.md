# Security Policy

## Supported versions

| Version | Supported |
| ------- | --------- |
| 2.x     | Yes       |
| < 2.0   | No        |

Only the latest release of the latest supported minor version receives security fixes. Version
2.0.0 contains the first round of security hardening; if you run 1.x, please upgrade (see the
[changelog](CHANGELOG.md) for migration steps).

## Reporting a vulnerability

Please report vulnerabilities privately. **Do not open a public issue or pull request.**

Use GitHub's private vulnerability reporting: open the repository's **Security** tab, choose
**Report a vulnerability** (Security Advisories) and describe:

- the affected version and component (backend, Helm chart, container image);
- steps to reproduce or a proof of concept;
- the impact you expect.

Never include real credentials, tokens or production data in a report.

## What to expect

| Step | Target |
| ---- | ------ |
| Acknowledgement of your report | within 3 business days |
| Initial assessment (severity, affected versions) | within 10 business days |
| Fix or mitigation for confirmed critical or high issues | within 30 days |
| Fix or mitigation for medium and low issues | next scheduled release |

These are targets, not guarantees. We keep you informed about progress.

## Disclosure policy

We follow coordinated disclosure. We ask you not to disclose the issue publicly until a fix is
released or 90 days have passed since the report, whichever comes first; we can agree on a different
timeline when needed. Fixes are published as a GitHub Security Advisory (with a CVE where
appropriate) and in the release notes. We credit reporters who want credit.

## Scope

In scope: the code in this repository, the published container image and the Helm chart, including
authentication and authorization (`AUTH_MODE=jwt` and `headers`), write-mode authorization, per-user
namespace visibility (`AUTH_VISIBILITY=access-review` and `static`: a user must not learn, in any
response, the names or contents of objects in namespaces outside their answer), request
validation, cross-site request protection and information disclosure through the API. A visibility
decision is memoised only for the duration of the request that asked for it (its execution context)
and is keyed to that request's principal, so it is never served to another request or another user;
`POST /api/refresh` drops it together with the resolver's cache.

The default watch-mode cache changes where the listed objects live: one informer per resource (a
paged LIST, then a WATCH stream) keeps them in the dashboard process's memory, as the TTL cache
before it also did. It grants no new API access — the ClusterRole already allowed `list` and
`watch` — and it never reads Secrets. The metrics endpoint reads only this in-process state; a
scrape does not call the Kubernetes API.

Kubernetes does not end a watch that is already open when a role is taken away. When the dashboard's
ServiceAccount loses a read, objects of that kind therefore stay visible until its watch is opened
again, at most six minutes later; then they are removed. Restart the pod to make it effective at once.
This concerns the ServiceAccount only: what a signed-in user may see is decided per user, as above.

### Diagnostics bundles

The diagnostics bundle (`GET /api/diagnostics?namespace=…` or `?gateway=namespace/name`) is made to
leave the cluster, so it discloses information by design. Anyone who may read the dashboard may
export one; it holds nothing the dashboard does not show them already.

- Always removed: `managedFields`, the last-applied annotation, labels and annotations outside the
  allow-list, Secret payloads, environment variables, and values that are credentials by their name
  or shape. Also removed as server bookkeeping the dashboard never renders: `metadata.uid`,
  `metadata.resourceVersion`, `metadata.finalizers` and the `uid` of an `ownerReferences` entry (the
  owner's apiVersion, kind and name stay). The manifest counts every removal.
- Redacted by default: hostnames, IP addresses, mail addresses and namespaces. The mapping is not
  part of the archive and is not kept on the server.
- Not redacted: names of objects, services and Secrets, and free text; also the label key
  `kubernetes.io/metadata.name` (a field name, not a host) and an object's creation time and
  generation, from which the views judge ages and staleness. Redaction finds patterns and
  is not a guarantee: read a bundle before you send it.
- Exports are in the audit log (who, scope, redacted or not, size), and so are refusals because of
  the size.

A hostname, an address or a credential that a redacted bundle still carries is a vulnerability: please
report it.

### Opening a diagnostics bundle

`BUNDLE_FILE=/path/bundle.zip` starts the dashboard on a bundle instead of a cluster. The file is
treated as untrusted input:

- The reader applies every limit **before** unpacking: file size (32 MiB), entry count (500), per-entry
  and total unpacked size (16 MiB / 24 MiB) while streaming, and a compression-ratio cap against zip
  bombs. Only entry names of the export layout are accepted, without path parts, duplicates,
  encryption flags or links; YAML is parsed without anchors and aliases.
- A rejected file stops the start with one sentence on stderr and exit code 1; it is never served to
  the browser.
- Bundle mode never constructs a Kubernetes client, so opening a file cannot touch a cluster; the
  app refuses to start with `WRITE_ENABLED` set, and export endpoints answer `400`.
- Opening a bundle needs no cluster credentials. The file itself is the sensitivity: a redacted
  bundle carries placeholders, an unredacted one carries real names, hostnames and addresses — handle
  both like the data they hold.

### Per-user namespace visibility

For `AUTH_VISIBILITY=access-review` and `static`, a user must not learn, in any response, the names
or contents of objects in namespaces outside their answer. The guarantees behind that sentence:

- Lists, counts, the graph, the tester and conflict findings are filtered per user; a hidden object
  answers `404`, the same as one that does not exist. Responses carry no hidden names, and a
  placeholder where a hidden name would appear.
- The `truncated` count of the conflict analysis covers only findings cut on Gateways the user can
  see; the whole-cluster number would report activity in hidden namespaces.
- A diagnostics bundle for a namespace the user cannot see is identical to one for a namespace that
  does not exist, so exports are no existence oracle.
- Group names — in the allow-list, the write groups and the static map — match ASCII
  case-insensitively and ignore a leading `/`; a token group spelled with a Unicode look-alike
  character does not match a configured name, so it cannot pass a gate or receive namespaces.
- The per-informer state table in `/api/context` (object counts, error classes) is served only to a
  user who sees the whole cluster; a limited user gets the connection facts and the warm-up flag.
- The `503 warming_up` body that read endpoints answer while the cache warms up carries counts only
  (how many of the resources have a first answer), never resource names or error classes, so it is
  the same for every user.

Two coarse side channels are inherent to the design and accepted, not hidden: the response time of
the whole-cluster conflict analysis grows with the cluster, not only with what the user can see, and
`/metrics` reports whole-cluster counts (no names) for Prometheus. Both are documented in the README.

Out of scope:

- vulnerabilities in third-party software that are not caused by how this project uses it (report
  those upstream);
- findings that require a pre-compromised cluster, node or administrator account;
- header-mode identity spoofing by a pod that can reach the Service directly **when the documented
  NetworkPolicy or equivalent isolation has been deliberately disabled**: that risk is documented
  in the [security model](README.md#authentication-modes). Spoofing that works despite the
  isolation described there is in scope;
- the `'unsafe-eval'` entry in the default Content-Security-Policy, a known and documented limitation
  ([roadmap](ROADMAP.md));
- denial of service by an authenticated user with write access, and volumetric network attacks;
- missing security headers on deployments that replaced the default policy with
  `CONTENT_SECURITY_POLICY`.

## Verifying releases

Release images are published to `ghcr.io/liftway/gateway-api-ui`, signed with cosign (keyless) and
carry SBOM and provenance attestations. The workflow that publishes a release is `release.yml` (images up to
2.1.0 were signed by `release-image.yml`; use `release(-image)?\.yml` in the identity pattern to verify
those too). The git tag `v<version>` is created by that workflow and is not itself signed:

```sh
cosign verify ghcr.io/liftway/gateway-api-ui:<version> \
  --certificate-identity-regexp '^https://github.com/liftway/gateway-api-ui/\.github/workflows/release\.yml@' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```
