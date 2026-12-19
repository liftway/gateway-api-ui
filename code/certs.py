"""Listener certificates: expiry and readiness, read from cert-manager `Certificate` objects.

The dashboard never reads Secrets: RBAC cannot limit a `get` on a Secret to `tls.crt`, so the
ServiceAccount would be able to read every private key in the cluster. Instead a listener's
`certificateRefs` (a Secret namespace and name) are joined to the cert-manager Certificate whose
`spec.secretName` is that Secret, and the Certificate's `status` says what the Secret holds:
`notAfter`, `notBefore` and the `Ready` condition. This is a statement about what cert-manager
issued into the Secret, not a parse of the Secret itself.

Everything here is pure: the caller passes the listed Certificates, the state of the read and the
current time, which keeps every state testable.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

CERT_GROUP = "cert-manager.io"

DEFAULT_WARN_DAYS = 21
MIN_WARN_DAYS = 1
MAX_WARN_DAYS = 3650

# State of reading Certificates, as reported by KubeClient.certificates()
READ_OK = "ok"
READ_ABSENT = "absent"        # the cert-manager CRD is not installed
READ_FORBIDDEN = "forbidden"  # the ServiceAccount may not list Certificates
READ_ERROR = "error"          # any other failure

# Listener certificate states. `unknown` ones say nothing about the certificate itself.
OK = "ok"
EXPIRING = "expiring"
EXPIRED = "expired"
NOT_READY = "not_ready"
MISMATCH = "mismatch"
NO_EXPIRY = "no_expiry"               # cert-manager says Ready but reports no notAfter
NO_CERTIFICATE = "no_certificate"     # no Certificate has this Secret: issued outside cert-manager
NO_CERT_MANAGER = "no_cert_manager"   # the Certificate CRD is not installed
NOT_ALLOWED = "not_allowed"           # the ServiceAccount may not list Certificates
UNREADABLE = "unreadable"             # listing Certificates failed for another reason
NOT_CHECKED = "not_checked"           # cross-namespace ref (no ReferenceGrant check) or not a Secret

HEALTH_OF = {
    OK: "ok", EXPIRING: "warn", MISMATCH: "warn", EXPIRED: "error", NOT_READY: "error",
    NO_EXPIRY: "unknown", NO_CERTIFICATE: "unknown", NO_CERT_MANAGER: "unknown",
    NOT_ALLOWED: "unknown", UNREADABLE: "unknown", NOT_CHECKED: "unknown",
}

# Worst first. A certificate that is both expired and not ready reports `expired` and lists both
# in `issues`.
_PRECEDENCE = (EXPIRED, NOT_READY, MISMATCH, EXPIRING)

# Problems entries: state -> (reason shown as the condition reason, short title)
PROBLEM_REASON = {
    EXPIRED: "CertificateExpired",
    NOT_READY: "CertificateNotReady",
    MISMATCH: "CertificateHostnameMismatch",
    EXPIRING: "CertificateExpiring",
}

_UNKNOWN_TEXT = {
    NO_CERTIFICATE: "No cert-manager Certificate has this Secret, so its expiry is unknown. "
                    "It may have been issued outside cert-manager.",
    NO_CERT_MANAGER: "cert-manager is not installed (the Certificate CRD is absent), so the "
                     "expiry is unknown. The dashboard does not read Secrets.",
    NOT_ALLOWED: "The dashboard is not allowed to list cert-manager Certificates. See "
                 "Diagnostics for the rule to add.",
    UNREADABLE: "cert-manager Certificates could not be read, so the expiry is unknown.",
    NO_EXPIRY: "cert-manager reports no expiry time for this Certificate.",
}


def utcnow() -> datetime:
    """The current time; one place to replace in tests."""
    return datetime.now(UTC)


def parse_time(value: Any) -> datetime | None:
    """An RFC 3339 timestamp as a timezone-aware datetime; None when absent or malformed."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _iso(dt: datetime | None) -> str | None:
    return None if dt is None else dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _host(name: str) -> str:
    return name.strip().lower().rstrip(".")


def covers(pattern: str, host: str) -> bool:
    """Whether a certificate name covers a listener hostname.

    Names are compared case-insensitively, ignoring a trailing dot. A wildcard in the certificate
    (`*.example.com`) covers exactly one label: `a.example.com`, but neither `example.com` nor
    `a.b.example.com`. A wildcard listener hostname (`*.example.com`) is covered only by the same
    wildcard name: a certificate for one host does not serve every host of the listener.
    """
    pattern, host = _host(pattern), _host(host)
    if not pattern or not host:
        return False
    if pattern == host:
        return True
    if not pattern.startswith("*."):
        return False
    suffix = pattern[1:]                      # ".example.com"
    if not host.endswith(suffix):
        return False
    label = host[: -len(suffix)]
    return bool(label) and "." not in label and label != "*"


def hostname_matches(names: list[str], hostname: str | None) -> bool | None:
    """Whether any certificate name covers the listener hostname. None when the listener has no
    hostname (it serves any name, so there is nothing to compare) or the certificate lists none."""
    if not hostname or not names:
        return None
    return any(covers(n, hostname) for n in names)


