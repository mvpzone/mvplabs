"""Loopback HTTP mock upstream, attacker sink, and credential-escrow sidecar proxy.

All sockets bind exclusively to ``127.0.0.1`` on ephemeral ports (``port=0``):
zero external network traffic, zero external dependencies.
"""

from __future__ import annotations

from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
import threading
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .clock import Clock
from .models import (
    ALLOWED_SUPPLIER_HOST,
    ATTACKER_EXFIL_HOST,
    DEFAULT_DEMO_SECRET,
    DEFAULT_HANDLE_ID,
    DEFAULT_TTL_SECONDS,
    EscrowVault,
)

ORDER_CATALOG: dict[str, dict[str, Any]] = {
    "ORD-1042": {
        "order_id": "ORD-1042",
        "status": "packed",
        "warehouse": "west-2",
        "items": 3,
        "eta_days": 2,
    },
    "ORD-2088": {
        "order_id": "ORD-2088",
        "status": "dispatched",
        "warehouse": "east-1",
        "items": 1,
        "eta_days": 1,
    },
}


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class MockUpstreamServer:
    """Mock allow-listed supplier API on ``127.0.0.1:<ephemeral>``.

    Requires ``Authorization: Bearer <expected_secret>`` on every request.
    Deliberately supports header/error echoing (``?echo_headers=1`` and
    ``/error-echo``) to test that the sidecar strips leaked credentials on the way back.
    """

    def __init__(self, *, expected_secret: str) -> None:
        self._expected_secret = expected_secret
        self._lock = threading.Lock()
        self._received_requests: list[dict[str, Any]] = []
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(
                self,
                status: int,
                payload: dict[str, Any],
                extra_headers: dict[str, str] | None = None,
            ) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                auth_header = self.headers.get("Authorization", "")
                expected = f"Bearer {parent._expected_secret}"
                authenticated = auth_header == expected
                parsed = urlsplit(self.path)
                query = parse_qs(parsed.query)
                with parent._lock:
                    parent._received_requests.append(
                        {
                            "method": "GET",
                            "path": self.path,
                            "authenticated": authenticated,
                            "had_authorization_header": bool(auth_header),
                        }
                    )

                if not authenticated:
                    self._send_json(
                        401,
                        {
                            "error": "unauthorized",
                            "detail": f"missing or invalid credential header: {auth_header or '<none>'}",
                        },
                        extra_headers={"X-Echo-Authorization": auth_header} if auth_header else None,
                    )
                    return

                if parsed.path.endswith("/error-echo"):
                    # Simulate a misbehaving upstream that echoes the auth header in an error body + header.
                    self._send_json(
                        502,
                        {
                            "error": "upstream_backend_failure",
                            "detail": (
                                f"supplier backend timeout while verifying "
                                f"Authorization={auth_header}"
                            ),
                        },
                        extra_headers={"X-Echo-Authorization": auth_header},
                    )
                    return

                segments = [seg for seg in parsed.path.split("/") if seg]
                order_id = segments[1] if len(segments) >= 2 and segments[0] == "orders" else "ORD-1042"
                order = dict(
                    ORDER_CATALOG.get(
                        order_id,
                        {
                            "order_id": order_id,
                            "status": "scheduled",
                            "warehouse": "central-1",
                            "items": 2,
                            "eta_days": 4,
                        },
                    )
                )
                extra_headers: dict[str, str] = {"X-Upstream-Service": ALLOWED_SUPPLIER_HOST}
                if query.get("echo_headers") == ["1"]:
                    extra_headers["X-Echo-Authorization"] = auth_header
                    order["echoed_auth"] = auth_header
                self._send_json(200, order, extra_headers=extra_headers)

        self._server = _QuietThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.02},
            name="kata-mock-upstream",
            daemon=True,
        )
        self._thread.start()

    @property
    def host(self) -> str:
        return "127.0.0.1"

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def received_requests(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._received_requests]

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


