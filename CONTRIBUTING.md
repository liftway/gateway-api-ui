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

Merging a version bump **is** the release. There is nothing to tag or run by hand.

1. In a pull request, bump `version` and `appVersion` in `charts/gateway-api-ui/Chart.yaml` (they must
   be equal and `MAJOR.MINOR.PATCH`), the image tag in `deploy/deployment.yaml` and the README example,
   `DASHBOARD_VERSION` in `code/version.py`,
   and add a `## <version> - YYYY-MM-DD` section to `CHANGELOG.md` (it becomes the GitHub Release
   notes). The **release guard** check in CI fails the pull request if any of that is inconsistent or the tag
   `v<version>` already exists. Run it locally with
   `git show origin/main:charts/gateway-api-ui/Chart.yaml > /tmp/base.yaml && python3 scripts/release_tools.py guard --base /tmp/base.yaml`.
2. After the pull request is merged, the **Release** workflow runs on `main`, one job after the other:
   **plan** (reads the version, validates the changelog, checks which tags exist) → **image** (multi-arch
   build, push to `ghcr.io/liftway/gateway-api-ui` as `<version>`, `<major>.<minor>` and `latest`, SBOM and
   provenance, keyless cosign signature, pull-by-digest check) → **release** (annotated tag `v<version>` on
   the merged commit and a GitHub Release with the changelog notes) → **chart** (chart-releaser publishes the
   chart to the `gh-pages` Helm repository). A job runs only if the previous one succeeded, so the chart is
   never published before its image. The workflow never pushes to `main`.
3. The workflow does nothing when both the tag `v<version>` and the chart tag `gateway-api-ui-<version>`
   exist, so ordinary merges to `main` are no-ops.

**Dry run.** Run it on any branch to see what would happen without publishing anything (the image is
built for both platforms but not pushed, the release notes and the packaged chart are shown in the run
summary):

```sh
gh workflow run release.yml --ref <branch>            # dry_run defaults to true
gh run watch
```

**A real manual run** (only from `main`): `gh workflow run release.yml --ref main -f dry_run=false`.
Add `-f force=true` to release although the tags exist.

**Recovering from a failed release.** Re-run the failed workflow run (or dispatch it as above). Every
step tolerates work that is already done: an existing image tag is reused, never rebuilt (its digest must
still be what the tag resolves to), an existing git tag or GitHub Release is kept, and chart-releaser skips
existing chart releases. If the image job failed, fix the cause and re-run; nothing after it ran. A tag
created by hand is ignored by the workflow (pushing a tag triggers nothing); if you pushed one by mistake,
delete it (`git push origin :refs/tags/v<version>`) before the merge, or the release guard fails the pull
request.

**What is signed.** The image is signed with cosign (keyless) and carries SBOM and provenance
attestations. The tag `v<version>` is created by the workflow with the repository token, so it is an
annotated tag but **not** GPG or SSH signed; the commit it points to is the signed merge commit on `main`.
Verify releases through the image signature (see [SECURITY.md](SECURITY.md)).

## Security

Do not report vulnerabilities in public issues. See [SECURITY.md](SECURITY.md).
