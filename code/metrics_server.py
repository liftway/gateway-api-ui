"""Optional second listener for /metrics and /healthz (METRICS_PORT).

The chart's route and Ingress only ever reference the main port, so serving /metrics here keeps
it off the user-facing hostname. The listener runs in a daemon thread with its own event loop
and serves nothing else.
"""

from __future__ import annotations

import logging
import threading
import time

import metrics
import uvicorn
from fastapi.responses import PlainTextResponse
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

log = logging.getLogger("gateway-api-ui")


def build_app() -> Starlette:
    def prometheus(_: Request) -> Response:
        data, content_type = metrics.render()
        return Response(content=data, media_type=content_type)

    def healthz(_: Request) -> Response:
        return PlainTextResponse("ok")

    return Starlette(routes=[Route("/metrics", prometheus), Route("/healthz", healthz)])


class MetricsServer:
    def __init__(self, port: int, host: str = "0.0.0.0") -> None:
        self.server = uvicorn.Server(uvicorn.Config(
            build_app(), host=host, port=port, log_level="warning", access_log=False,
            lifespan="off"))
        self.thread = threading.Thread(target=self._run, name="metrics-listener",
                                       daemon=True)

    def _run(self) -> None:
        try:
            self.server.run()
        except SystemExit:      # uvicorn exits the process on a failed bind; here only the thread
            log.error("the metrics listener failed to start")

    def start(self, timeout: float = 5.0) -> None:
        self.thread.start()
        deadline = time.monotonic() + timeout
        while not self.server.started and self.thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.02)
        if not self.server.started:
            raise RuntimeError("the metrics listener did not start (is METRICS_PORT free?)")

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)
