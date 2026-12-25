"""Test doubles: a cluster-free KubeClient and a controllable JWKS fetcher."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from kubernetes.client.rest import ApiException

GW = {
    "metadata": {"name": "gw", "namespace": "team-a", "uid": "u1"},
    "spec": {"gatewayClassName": "eg", "listeners": [{"name": "http", "port": 80, "protocol": "HTTP"}]},
    "status": {"conditions": [{"type": "Accepted", "status": "True"}, {"type": "Programmed", "status": "True"}]},
}
ROUTE = {
    "metadata": {
        "name": "web", "namespace": "team-a",
        "managedFields": [{"manager": "kubectl"}],
        "annotations": {
            "kubectl.kubernetes.io/last-applied-configuration": '{"secret":"x"}',
            "keep": "me",
        },
    },
    "spec": {"parentRefs": [{"name": "gw"}], "hostnames": ["a.example"],
             "rules": [{"backendRefs": [{"name": "svc", "port": 80}]}]},
    "status": {"parents": []},
}


CLASS = {
    "metadata": {"name": "eg"},
    "spec": {"controllerName": "gateway.envoyproxy.io/gatewayclass-controller"},
    "status": {"conditions": [{"type": "Accepted", "status": "True"}],
               "supportedFeatures": [{"name": "HTTPRoute"}, {"name": "Gateway"}, {"name": "HTTPRoute"}]},
}


class FakeKube:
    """Implements the part of KubeClient that app.py uses; records write calls."""

    in_cluster = False
    context_name = "fake"

    def __init__(self) -> None:
        self.applied: list[dict] = []
        self.dry_runs: list[dict] = []
        self.deleted: list[tuple] = []
        self.invalidations = 0
        self.apply_error: Exception | None = None
        self._resolved_version: dict = {}
        self.gaps: list[dict] = []          # what incomplete() reports, set by a test
        self.diag: dict = {"items": [], "summary": {}, "missingRulesYaml": None}
        self.gateways: list[dict] | None = None     # replaces the default Gateway list when set
        self.routes: list[dict] | None = None       # replaces the default HTTPRoute list when set
        self.certs: list[dict] = []                 # cert-manager Certificates
        self.cert_state = "absent"                  # how reading them went: ok/absent/forbidden/error
        self.cert_reads: list[str | None] = []      # namespace of every certificates() call
        self.sar_calls: list[dict] = []             # every SubjectAccessReview spec asked
        self.sar_decide = None                      # spec -> bool; None (or falsy answer) denies
        self._seed = None                           # memo for conflicts_seed, stable until invalidate()

    def incomplete(self, resources, namespace=None):
        return [g for g in self.gaps if g["resource"] in resources]

    def diagnostics(self):
        return self.diag

    def server_version(self):
        return "1.31"

    def invalidate(self):
        self.invalidations += 1
        self._seed = None

    def capabilities(self):
        return {"upstreamRelease": "v1.7.0",
                "bundle": {"version": "v1.6.1", "channel": "experimental"},
                "resources": [
                    {"kind": "Gateway", "group": "gateway.networking.k8s.io", "version": "v1",
                     "channel": "standard", "installedChannel": "experimental", "servedVersions": ["v1", "v1beta1"]},
                    {"kind": "TCPRoute", "group": "gateway.networking.k8s.io", "version": None,
                     "channel": "standard", "installedChannel": None, "servedVersions": []}]}

    def certificates(self, namespace=None):
        self.cert_reads.append(namespace)
        if self.cert_state != "ok":
            return [], self.cert_state
        return [c for c in self.certs if namespace in (None, c["metadata"].get("namespace"))], "ok"

    def list_gateway(self, plural, namespace=None):
        gws = [GW] if self.gateways is None else self.gateways
        routes = [ROUTE] if self.routes is None else self.routes
        data = {"gateways": gws, "httproutes": routes, "gatewayclasses": [CLASS]}.get(plural, [])
        return [o for o in data if namespace in (None, o["metadata"].get("namespace"))]

    def list_ai(self, plural, namespace=None):
        return []

    def conflicts_seed(self):
        """Same data as KubeClient.conflicts_seed: full lists, stable while the underlying
        lists keep their identities (the real client re-seeds when its cache expires)."""
        fresh = (self.list_gateway("gateways"), self.list_gateway("httproutes"),
                 self.list_gateway("grpcroutes"), self.namespace_labels())
        if self._seed is None or any(a is not b
                                     for a, b in zip(fresh, self._seed, strict=False)):
            self._seed = fresh
        return self._seed

    def create_subject_access_review(self, spec):
        """Programmable SubjectAccessReview: `sar_decide(spec)` decides, default deny."""
        self.sar_calls.append(spec)
        if self.sar_decide is None:
            return False
        return bool(self.sar_decide(spec))

    def list_kind(self, kind, namespace=None):
        data = {"Gateway": [GW] if self.gateways is None else self.gateways,
                "HTTPRoute": [ROUTE] if self.routes is None else self.routes}.get(kind, [])
        if kind == "GatewayClass":  # cluster-scoped: a namespace filter does not apply
            return [CLASS]
        return [o for o in data if namespace in (None, o["metadata"].get("namespace"))]

    def policy_available(self, kind):
        return False

    def list_namespaces(self):
        return ["team-a"]

    def namespace_labels(self):
        return {"team-a": {"kubernetes.io/metadata.name": "team-a"}}

    def list_services(self, namespace=None):
        return {"team-a/svc": {"type": "ClusterIP", "clusterIP": "10.0.0.1",
                               "ports": [{"name": "http", "port": 80}]}}

    def endpoint_counts(self, namespace=None):
        return {"team-a/svc": 1}

    def apply_object(self, obj, dry_run=False):
        if self.apply_error:
            raise self.apply_error
        if not obj.get("kind") or not (obj.get("metadata") or {}).get("name"):
            raise ValueError("manifest must have kind and metadata.name")
        if dry_run:
            self.dry_runs.append(obj)
            return {"action": "created", "object": obj}
        self.applied.append(obj)
        return {"action": "created", "object": obj}

    def delete_object(self, kind, name, namespace):
        if self.apply_error:
            raise self.apply_error
        self.deleted.append((kind, name, namespace))


def api_exception(status=403, reason="Forbidden", message="gateways is forbidden") -> ApiException:
    exc = ApiException(status=status, reason=reason)
    exc.body = json.dumps({"kind": "Status", "reason": reason, "message": message,
                           "details": {"secret": "do-not-leak"}})
    return exc


# ---------------------------------------------------------------------------
# JWT helpers
# ---------------------------------------------------------------------------

ISSUER = "https://idp.example/realms/main"
AUDIENCE = "gateway-api-ui"
JWKS_URL = "https://idp.example/realms/main/protocol/openid-connect/certs"


class Signer:
    """A throwaway signing key plus its JWKS entry."""

    def __init__(self, kind: str = "rsa", kid: str = "k1") -> None:
        self.kid = kid
        self.kind = kind
        if kind == "rsa":
            self.private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            self.alg = "RS256"
            jwk_alg = jwt.algorithms.RSAAlgorithm
        else:
            self.private = ec.generate_private_key(ec.SECP256R1())
            self.alg = "ES256"
            jwk_alg = jwt.algorithms.ECAlgorithm
        self.public = self.private.public_key()
        self.jwk = {**json.loads(jwk_alg.to_jwk(self.public)), "kid": kid, "use": "sig",
                    "alg": self.alg}
        self.public_pem = self.public.public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)

    def token(self, claims: dict | None = None, *, alg: str | None = None,
              headers: dict | None = None, key=None, **overrides) -> str:
        now = int(time.time())
        payload = {"iss": ISSUER, "aud": AUDIENCE, "exp": now + 600, "iat": now,
                   "preferred_username": "alice", "name": "Alice", "email": "alice@example.com",
                   "groups": ["/readers"], **(claims or {})}
        payload.update(overrides)
        payload = {k: v for k, v in payload.items() if v is not None}
        hdrs = {"kid": self.kid, **(headers or {})}
        return jwt.encode(payload, key or self.private, algorithm=alg or self.alg, headers=hdrs)


def hs256_with_public_key(signer: Signer, claims: dict) -> str:
    """Hand-built HS256 token using the RSA public key PEM as the HMAC secret."""
    def b64(raw: bytes) -> bytes:
        return base64.urlsafe_b64encode(raw).rstrip(b"=")

    header = b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": signer.kid}).encode())
    now = int(time.time())
    body = b64(json.dumps({"iss": ISSUER, "aud": AUDIENCE, "exp": now + 600,
                           "preferred_username": "mallory", **claims}).encode())
    sig = hmac.new(signer.public_pem, header + b"." + body, hashlib.sha256).digest()
    return (header + b"." + body + b"." + b64(sig)).decode()


class FakeJwks:
    """JWKS fetcher stand-in: serves a document, counts calls, can be broken."""

    def __init__(self, *signers: Signer) -> None:
        self.signers = list(signers)
        self.calls = 0
        self.fail = False

    def __call__(self, url: str, timeout: float) -> dict:
        self.calls += 1
        assert url == JWKS_URL
        if self.fail:
            raise OSError("idp down")
        return {"keys": [s.jwk for s in self.signers]}
