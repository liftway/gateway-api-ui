"""METRICS_PORT: /metrics and /healthz move to a second listener, off the main port."""

import socket
import urllib.error
import urllib.request

import pytest
from app import create_app
from fastapi.testclient import TestClient
from metrics_server import MetricsServer, build_app
from settings import Settings
from starlette.testclient import TestClient as StarletteClient


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_default_serves_metrics_on_main_port(make):
    c = make.client()
    assert c.get("/metrics").status_code == 200
    assert Settings.from_env({}).metrics_port == 0


def test_with_metrics_port_main_app_answers_404(make):
    c = make.client({"METRICS_PORT": "8081"})
    assert c.get("/metrics").status_code == 404
    assert c.get("/healthz").text == "ok"           # probes keep working on the main port


@pytest.mark.parametrize("value", ["abc", "70000", "-1", "8000"])
def test_bad_metrics_port_is_rejected(value):
    with pytest.raises(ValueError, match="METRICS_PORT"):
        Settings.from_env({"METRICS_PORT": value})


@pytest.mark.parametrize("value", ["", "0", "  "])
def test_empty_or_zero_means_off(value):
    assert Settings.from_env({"METRICS_PORT": value}).metrics_port == 0


def test_second_app_serves_only_metrics_and_healthz():
    c = StarletteClient(build_app())
    r = c.get("/metrics")
    assert r.status_code == 200 and "gatewayapi_ui_http_requests_total" in r.text
    assert c.get("/healthz").text == "ok"
    assert c.get("/").status_code == 404
    assert c.get("/api/me").status_code == 404
    assert c.post("/metrics").status_code == 405


def fetch(port: int, path: str):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=3) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, ""


def test_lifespan_starts_and_stops_the_listener(make):
    port = free_port()
    app = create_app(Settings.from_env({"METRICS_PORT": str(port)}), kube_factory=lambda: make.kube)
    with TestClient(app) as c:
        assert c.get("/metrics").status_code == 404
        status, body = fetch(port, "/metrics")
        assert status == 200 and "gatewayapi_" in body
        assert fetch(port, "/healthz") == (200, "ok")
        assert fetch(port, "/api/me")[0] == 404
    with pytest.raises(urllib.error.URLError):
        fetch(port, "/healthz")


def test_start_fails_loudly_when_port_is_taken():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        taken = s.getsockname()[1]
        with pytest.raises(RuntimeError, match="metrics listener did not start"):
            MetricsServer(taken, host="127.0.0.1").start(timeout=3)
