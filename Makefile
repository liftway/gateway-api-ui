# gateway-api-ui - dev & build helpers.
# The frontend is build-free (handcrafted CSS + vendored Alpine/Lucide), so there
# is no Node/Tailwind step: just run the FastAPI app.

IMAGE ?= gateway-api-ui:dev
PORT  ?= 8000
FILE  ?=

# Optional runtime config, passed through to the app. Examples:
#   make dev PROMETHEUS_URL=http://localhost:9090
#   make dev-write          # write mode WITHOUT authentication (local use only)
#   make open-bundle FILE=diag-team-a.zip   # open a diagnostics bundle, no cluster
PROMETHEUS_URL ?=
RUN_ENV = PROMETHEUS_URL=$(PROMETHEUS_URL)

.PHONY: install install-dev lock dev dev-write open-bundle run test lint docker deploy undeploy

install:           ## install runtime deps (hash-checked) into the current environment
	pip install --require-hashes -r code/requirements.txt

install-dev:       ## install runtime + test/lint deps (hash-checked)
	pip install --require-hashes -r code/requirements.txt -r code/requirements-dev.txt

lock:              ## regenerate the hash-locked requirement files (needs uv)
	uv pip compile code/requirements.in --generate-hashes --python-version 3.13 \
		--upgrade --output-file code/requirements.txt
	uv pip compile code/requirements-dev.in --generate-hashes --python-version 3.13 \
		--upgrade --output-file code/requirements-dev.txt

dev:               ## run locally with autoreload (read-only)
	cd code && $(RUN_ENV) uvicorn app:app --reload --host 127.0.0.1 --port $(PORT)

dev-write:         ## run locally with write mode and NO authentication - only against a disposable cluster
	cd code && WRITE_ENABLED=true WRITE_ALLOW_UNAUTHENTICATED=true $(RUN_ENV) \
		uvicorn app:app --reload --host 127.0.0.1 --port $(PORT)

open-bundle:       ## open a diagnostics bundle instead of a cluster: make open-bundle FILE=diag-team-a.zip
	@if [ -z "$(FILE)" ] || [ ! -f "$(FILE)" ]; then \
		echo "usage: make open-bundle FILE=path/to/bundle.zip"; exit 2; fi
	cd code && BUNDLE_FILE=$(realpath $(FILE)) uvicorn app:app --host 127.0.0.1 --port $(PORT)

run:               ## run locally (no reload)
	cd code && $(RUN_ENV) uvicorn app:app --host 127.0.0.1 --port $(PORT)

test:              ## run the test suite
	pytest

lint:              ## ruff + JS syntax check + helm lint
	ruff check .
	node --check code/static/app.js
	helm lint charts/gateway-api-ui

docker:            ## build the container image
	docker build -t $(IMAGE) .

deploy:            ## apply read-only RBAC + Deployment + Service to the cluster
	kubectl apply -f deploy/

undeploy:
	kubectl delete -f deploy/ --ignore-not-found
