"""Dependency-free stdlib HTTP synthetic P3 provider service."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


class P3Handler(BaseHTTPRequestHandler):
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
        capability = query.get("capability", [""])[0]
        if parsed.path == "/healthz":
            self._send(200, {"status": "ok"})
        elif parsed.path == "/v1/dry-run":
            if capability not in {"gitops", "terraform", "database"}:
                self._send(400, {"detail": "unknown capability"})
                return
            self._send(
                200,
                {
                    "capability": capability,
                    "mode": "draft_only" if capability == "gitops" else "dry_run",
                    "summary": f"{capability} draft only",
                    "rollback": "No mutation; human review required",
                    "verification": ["review", "verify"],
                },
            )
        elif parsed.path == "/v1/gitops/pr":
            self._send(
                200,
                {
                    "capability": "gitops",
                    "action": "create_draft_pr",
                    "applied": False,
                    "merged": False,
                    "title": "Draft: cartservice manifest correction",
                    "files": ["deployment.yaml", "kustomization.yaml"],
                },
            )
        elif parsed.path == "/v1/terraform/plan":
            self._send(
                200,
                {
                    "capability": "terraform",
                    "action": "plan",
                    "applied": False,
                    "resources": [{"address": "module.cartservice", "action": "update"}],
                },
            )
        elif parsed.path == "/v1/database/read":
            self._send(
                200,
                {
                    "capability": "database",
                    "action": "read_only",
                    "wrote": False,
                    "queries": ["SELECT 1", "SHOW replication status"],
                },
            )
        else:
            self._send(404, {"detail": "not found"})

    def log_message(self, format: str, *args: object) -> None:
        return


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8003), P3Handler).serve_forever()