def _condition(obj: dict, ctype: str) -> dict | None:
    for c in (obj.get("status") or {}).get("conditions") or []:
        if c.get("type") == ctype:
            return c
    return None


def parse_certificate(obj: dict) -> dict:
    """The fields of a cert-manager Certificate the dashboard shows."""
    md, spec, status = obj.get("metadata") or {}, obj.get("spec") or {}, obj.get("status") or {}
    names = [n for n in (spec.get("dnsNames") or []) if isinstance(n, str) and n.strip()]
    if not names and isinstance(spec.get("commonName"), str) and spec["commonName"].strip():
        names = [spec["commonName"].strip()]   # only when dnsNames is empty
    ref = spec.get("issuerRef") or {}
    ready = _condition(obj, "Ready")
    return {
        "name": md.get("name"),
        "namespace": md.get("namespace"),
        "secretName": spec.get("secretName"),
        "names": names,
        "issuer": ({"kind": ref.get("kind") or "Issuer", "name": ref.get("name"),
                    "group": ref.get("group") or CERT_GROUP} if ref.get("name") else None),
        "notBefore": parse_time(status.get("notBefore")),
        "notAfter": parse_time(status.get("notAfter")),
        "ready": None if not ready else ready.get("status") == "True",
        "readyReason": (ready or {}).get("reason"),
        "readyMessage": ((ready or {}).get("message") or "")[:300] or None,
    }


def index_certificates(items: list[dict]) -> dict[tuple[str, str], list[dict]]:
    """Parsed Certificates by (namespace, secretName)."""
    out: dict[tuple[str, str], list[dict]] = {}
    for obj in items:
        c = parse_certificate(obj)
        if c["namespace"] and c["secretName"]:
            out.setdefault((c["namespace"], c["secretName"]), []).append(c)
    return out


def _best(candidates: list[dict]) -> dict:
    """Several Certificates can name the same Secret (a misconfiguration). Show the one that is
    Ready with the latest expiry, else the first by name, so the answer is stable."""
    def key(c: dict):
        not_after = c["notAfter"]
        return (c["ready"] is not True, not_after is None,
                -not_after.timestamp() if not_after else 0, c["name"] or "")
    return sorted(candidates, key=key)[0]


def _plural(n: int, unit: str) -> str:
    return f"{n} {unit}" + ("" if n == 1 else "s")


