# Base image pinned by digest (python:3.13-slim-trixie). Dependabot (docker
# ecosystem) proposes digest bumps; keep the tag comment in sync when it does.
FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

ENV APP_DIR=/opt/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR ${APP_DIR}

# Hash-locked, wheels only: nothing is compiled, so no build tools are needed (and
# none are installed) in the image.
COPY code/requirements.txt .
RUN pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements.txt \
    && rm requirements.txt

COPY code/ ${APP_DIR}

# Run as an unprivileged user (pairs with the chart's restricted securityContext).
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin appuser \
    && chown -R appuser:appuser ${APP_DIR}
USER 10001

EXPOSE 8000

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
