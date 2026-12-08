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
authentication and authorization (`AUTH_MODE=jwt` and `headers`), write-mode authorization, request
validation, cross-site request protection and information disclosure through the API.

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
