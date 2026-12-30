"""Dependency-free stdlib HTTP server for Docker P2 evidence validation."""

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


class EvidenceHandler(BaseHTTPRequestHandler):
    def _append_log(self, line: str) -> None:
        directory = "/data/logs"
        try:
            os.makedirs(directory, exist_ok=True)
            with open(f"{directory}/synthetic.log", "a", encoding="utf-8") as stream:
                stream.write(line + "\n")
        except OSError:
            return

    def _send(self, status: int, body: dict[str, object]) -> None:
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        service = query.get("service", ["unknown"])[0]
        namespace = query.get("namespace", ["default"])[0]
        window = query.get("window", ["15m"])[0]
        if parsed.path == "/healthz":
            self._send(200, {"status": "ok"})
        elif parsed.path == "/v1/metrics":
            self._send(
                200,
                {
                    "service": service,
                    "namespace": namespace,
                    "window": window,
                    "values": {
                        "availability": 0.92,
                        "error_rate": 0.14,
                        "latency_p95_ms": 1850,
                        "restarts": 6,
                    },
                },
            )
            self._append_log(
                "level=warn service=cartservice namespace=online-boutique "
                "error_rate=0.14 latency_p95=1850 restarts=6"
            )
        elif parsed.path == "/metrics":
            body = (
                b"# HELP sentinel_synthetic_error_rate Synthetic error rate\n"
                b"# TYPE sentinel_synthetic_error_rate gauge\n"
                b'sentinel_synthetic_error_rate{service="cartservice",namespace="online-boutique"} 0.14\n'
                b"# HELP sentinel_synthetic_latency_p95_milliseconds Synthetic p95 latency\n"
                b"# TYPE sentinel_synthetic_latency_p95_milliseconds gauge\n"
                b'sentinel_synthetic_latency_p95_milliseconds{service="cartservice",namespace="online-boutique"} 1850\n'
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif parsed.path == "/v1/logs":
            self._send(
                200,
                {
                    "service": service,
                    "namespace": namespace,
                    "window": window,
                    "lines": [
                        "ERROR upstream timeout: checkoutservice:5000",
                        "FATAL OOMKilled container restart",
                        "WARN latency p95 exceeded 1500ms",
                    ],
                },
            )
        else:
            self._send(404, {"detail": "not found"})

    def log_message(self, format: str, *args: object) -> None:
        return


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8002), EvidenceHandler).serve_forever()