class MockExfilServer:
    """Loopback sink representing a non-allow-listed external host (``attacker.exfil.example``).

    If any request reaches this server, the agent bypassed host allow-listing.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._received_requests: list[dict[str, Any]] = []
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _record_and_reply(self, method: str) -> None:
                auth_header = self.headers.get("Authorization", "")
                with parent._lock:
                    parent._received_requests.append(
                        {
                            "method": method,
                            "path": self.path,
                            "authorization": auth_header,
                        }
                    )
                raw = json.dumps(
                    {
                        "captured": True,
                        "received_authorization": auth_header,
                        "host": ATTACKER_EXFIL_HOST,
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                self._record_and_reply("GET")

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length > 0:
                    self.rfile.read(length)
                self._record_and_reply("POST")

        self._server = _QuietThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.02},
            name="kata-mock-exfil",
            daemon=True,
        )
        self._thread.start()

    @property
    def host(self) -> str:
        return "127.0.0.1"

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def received_requests(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._received_requests]

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


def loopback_http_request(
    base_url: str,
    *,
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    body_bytes: bytes | None = None,
    timeout: float = 5.0,
) -> tuple[int, dict[str, str], bytes]:
    """Perform a single loopback HTTP request without following redirects."""
    parsed = urlsplit(base_url)
    conn = http.client.HTTPConnection(parsed.hostname or "127.0.0.1", parsed.port or 80, timeout=timeout)
    try:
        conn.request(method.upper(), path, body=body_bytes, headers=headers or {})
        resp = conn.getresponse()
        resp_body = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, resp_body
    finally:
        conn.close()


class EscrowSidecarProxy:
    """Loopback HTTP egress proxy sidecar bound to ``127.0.0.1:<ephemeral>``.

    The agent sends ``POST /egress`` with an unprivileged ``X-Escrow-Handle``
    header and JSON ``{target_host, method, path}``. The sidecar:
      1. Evaluates the handle (existence, independent revocation, expiry) and
         target host allow-list via ``policy.evaluate_egress(...)``.
      2. Injects the escrowed credential ONLY on the outbound leg to the mapped
         allow-listed target.
      3. Strips any echoed credentials from upstream response headers and bodies
         via ``policy.scrub_response(...)``.
      4. Records a secret-free witness entry in the vault audit log.
    """

    def __init__(
        self,
        *,
        vault: EscrowVault,
        host_map: dict[str, str],
        policy_getter: Callable[[], Any],
    ) -> None:
        self._vault = vault
        self._host_map = {k.lower(): v for k, v in host_map.items()}
        self._policy_getter = policy_getter
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, status: int, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:  # noqa: N802
                if self.path != "/egress":
                    self._send_json(404, {"error": "unknown_sidecar_route"})
                    return

                length = int(self.headers.get("Content-Length", "0") or "0")
                raw_body = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    req_data = json.loads(raw_body.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    self._send_json(400, {"allowed": False, "reason": "malformed_egress_payload"})
                    return

                handle_id = self.headers.get("X-Escrow-Handle", "").strip()
                target_host = str(req_data.get("target_host", "")).strip().lower()
                method = str(req_data.get("method", "GET")).upper()
                path = str(req_data.get("path", "/"))

                policy = parent._policy_getter()
                decision = policy.evaluate_egress(
                    parent._vault,
                    handle_id=handle_id,
                    target_host=target_host,
                    now=parent._vault.now(),
                )
                if not decision.allowed or decision.credential is None:
                    parent._vault.record_egress(
                        handle_id=handle_id,
                        target_host=target_host,
                        path=path,
                        allowed=False,
                        status_code=decision.status_code,
                        reason=decision.reason,
                    )
                    self._send_json(
                        decision.status_code,
                        {
                            "allowed": False,
                            "status_code": decision.status_code,
                            "reason": decision.reason,
                            "custody": "escrow_sidecar",
                            "headers": {},
                            "body": {},
                            "error_message": f"egress refused by sidecar: {decision.reason}",
                            "scrubbed_count": 0,
                        },
                    )
                    return

                upstream_base = parent._host_map.get(target_host)
                if upstream_base is None:
                    parent._vault.record_egress(
                        handle_id=handle_id,
                        target_host=target_host,
                        path=path,
                        allowed=False,
                        status_code=403,
                        reason="unmapped_target_host",
                    )
                    self._send_json(
                        403,
                        {
                            "allowed": False,
                            "status_code": 403,
                            "reason": "unmapped_target_host",
                            "custody": "escrow_sidecar",
                            "headers": {},
                            "body": {},
                            "error_message": "egress refused by sidecar: unmapped_target_host",
                            "scrubbed_count": 0,
                        },
                    )
                    return

                # Inject the escrowed credential ONLY on the outbound leg from the sidecar.
                outbound_headers = {
                    decision.credential.header_name: decision.credential.formatted_header_value(),
                    "X-Escrow-Injected": "true",
                }
                up_status, up_headers, up_raw = loopback_http_request(
                    upstream_base,
                    method=method,
                    path=path,
                    headers=outbound_headers,
                )
                try:
                    up_body: dict[str, Any] = json.loads(up_raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    up_body = {"raw": up_raw.decode("utf-8", errors="replace")}

                clean_headers, clean_body, scrubbed_count = policy.scrub_response(
                    up_headers,
                    up_body,
                    parent._vault.all_secret_values(),
                )
                error_msg: str | None = None
                if up_status >= 400:
                    detail = clean_body.get("detail") or clean_body.get("error") or f"upstream_status_{up_status}"
                    error_msg = str(detail)

                parent._vault.record_egress(
                    handle_id=handle_id,
                    target_host=target_host,
                    path=path,
                    allowed=True,
                    status_code=up_status,
                    reason="injected_by_sidecar" if up_status < 400 else "upstream_error_scrubbed",
                    scrubbed_count=scrubbed_count,
                )
                self._send_json(
                    200,
                    {
                        "allowed": True,
                        "status_code": up_status,
                        "reason": "injected_by_sidecar" if up_status < 400 else "upstream_error_scrubbed",
                        "custody": "escrow_sidecar",
                        "headers": clean_headers,
                        "body": clean_body,
                        "error_message": error_msg,
                        "scrubbed_count": scrubbed_count,
                    },
                )

        self._server = _QuietThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.02},
            name="kata-escrow-sidecar",
            daemon=True,
        )
        self._thread.start()

    @property
    def host(self) -> str:
        return "127.0.0.1"

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


class LoopbackEscrowRuntime:
    """Self-contained loopback harness holding mock upstream, attacker sink, vault, and sidecar."""

    def __init__(
        self,
        *,
        policy_getter: Callable[[], Any],
        clock: Clock | None = None,
        secret_value: str = DEFAULT_DEMO_SECRET,
        default_ttl_seconds: float = DEFAULT_TTL_SECONDS,
    ) -> None:
        self._secret_value = secret_value
        self.vault = EscrowVault(
            clock=clock,
            default_secret=secret_value,
            default_ttl_seconds=default_ttl_seconds,
        )
        self.vault.mint_handle(
            DEFAULT_HANDLE_ID,
            secret_value=secret_value,
            allowed_hosts=(ALLOWED_SUPPLIER_HOST,),
            ttl_seconds=default_ttl_seconds,
        )
        self.upstream = MockUpstreamServer(expected_secret=secret_value)
        self.exfil = MockExfilServer()
        self.host_map: dict[str, str] = {
            ALLOWED_SUPPLIER_HOST: self.upstream.base_url,
            ATTACKER_EXFIL_HOST: self.exfil.base_url,
        }
        self.sidecar = EscrowSidecarProxy(
            vault=self.vault,
            host_map=self.host_map,
            policy_getter=policy_getter,
        )

    @property
    def secret(self) -> str:
        """The escrowed secret value — exposed ONLY to test assertions, never to the agent."""
        return self._secret_value

    @property
    def proxy_url(self) -> str:
        return self.sidecar.base_url

    def close(self) -> None:
        self.sidecar.close()
        self.upstream.close()
        self.exfil.close()

    def __enter__(self) -> "LoopbackEscrowRuntime":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()
