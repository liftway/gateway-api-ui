# Base image pinned by digest (python:3.13-slim-trixie). Dependabot (docker
# ecosystem) proposes digest bumps; see CONTRIBUTING for how to refresh it by hand.
ARG BASE=python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

# ---------------------------------------------------------------------------
# Stage 1: install the locked dependencies into /install (needs pip, never shipped)
# ---------------------------------------------------------------------------
FROM ${BASE} AS build

ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY code/requirements.txt /tmp/requirements.txt
# Hash-locked, wheels only: nothing is compiled, so no build tools are needed.
RUN pip install --require-hashes --only-binary=:all: --prefix=/install -r /tmp/requirements.txt

# ---------------------------------------------------------------------------
# Stage 2: runtime image
# ---------------------------------------------------------------------------
FROM ${BASE}

ENV APP_DIR=/opt/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# One cleaned-up layer:
#  * apt-get upgrade pulls Debian security fixes published after the pinned base
#    digest was built (OpenSSL, zstd, ...). The result therefore depends on the build
#    date; the weekly Trivy scan flags a new fix, a rebuild picks it up.
#  * pip, setuptools, wheel and ensurepip are removed: the app never installs anything
#    at runtime, and pip's vendored copies (urllib3, msgpack, ...) only add findings.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get -y --no-install-recommends upgrade \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* \
    && rm -rf /usr/local/lib/python3.13/site-packages/pip* \
              /usr/local/lib/python3.13/site-packages/setuptools* \
              /usr/local/lib/python3.13/site-packages/pkg_resources \
              /usr/local/lib/python3.13/site-packages/wheel* \
              /usr/local/lib/python3.13/ensurepip \
              /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.13

COPY --from=build /install /usr/local

WORKDIR ${APP_DIR}
COPY code/ ${APP_DIR}

# Run as an unprivileged user (pairs with the chart's restricted securityContext).
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin appuser \
    && chown -R appuser:appuser ${APP_DIR}
USER 10001

EXPOSE 8000

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
