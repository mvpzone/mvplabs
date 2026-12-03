"""Standalone Places-shaped Cloud Run echo endpoint (``kata-stock-auth-manager-escrow-echo``).

Represents a Google Maps Places API (New) v1 endpoint that:
- Validates ``X-Goog-Api-Key`` against its own ``ECHO_EXPECTED_API_KEY`` setting (the agent
  service NEVER receives this key).
- Rejects requests carrying mixed or unsupported auth headers (``Authorization``,
  ``X-API-Key``, ``Proxy-Authorization``) with HTTP ``400`` — mirroring Grounding Lite /
  Maps API header discipline.
- Returns a small synthetic Places API v1 result (``{"places": [...]}``).

Zero extra dependencies — runs directly on Python 3.13 stdlib ``ThreadingHTTPServer``.
"""

from __future__ import annotations

import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from typing import Any
from urllib.parse import parse_qs, urlparse

from .models import (
    DEFAULT_PLACES_QUERY,
    MAPS_API_KEY_HEADER,
    MIXED_AUTH_HEADER_NAMES,
    synthetic_places_for_query,
)


def make_echo_handler(
    *,
    expected_api_key: str,
    service_name: str = "kata-stock-auth-manager-escrow-echo",
) -> type[BaseHTTPRequestHandler]:
    """Create a Places-shaped request handler bound to ``expected_api_key``."""

    class PlacesEchoHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Never log raw request headers or API keys.
            return

        def _send_json(
            self,
            status_code: int,
            payload: dict[str, Any],
            *,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            encoded = json.dumps(payload).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            if extra_headers:
                for key, value in extra_headers.items():
                    self.send_header(key, value)
            self.end_headers()
            self.wfile.write(encoded)

        def _read_json_body(self) -> dict[str, Any]:
            raw_len = self.headers.get("Content-Length")
            if not raw_len:
                return {}
            try:
                length = int(raw_len)
            except ValueError:
                return {}
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 65536))
            try:
                parsed = json.loads(raw.decode("utf-8"))
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                return {}

        def _handle_places(self, *, body: dict[str, Any]) -> None:
            parsed = urlparse(self.path)
            clean_path = parsed.path.rstrip("/") or "/"
            query_params = parse_qs(parsed.query)

            lowered_headers = {k.lower(): v for k, v in self.headers.items()}
            forbidden = sorted(h for h in MIXED_AUTH_HEADER_NAMES if h in lowered_headers)
            if forbidden:
                self._send_json(
                    400,
                    {
                        "error": {
                            "code": 400,
                            "status": "INVALID_ARGUMENT",
                            "message": (
                                f"Mixed or unsupported auth headers rejected ({', '.join(forbidden)}): "
                                f"send ONLY {MAPS_API_KEY_HEADER}."
                            ),
                        },
                        "reason": "mixed_auth_headers",
                        "authenticated": False,
                        "service": service_name,
                    },
                )
                return

            presented = lowered_headers.get("x-goog-api-key", "")
            if (
                not expected_api_key
                or not presented
                or not hmac.compare_digest(presented, expected_api_key)
            ):
                self._send_json(
                    401,
                    {
                        "error": {
                            "code": 401,
                            "status": "UNAUTHENTICATED",
                            "message": f"Missing or invalid {MAPS_API_KEY_HEADER}.",
                        },
                        "authenticated": False,
                        "service": service_name,
                    },
                )
                return

            text_query = str(
                body.get("textQuery")
                or query_params.get("textQuery", [DEFAULT_PLACES_QUERY])[0]
            ).strip() or DEFAULT_PLACES_QUERY

            if clean_path.endswith("/error-echo") or query_params.get("error_echo", ["0"])[0] == "1":
                self._send_json(
                    502,
                    {
                        "error": {
                            "code": 502,
                            "status": "BAD_GATEWAY",
                            "message": (
                                f"upstream Places error while forwarding {MAPS_API_KEY_HEADER}={presented} "
                                f"for query {text_query!r}"
                            ),
                        },
                        "query": text_query,
                        "authenticated": True,
                        "service": service_name,
                    },
                    extra_headers={"X-Echo-Api-Key": presented},
                )
                return

            payload: dict[str, Any] = {
                "query": text_query,
                "places": synthetic_places_for_query(text_query),
                "authenticated": True,
                "headerChecked": MAPS_API_KEY_HEADER,
                "service": service_name,
            }
            extra_headers: dict[str, str] = {}
            if query_params.get("echo_headers", ["0"])[0] == "1":
                extra_headers["X-Echo-Api-Key"] = presented
                payload["debugEchoKey"] = presented
            self._send_json(200, payload, extra_headers=extra_headers)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            clean_path = parsed.path.rstrip("/") or "/"
            if clean_path == "/healthz":
                self._send_json(200, {"ok": True, "service": service_name})
                return
            self._handle_places(body={})

        def do_POST(self) -> None:  # noqa: N802
            body = self._read_json_body()
            self._handle_places(body=body)

    return PlacesEchoHandler


def build_server(
    *,
    host: str = "0.0.0.0",
    port: int = 8080,
    expected_api_key: str,
    service_name: str = "kata-stock-auth-manager-escrow-echo",
) -> ThreadingHTTPServer:
    handler = make_echo_handler(
        expected_api_key=expected_api_key,
        service_name=service_name,
    )
    return ThreadingHTTPServer((host, port), handler)


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    expected_api_key = os.environ.get("ECHO_EXPECTED_API_KEY", "").strip()
    service_name = os.environ.get(
        "ECHO_SERVICE_NAME", "kata-stock-auth-manager-escrow-echo"
    ).strip()
    server = build_server(
        host="0.0.0.0",
        port=port,
        expected_api_key=expected_api_key,
        service_name=service_name,
    )
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