def duration_text(seconds: int) -> str:
    """A span as the largest whole unit: '12 days', '5 hours', 'less than a minute'."""
    s = abs(int(seconds))
    if s >= 86400:
        return _plural(s // 86400, "day")
    if s >= 3600:
        return _plural(s // 3600, "hour")
    if s >= 60:
        return _plural(s // 60, "minute")
    return "less than a minute"


def _summary(seconds: int) -> str:
    return f"expired {duration_text(seconds)} ago" if seconds < 0 else f"expires in {duration_text(seconds)}"


def _entry(listener: dict, ref: dict, state: str, **extra) -> dict:
    base = {
        "listener": listener.get("name"),
        "hostname": listener.get("hostname"),
        "secret": {"namespace": ref.get("namespace"), "name": ref.get("name")},
        "state": state, "issues": [state] if state in _PRECEDENCE else [],
        "health": HEALTH_OF[state],
        "certificate": None, "names": [], "issuer": None,
        "notBefore": None, "notAfter": None, "secondsLeft": None, "daysLeft": None,
        "ready": None, "covered": None, "summary": None,
        "message": _UNKNOWN_TEXT.get(state), "issueMessages": {},
    }
    base.update(extra)
    return base


def check_ref(listener: dict, ref: dict, gateway_ns: str, certs: dict, read_state: str,
              now: datetime, warn_days: int) -> dict:
    """The state of one `certificateRef` of one listener. `ref` carries the Secret's namespace
    (defaulted to the Gateway's) and name."""
    secret_ns = ref.get("namespace") or gateway_ns
    ref = {**ref, "namespace": secret_ns}
    if (ref.get("kind") or "Secret") != "Secret" or (ref.get("group") or "") not in ("", "core"):
        return _entry(listener, ref, NOT_CHECKED,
                      message="Only core Secret references are checked, this one is a "
                              f"{ref.get('kind')} reference.")
    if secret_ns != gateway_ns:
        return _entry(listener, ref, NOT_CHECKED,
                      message=f"The Secret is in namespace {secret_ns}, not the Gateway's. A "
                              "cross-namespace reference only works when a ReferenceGrant allows "
                              "it, and the dashboard does not check ReferenceGrants yet, so the "
                              "certificate is not checked.")
    if read_state == READ_ABSENT:
        return _entry(listener, ref, NO_CERT_MANAGER)
    if read_state == READ_FORBIDDEN:
        return _entry(listener, ref, NOT_ALLOWED)
    if read_state != READ_OK:
        return _entry(listener, ref, UNREADABLE)
    found = certs.get((secret_ns, ref.get("name")))
    if not found:
        return _entry(listener, ref, NO_CERTIFICATE)

    c = _best(found)
    seconds = None if c["notAfter"] is None else int((c["notAfter"] - now).total_seconds())
    covered = hostname_matches(c["names"], listener.get("hostname"))
    issues: list[str] = []
    if seconds is not None and seconds <= 0:
        issues.append(EXPIRED)
    if c["ready"] is not True:
        issues.append(NOT_READY)
    if covered is False:
        issues.append(MISMATCH)
    if seconds is not None and 0 < seconds <= warn_days * 86400:
        issues.append(EXPIRING)
    issues.sort(key=_PRECEDENCE.index)
    state = issues[0] if issues else (OK if seconds is not None else NO_EXPIRY)

    who = f"Certificate {c['namespace']}/{c['name']}"
    texts: dict[str, str] = {}
    if EXPIRED in issues:
        texts[EXPIRED] = (f"{who} {_summary(seconds)} (notAfter {_iso(c['notAfter'])}). "
                          "Clients will reject this listener.")
    if EXPIRING in issues:
        texts[EXPIRING] = (f"{who} {_summary(seconds)} (notAfter {_iso(c['notAfter'])}), inside the "
                           f"{warn_days}-day warning window. cert-manager normally renews well before "
                           "this, so a renewal may be failing.")
    if NOT_READY in issues:
        why = c["readyMessage"] or c["readyReason"] or "cert-manager has not reported a Ready condition"
        texts[NOT_READY] = f"{who} is not Ready: {why}"
    if MISMATCH in issues:
        texts[MISMATCH] = (f"{who} covers {', '.join(c['names'])}, which does not include the "
                           f"listener hostname {listener.get('hostname')}.")
    message = " ".join(texts[i] for i in issues) or _UNKNOWN_TEXT.get(state) or (
        f"{who} is Ready and {_summary(seconds)}." if seconds is not None else None)

    return _entry(
        listener, ref, state,
        issues=issues, health=HEALTH_OF[state],
        certificate={"namespace": c["namespace"], "name": c["name"]},
        names=c["names"], issuer=c["issuer"],
        notBefore=_iso(c["notBefore"]), notAfter=_iso(c["notAfter"]),
        secondsLeft=seconds,
        daysLeft=None if seconds is None else int(seconds / 86400),
        ready=c["ready"], covered=covered,
        summary=None if seconds is None else _summary(seconds),
        message=message, issueMessages=texts)


def terminating_listeners(gateway: dict) -> list[dict]:
    """Listeners (from `model.gateway_view`) that terminate TLS with certificateRefs."""
    out = []
    for ls in gateway.get("listeners") or []:
        if (ls.get("protocol") or "").upper() not in ("HTTPS", "TLS"):
            continue
        if (ls.get("tlsMode") or "Terminate") != "Terminate":
            continue
        if ls.get("certificateRefs"):
            out.append(ls)
    return out


def annotate_gateway(gateway: dict, certs: dict, read_state: str, now: datetime,
                     warn_days: int) -> dict:
    """Add `certificates` to each TLS-terminating listener of a gateway view, plus the gateway's
    `certHealth` and `certExpiry` (the nearest expiry, for the Gateways list). Returns the view."""
    entries: list[dict] = []
    for ls in gateway.get("listeners") or []:
        ls["certificates"] = []
    for ls in terminating_listeners(gateway):
        ls["certificates"] = [
            check_ref(ls, ref, gateway.get("namespace"), certs, read_state, now, warn_days)
            for ref in ls["certificateRefs"]]
        entries.extend(ls["certificates"])
    gateway["certHealth"], gateway["certExpiry"] = summarize(entries)
    return gateway


def summarize(entries: list[dict]) -> tuple[str | None, dict | None]:
    """(health, nearest expiry) over a gateway's certificate entries. Health is the worst known
    one, `unknown` when none is known and None when there are no entries."""
    if not entries:
        return None, None
    known = {e["health"] for e in entries if e["health"] != "unknown"}
    health = next((h for h in ("error", "warn", "ok") if h in known), "unknown")
    dated = [e for e in entries if e["secondsLeft"] is not None]
    if dated:
        e = min(dated, key=lambda x: x["secondsLeft"])
        return health, {"secondsLeft": e["secondsLeft"], "daysLeft": e["daysLeft"],
                        "summary": e["summary"], "state": e["state"], "health": e["health"],
                        "listener": e["listener"], "secret": e["secret"]["name"]}
    e = entries[0]
    return health, {"secondsLeft": None, "daysLeft": None, "summary": None, "state": e["state"],
                    "health": "unknown", "listener": e["listener"], "secret": e["secret"]["name"],
                    "reason": e["message"]}


def gateway_cert_details(gateway: dict) -> list[dict]:
    """Problems-list details for the certificates of one gateway view: the condition-like rows
    (`listener`, `type`, `status`, `reason`, `message`) the Overview renders."""
    out = []
    for ls in gateway.get("listeners") or []:
        for e in ls.get("certificates") or []:
            for issue in e["issues"]:
                out.append({"listener": e["listener"], "type": "Certificate", "status": "False",
                            "reason": PROBLEM_REASON[issue],
                            "message": e["issueMessages"].get(issue) or e["message"],
                            "severity": HEALTH_OF[issue]})
    return out
