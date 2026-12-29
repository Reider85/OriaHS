"""Minimal token-guarded Prometheus exposition server for standalone workers (PS-17).

Prometheus scrapes ``/metrics`` over the compose network; exposing a dedicated
endpoint from the scheduler process makes ``scheduler_job_*`` metrics visible
without running an HTTP framework in the worker.
"""

from __future__ import annotations

import hmac
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

logger = logging.getLogger(__name__)

__all__ = ["MetricsServer", "start_metrics_server"]


class MetricsServer(ThreadingHTTPServer):
    """Threaded HTTP server serving Prometheus metrics with optional token auth."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, host: str, port: int, *, token: str = "") -> None:
        self.metrics_token = token
        super().__init__((host, port), _MetricsHandler)


class _MetricsHandler(BaseHTTPRequestHandler):
    server: MetricsServer

    def do_GET(self) -> None:  # noqa: N802 — stdlib BaseHTTPRequestHandler API
        path = self.path.split("?", 1)[0]
        if path != "/metrics":
            self.send_error(404, "Not Found")
            return
        expected = self.server.metrics_token
        if expected:
            header_token = self.headers.get("X-Metrics-Token", "")
            auth_header = self.headers.get("Authorization", "")
            bearer = auth_header[7:] if auth_header.lower().startswith("bearer ") else ""
            provided = header_token or bearer
            if not provided or not hmac.compare_digest(provided, expected):
                self.send_response(401)
                self.send_header("WWW-Authenticate", "Bearer")
                self.end_headers()
                return
        body = generate_latest()
        self.send_response(200)
        self.send_header("Content-Type", CONTENT_TYPE_LATEST)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        logger.debug("metrics http: " + format, *args)


def start_metrics_server(port: int, *, token: str = "", host: str = "0.0.0.0") -> MetricsServer:
    """Start a daemon-threaded ``/metrics`` server and return its handle."""
    server = MetricsServer(host, port, token=token)
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="scheduler-metrics")
    thread.start()
    logger.info("Scheduler metrics endpoint listening", extra={"port": port})
    return server


def stop_metrics_server(server: MetricsServer) -> None:
    """Gracefully shut down the metrics endpoint."""
    server.shutdown()
    server.server_close()
