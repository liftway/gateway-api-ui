# Contributing to Gateway API UI

Thanks for helping improve Gateway API UI. This guide covers the local setup, the checks every change
must pass and how changes reach `main`. By participating you agree to the
[Code of Conduct](CODE_OF_CONDUCT.md).

## Development setup

Requirements: Python 3.13, [uv](https://docs.astral.sh/uv/), Node.js (only for `node --check`),
[Helm](https://helm.sh/) 3 or 4 (for the chart tests), and `git` with commit signing configured.
A cluster is optional: the test suite uses a fake Kubernetes client.

```sh
git clone https://github.com/liftway/gateway-api-ui.git
cd gateway-api-ui
uv venv --python 3.13 && . .venv/bin/activate
uv pip install --require-hashes -r code/requirements.txt -r code/requirements-dev.txt
make dev                  # http://127.0.0.1:8000, uses your current kubeconfig context
```

Common targets live in the [Makefile](Makefile): `make dev`, `make test`, `make lint`,
`make lock`. To try write mode against a disposable cluster use `make dev-write` (no authentication;
never against a shared cluster).

The frontend in `code/static/` has no build step: edit the files and reload.

## Checks

Run these before opening a pull request. CI runs the same checks and they are required for merge.

```sh
ruff check .
pytest                                # includes the Helm chart tests (needs helm)
node --check code/static/app.js
helm lint charts/gateway-api-ui
uvx pip-audit -r code/requirements.txt
```

Add tests for behaviour changes. Security-relevant code (authentication, authorization, write mode,
validation, what the API returns) needs tests for the failure paths too, not only the happy path.

## Dependencies

Direct runtime dependencies are listed in `code/requirements.in`; test and lint tools in
`code/requirements-dev.in`. The `.txt` files are generated, fully pinned and hash-locked. Never edit
them by hand. After changing a `.in` file, regenerate both:

```sh
uv pip compile code/requirements.in --generate-hashes --python-version 3.13 \
    --upgrade --output-file code/requirements.txt
uv pip compile code/requirements-dev.in --generate-hashes --python-version 3.13 \
    --upgrade --output-file code/requirements-dev.txt
```

(`make lock` runs both.) The Docker image installs with `pip install --require-hashes --only-binary=:all:`,
so every dependency needs a wheel. The final image is built in two stages and ships without `pip`, `setuptools` or `wheel`. The base image in the `Dockerfile` is pinned by digest; Dependabot
proposes updates for it, for the Python packages and for the GitHub Actions (also pinned by commit SHA).

### Refreshing the base image

The `Dockerfile` pins `python:3.13-slim-trixie` by digest, and the runtime stage also runs
`apt-get upgrade` so Debian security fixes published after that digest are included. To refresh the digest
by hand: `docker buildx imagetools inspect python:3.13-slim-trixie` (use the top-level `Digest`), edit the
`BASE` argument, rebuild and run the scan locally:

```sh
docker build -t gateway-api-ui:test .
docker run --rm -v /var/run/docker.sock:/var/run/docker.sock aquasec/trivy:0.77.0 image \
  --severity CRITICAL,HIGH --ignore-unfixed --exit-code 1 gateway-api-ui:test
```

Dependabot proposes digest bumps weekly. The scheduled **Security** workflow (Mondays) rebuilds the image
and scans it, so a newly published fix for an OS package shows up as a failing run; a rebuild (which re-runs
`apt-get upgrade`) or a digest bump clears it.

## Commit messages and pull requests

- Use [Conventional Commits](https://www.conventionalcommits.org/): `feat`, `fix`, `perf`, `docs`,
  `chore`, `ci`, `build`, `refactor`, `test`, with an optional scope. Mark breaking changes with `!` or a
  `BREAKING CHANGE:` footer. Write the subject in the imperative mood.
- **Commits must be signed** (GPG or SSH). Unsigned commits are not merged.
- Keep a pull request focused, link the issue it closes and describe how you tested it. Fill in the
  pull request template, including the security impact.
- Never push directly to `main`; open a pull request from a branch (`feat/...`, `fix/...`).
- Do not commit secrets, kubeconfigs, tokens or personal data. Secret scanning (gitleaks) runs on every
  pull request.
- A maintainer merges after an approving review from a code owner ([CODEOWNERS](.github/CODEOWNERS)),
  with all checks green. Do not merge your own pull request.
- For changes to authentication, authorization, write mode or the API surface, open an issue first and
  agree on the design.

## Releases

Maintainers cut releases:

1. Update `CHANGELOG.md` and bump `version` and `appVersion` in `charts/gateway-api-ui/Chart.yaml` (and
   the image tag in `deploy/deployment.yaml`) in a pull request.
2. After it is merged, the **Release charts** workflow publishes the chart to the Helm repository on
   the `gh-pages` branch (`https://liftway.github.io/gateway-api-ui`) when `version` has no release yet.
3. Push a signed tag `vX.Y.Z` that equals `appVersion`. The **Release image** workflow refuses a tag that
   does not match, builds a multi-arch image, pushes it to `ghcr.io/liftway/gateway-api-ui` with SBOM and
   provenance attestations and signs it with cosign (keyless).

## Security

Do not report vulnerabilities in public issues. See [SECURITY.md](SECURITY.md).
