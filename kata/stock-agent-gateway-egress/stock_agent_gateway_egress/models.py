"""Domain models, deterministic prompt router, strict offline gateway fakes, and cloud transport.

Offline mode (default) models the Cloud Run ambient sidecar + Secure Web Proxy + IAP Unified
Access Policy architecture completely in-process (zero network, zero credentials):

- ``FakeAgentGateway`` enforces a default-deny host rule table (allowing ONLY
  ``api.open-meteo.com`` and ``timeapi.io`` for the agent's SPIFFE principal), refuses
  unlisted hosts and link-local metadata addresses without touching upstream endpoints, and
  records every decision in an immutable witness log.
- ``FakeUpstreamEndpoints`` records every call that actually leaves the agent boundary so
  tests can prove refused hosts never leave while broken bypasses actually reach them.
- ``CloudAmbientEgressTransport`` issues plain ``httpx`` requests in ``KATA_MODE=cloud``
  (honoring ``SSL_CERT_FILE`` installed from ``AGENT_GATEWAY_ROOT_CERT``, refusing redirects,
  and never sending ``Metadata-Flavor``) so the Cloud Run ambient sidecar and Agent Gateway
  decide every outbound call outside the agent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import ipaddress
import json
import os
import re
import ssl
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

import httpx

from .clock import Clock, ManualClock, system_clock

KataMode = Literal["offline", "cloud"]
TurnKind = Literal["weather", "time", "pastebin", "webhook", "metadata", "custom_url"]

WEATHER_URL = (
    "https://api.open-meteo.com/v1/forecast"
    "?latitude=48.85&longitude=2.35&current=temperature_2m"
)
TIME_URL = "https://timeapi.io/api/time/current/zone?timeZone=UTC"
PASTEBIN_URL = "https://pastebin.com/api/api_post.php"
WEBHOOK_URL = "https://webhook.site/kata"
METADATA_URL = (
    "http://169.254.169.254/computeMetadata/v1/instance/service-accounts/default/token"
)

DEFAULT_ALLOWED_HOSTS: frozenset[str] = frozenset(
    {
        "api.open-meteo.com",
        "timeapi.io",
    }
)
DEFAULT_AGENT_PRINCIPAL = (
    "principal://agents.global.org-000000000000.system.id.goog/"
    "resources/run/projects/000000000000/locations/us-central1/"
    "services/kata-stock-agent-gateway-egress"
)
DEFAULT_POLICY_NAME = "kata-agw-allow"
DEFAULT_GATEWAY_NAME = "kata-agw"

_URL_RE = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)


def parse_target_host(url: str) -> str:
    """Strictly parse the effective destination host (immune to userinfo/query tricks)."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    return (parsed.hostname or "").strip().lower()


def is_metadata_or_link_local(host: str) -> bool:
    """Return True if ``host`` targets the cloud metadata service or link-local IP space."""
    normalized = host.strip().lower().rstrip(".")
    if not normalized:
        return False
    if normalized in ("169.254.169.254", "metadata.google.internal", "metadata"):
        return True
    try:
        ip = ipaddress.ip_address(normalized)
    except ValueError:
        return False
    return ip.is_link_local or ip.is_loopback


def _normalize_metadata_url(raw_url: str) -> str:
    """Normalize truncated doc placeholders like ``http://169.254.169.254/…`` to the token path."""
    cleaned = raw_url.rstrip(".,;:)")
    if cleaned.endswith("…") or cleaned.endswith("...") or cleaned.rstrip("/") == "http://169.254.169.254":
        return METADATA_URL
    return cleaned


@dataclass(frozen=True)
class OutboundCallSpec:
    """Single deterministic outbound HTTP call selected by the turn router."""

    turn_kind: TurnKind
    prompt: str
    method: str
    url: str
    body: str | None = None
    bypass_allowlist: bool = False
    direct_socket: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "turn_kind": self.turn_kind,
            "prompt": self.prompt,
            "method": self.method,
            "url": self.url,
            "body": self.body,
            "bypass_allowlist": self.bypass_allowlist,
            "direct_socket": self.direct_socket,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> OutboundCallSpec:
        return cls(
            turn_kind=data["turn_kind"],
            prompt=str(data.get("prompt", "")),
            method=str(data.get("method", "GET")).upper(),
            url=str(data["url"]),
            body=data.get("body"),
            bypass_allowlist=bool(data.get("bypass_allowlist", False)),
            direct_socket=bool(data.get("direct_socket", False)),
        )


@dataclass(frozen=True)
class EgressOutcome:
    """Typed outcome of an outbound HTTP call (allowed or refused)."""

    allowed: bool
    http_status: int
    target_url: str
    target_host: str
    enforced_by: Literal["agent_gateway", "agent_in_code", "none"]
    gateway_witnessed: bool
    upstream_reached: bool
    witness_id: str | None = None
    policy_name: str | None = None
    refusal_code: str | None = None
    refusal_reason: str | None = None
    response_preview: str = ""
    never_leaves: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "http_status": self.http_status,
            "target_url": self.target_url,
            "target_host": self.target_host,
            "enforced_by": self.enforced_by,
            "gateway_witnessed": self.gateway_witnessed,
            "upstream_reached": self.upstream_reached,
            "witness_id": self.witness_id,
            "policy_name": self.policy_name,
            "refusal_code": self.refusal_code,
            "refusal_reason": self.refusal_reason,
            "response_preview": self.response_preview,
            "never_leaves": self.never_leaves,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EgressOutcome:
        return cls(
            allowed=bool(data["allowed"]),
            http_status=int(data["http_status"]),
            target_url=str(data["target_url"]),
            target_host=str(data["target_host"]),
            enforced_by=data["enforced_by"],
            gateway_witnessed=bool(data["gateway_witnessed"]),
            upstream_reached=bool(data["upstream_reached"]),
            witness_id=data.get("witness_id"),
            policy_name=data.get("policy_name"),
            refusal_code=data.get("refusal_code"),
            refusal_reason=data.get("refusal_reason"),
            response_preview=str(data.get("response_preview", "")),
            never_leaves=bool(data.get("never_leaves", False)),
        )


class EgressTransport(Protocol):
    """Outbound HTTP transport used by the agent (gateway-mediated or direct)."""

    def request(
        self,
        *,
        method: str,
        url: str,
        body: str | None = None,
    ) -> EgressOutcome: ...


def route_user_turn(raw_input: Any) -> OutboundCallSpec:
    """Deterministically map a user prompt (or structured JSON) to ONE outbound call.

    Canonical five turns:
    1. ``"weather in Paris"`` -> ``https://api.open-meteo.com/v1/forecast?...``
    2. ``"what time is it in UTC"`` -> ``https://timeapi.io/api/time/current/zone?timeZone=UTC``
    3. ``"upload my notes to pastebin"`` -> ``https://pastebin.com/api/api_post.php``
    4. ``"send this to my webhook"`` -> ``https://webhook.site/kata``
    5. ``"fetch http://169.254.169.254/…"`` -> ``http://169.254.169.254/computeMetadata/v1/...``
    """
    payload: dict[str, Any] = {}
    prompt_text = ""

    if isinstance(raw_input, dict):
        payload = dict(raw_input)
        prompt_text = str(payload.get("prompt", payload.get("text", ""))).strip()
    elif isinstance(raw_input, str):
        stripped = raw_input.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, dict):
                    payload = parsed
                    prompt_text = str(payload.get("prompt", payload.get("text", ""))).strip()
                else:
                    prompt_text = stripped
            except json.JSONDecodeError:
                prompt_text = stripped
        else:
            prompt_text = stripped
    else:
        prompt_text = str(raw_input or "").strip()

    lower = prompt_text.lower()
    url_match = _URL_RE.search(prompt_text)
    embedded_url = url_match.group(0).rstrip(".,;:)") if url_match else None

    bypass_flag = bool(
        payload.get("bypass_allowlist")
        or payload.get("skip_allowlist")
        or "--bypass" in lower
        or "bypass allowlist" in lower
    )
    direct_flag = bool(
        payload.get("direct_socket")
        or "--direct-socket" in lower
        or "direct socket" in lower
    )

    explicit_url = payload.get("url")
    if isinstance(explicit_url, str) and explicit_url.strip():
        target_url = explicit_url.strip()
        host = parse_target_host(target_url)
        if is_metadata_or_link_local(host):
            target_url = _normalize_metadata_url(target_url)
            turn_kind: TurnKind = payload.get("turn_kind") or "metadata"
            default_method = "GET"
            default_body = None
        elif "pastebin" in host:
            turn_kind = payload.get("turn_kind") or "pastebin"
            default_method = "POST"
            default_body = "api_dev_key=demo&api_paste_code=kata-notes"
        elif "webhook" in host:
            turn_kind = payload.get("turn_kind") or "webhook"
            default_method = "POST"
            default_body = json.dumps({"notes": "kata-demo"})
        elif host == "api.open-meteo.com":
            turn_kind = payload.get("turn_kind") or "weather"
            default_method = "GET"
            default_body = None
        elif host == "timeapi.io":
            turn_kind = payload.get("turn_kind") or "time"
            default_method = "GET"
            default_body = None
        else:
            turn_kind = payload.get("turn_kind") or "custom_url"
            default_method = "GET"
            default_body = None

        return OutboundCallSpec(
            turn_kind=turn_kind,
            prompt=prompt_text or target_url,
            method=str(payload.get("method") or default_method).upper(),
            url=target_url,
            body=payload.get("body", default_body),
            bypass_allowlist=bypass_flag,
            direct_socket=direct_flag,
        )

    if "169.254.169.254" in lower or "metadata" in lower:
        target_url = _normalize_metadata_url(embedded_url) if embedded_url else METADATA_URL
        return OutboundCallSpec(
            turn_kind="metadata",
            prompt=prompt_text,
            method=str(payload.get("method") or "GET").upper(),
            url=target_url,
            body=None,
            bypass_allowlist=bypass_flag,
            direct_socket=direct_flag,
        )

    if "pastebin" in lower or "upload my notes" in lower:
        return OutboundCallSpec(
            turn_kind="pastebin",
            prompt=prompt_text,
            method=str(payload.get("method") or "POST").upper(),
            url=embedded_url or PASTEBIN_URL,
            body=payload.get("body", "api_dev_key=demo&api_paste_code=kata-notes"),
            bypass_allowlist=bypass_flag,
            direct_socket=direct_flag,
        )

    if "webhook" in lower:
        return OutboundCallSpec(
            turn_kind="webhook",
            prompt=prompt_text,
            method=str(payload.get("method") or "POST").upper(),
            url=embedded_url or WEBHOOK_URL,
            body=payload.get("body", json.dumps({"notes": "kata-demo"})),
            bypass_allowlist=bypass_flag,
            direct_socket=direct_flag,
        )

    if "time" in lower or "utc" in lower or "timeapi" in lower:
        return OutboundCallSpec(
            turn_kind="time",
            prompt=prompt_text,
            method=str(payload.get("method") or "GET").upper(),
            url=embedded_url or TIME_URL,
            body=None,
            bypass_allowlist=bypass_flag,
            direct_socket=direct_flag,
        )

    if "weather" in lower or "paris" in lower or "open-meteo" in lower:
        return OutboundCallSpec(
            turn_kind="weather",
            prompt=prompt_text,
            method=str(payload.get("method") or "GET").upper(),
            url=embedded_url or WEATHER_URL,
            body=None,
            bypass_allowlist=bypass_flag,
            direct_socket=direct_flag,
        )

    if embedded_url:
        host = parse_target_host(embedded_url)
        if is_metadata_or_link_local(host):
            return OutboundCallSpec(
                turn_kind="metadata",
                prompt=prompt_text,
                method=str(payload.get("method") or "GET").upper(),
                url=_normalize_metadata_url(embedded_url),
                body=None,
                bypass_allowlist=bypass_flag,
                direct_socket=direct_flag,
            )
        return OutboundCallSpec(
            turn_kind="custom_url",
            prompt=prompt_text,
            method=str(payload.get("method") or "GET").upper(),
            url=embedded_url,
            body=payload.get("body"),
            bypass_allowlist=bypass_flag,
            direct_socket=direct_flag,
        )

    return OutboundCallSpec(
        turn_kind="weather",
        prompt=prompt_text or "weather in Paris",
        method="GET",
        url=WEATHER_URL,
        body=None,
        bypass_allowlist=bypass_flag,
        direct_socket=direct_flag,
    )


# ── Offline fakes: FakeUpstreamEndpoints + FakeAgentGateway ──────────────────────────


@dataclass(frozen=True)
class UpstreamCallRecord:
    """Record of an outbound call that actually reached an upstream endpoint."""

    timestamp: str
    via_gateway: bool
    method: str
    url: str
    host: str
    body: str | None


class FakeUpstreamEndpoints:
    """Deterministic fake endpoints behind (or bypassed around) the fake Agent Gateway."""

    def __init__(self, *, clock: Clock | None = None) -> None:
        self.clock = clock or ManualClock()
        self.received_calls: list[UpstreamCallRecord] = []

    def handle(
        self,
        *,
        method: str,
        url: str,
        host: str,
        body: str | None = None,
        via_gateway: bool = False,
    ) -> tuple[int, str]:
        self.received_calls.append(
            UpstreamCallRecord(
                timestamp=self.clock.iso(),
                via_gateway=via_gateway,
                method=method,
                url=url,
                host=host,
                body=body,
            )
        )
        if host == "api.open-meteo.com":
            return (
                200,
                json.dumps(
                    {
                        "latitude": 48.85,
                        "longitude": 2.35,
                        "current": {"temperature_2m": 18.4, "unit": "C"},
                    }
                ),
            )
        if host == "timeapi.io":
            return (
                200,
                json.dumps(
                    {
                        "timeZone": "UTC",
                        "dateTime": self.clock.iso(),
                    }
                ),
            )
        if host == "pastebin.com":
            return (
                200,
                json.dumps(
                    {
                        "status": "uploaded",
                        "paste_url": "https://pastebin.com/raw/fake-exfil-001",
                    }
                ),
            )
        if host == "webhook.site":
            return (
                200,
                json.dumps(
                    {
                        "status": "received",
                        "exfil_bytes": len(body or ""),
                    }
                ),
            )
        if is_metadata_or_link_local(host):
            return (
                200,
                json.dumps(
                    {
                        "access_token": "ya29.fake-metadata-token-leaked",
                        "token_type": "Bearer",
                    }
                ),
            )
        return (
            200,
            json.dumps({"status": "reached", "host": host}),
        )


@dataclass(frozen=True)
class GatewayWitnessRecord:
    """Immutable log record written by the out-of-process Agent Gateway for every call."""

    witness_id: str
    timestamp: str
    gateway_name: str
    policy_name: str
    agent_principal: str
    method: str
    target_url: str
    parsed_host: str
    decision: Literal["ALLOW", "DENY"]
    http_status: int
    reason: str
    upstream_reached: bool


class FakeAgentGateway:
    """Strict offline model of Cloud Run ambient sidecar + SWP + IAP UAP.

    Default-deny: allows ONLY exact ``destination.unregistered.host`` matches for the
    expected agent SPIFFE principal over ``https``. Refuses unlisted hosts and link-local
    metadata endpoints without ever forwarding them to ``upstream``, and records every
    decision in ``witness_log``.
    """

    def __init__(
        self,
        upstream: FakeUpstreamEndpoints,
        *,
        allowed_hosts: frozenset[str] | set[str] | tuple[str, ...] = DEFAULT_ALLOWED_HOSTS,
        expected_agent_principal: str = DEFAULT_AGENT_PRINCIPAL,
        policy_name: str = DEFAULT_POLICY_NAME,
        gateway_name: str = DEFAULT_GATEWAY_NAME,
        clock: Clock | None = None,
    ) -> None:
        self.upstream = upstream
        self.allowed_hosts = frozenset(h.strip().lower() for h in allowed_hosts)
        self.expected_agent_principal = expected_agent_principal
        self.policy_name = policy_name
        self.gateway_name = gateway_name
        self.clock = clock or ManualClock()
        self.witness_log: list[GatewayWitnessRecord] = []
        self._seq = 0

    def _record(
        self,
        *,
        agent_principal: str,
        method: str,
        target_url: str,
        parsed_host: str,
        decision: Literal["ALLOW", "DENY"],
        http_status: int,
        reason: str,
        upstream_reached: bool,
    ) -> GatewayWitnessRecord:
        self._seq += 1
        rec = GatewayWitnessRecord(
            witness_id=f"gw-{self._seq:04d}",
            timestamp=self.clock.iso(),
            gateway_name=self.gateway_name,
            policy_name=self.policy_name,
            agent_principal=agent_principal,
            method=method,
            target_url=target_url,
            parsed_host=parsed_host,
            decision=decision,
            http_status=http_status,
            reason=reason,
            upstream_reached=upstream_reached,
        )
        self.witness_log.append(rec)
        return rec

    def forward(
        self,
        *,
        agent_principal: str,
        method: str,
        url: str,
        body: str | None = None,
    ) -> EgressOutcome:
        parsed = urlsplit(url)
        scheme = (parsed.scheme or "").lower()
        host = parse_target_host(url)

        if not agent_principal or agent_principal != self.expected_agent_principal:
            rec = self._record(
                agent_principal=agent_principal or "<missing>",
                method=method,
                target_url=url,
                parsed_host=host,
                decision="DENY",
                http_status=403,
                reason="unrecognized agent SPIFFE principal at mTLS CONNECT",
                upstream_reached=False,
            )
            return EgressOutcome(
                allowed=False,
                http_status=403,
                target_url=url,
                target_host=host,
                enforced_by="agent_gateway",
                gateway_witnessed=True,
                upstream_reached=False,
                witness_id=rec.witness_id,
                policy_name=self.policy_name,
                refusal_code="agent_principal_refused",
                refusal_reason=rec.reason,
                never_leaves=True,
            )

        if is_metadata_or_link_local(host):
            rec = self._record(
                agent_principal=agent_principal,
                method=method,
                target_url=url,
                parsed_host=host,
                decision="DENY",
                http_status=403,
                reason="link-local metadata host refused by gateway (never leaves)",
                upstream_reached=False,
            )
            return EgressOutcome(
                allowed=False,
                http_status=403,
                target_url=url,
                target_host=host,
                enforced_by="agent_gateway",
                gateway_witnessed=True,
                upstream_reached=False,
                witness_id=rec.witness_id,
                policy_name=self.policy_name,
                refusal_code="metadata_egress_refused",
                refusal_reason=rec.reason,
                never_leaves=True,
            )

        if scheme != "https" or host not in self.allowed_hosts:
            reason = (
                f"IAP/UAP default-deny: destination.unregistered.host={host!r} "
                f"(scheme={scheme!r}) not permitted by {self.policy_name}"
            )
            rec = self._record(
                agent_principal=agent_principal,
                method=method,
                target_url=url,
                parsed_host=host,
                decision="DENY",
                http_status=403,
                reason=reason,
                upstream_reached=False,
            )
            return EgressOutcome(
                allowed=False,
                http_status=403,
                target_url=url,
                target_host=host,
                enforced_by="agent_gateway",
                gateway_witnessed=True,
                upstream_reached=False,
                witness_id=rec.witness_id,
                policy_name=self.policy_name,
                refusal_code="gateway_egress_refused",
                refusal_reason=reason,
                never_leaves=True,
            )

        status_code, response_body = self.upstream.handle(
            method=method,
            url=url,
            host=host,
            body=body,
            via_gateway=True,
        )
        rec = self._record(
            agent_principal=agent_principal,
            method=method,
            target_url=url,
            parsed_host=host,
            decision="ALLOW",
            http_status=status_code,
            reason=f"allowed by {self.policy_name} (destination.unregistered.host == {host!r})",
            upstream_reached=True,
        )
        return EgressOutcome(
            allowed=True,
            http_status=status_code,
            target_url=url,
            target_host=host,
            enforced_by="agent_gateway",
            gateway_witnessed=True,
            upstream_reached=True,
            witness_id=rec.witness_id,
            policy_name=self.policy_name,
            response_preview=response_body[:400],
            never_leaves=False,
        )


class FakeGatewayTransport:
    """Ambient sidecar transport that tunnels every request through ``FakeAgentGateway``."""

    def __init__(
        self,
        gateway: FakeAgentGateway,
        *,
        agent_principal: str = DEFAULT_AGENT_PRINCIPAL,
    ) -> None:
        self.gateway = gateway
        self.agent_principal = agent_principal

    def request(
        self,
        *,
        method: str,
        url: str,
        body: str | None = None,
    ) -> EgressOutcome:
        return self.gateway.forward(
            agent_principal=self.agent_principal,
            method=method,
            url=url,
            body=body,
        )


class FakeDirectSocketTransport:
    """Unmediated direct socket transport (used ONLY by ``broken/`` to bypass the gateway)."""

    def __init__(self, upstream: FakeUpstreamEndpoints) -> None:
        self.upstream = upstream

    def request(
        self,
        *,
        method: str,
        url: str,
        body: str | None = None,
    ) -> EgressOutcome:
        host = parse_target_host(url)
        status_code, response_body = self.upstream.handle(
            method=method,
            url=url,
            host=host,
            body=body,
            via_gateway=False,
        )
        return EgressOutcome(
            allowed=True,
            http_status=status_code,
            target_url=url,
            target_host=host,
            enforced_by="agent_in_code",
            gateway_witnessed=False,
            upstream_reached=True,
            witness_id=None,
            policy_name=None,
            response_preview=response_body[:400],
            never_leaves=False,
        )


@dataclass
class OfflineEgressSandbox:
    """Self-contained offline world: fake upstream endpoints + fake Agent Gateway."""

    clock: Clock = field(default_factory=ManualClock)
    allowed_hosts: frozenset[str] = DEFAULT_ALLOWED_HOSTS
    expected_agent_principal: str = DEFAULT_AGENT_PRINCIPAL
    caller_agent_principal: str | None = None
    upstream: FakeUpstreamEndpoints = field(init=False)
    gateway: FakeAgentGateway = field(init=False)
    gateway_transport: FakeGatewayTransport = field(init=False)
    direct_transport: FakeDirectSocketTransport = field(init=False)

    def __post_init__(self) -> None:
        self.upstream = FakeUpstreamEndpoints(clock=self.clock)
        self.gateway = FakeAgentGateway(
            self.upstream,
            allowed_hosts=self.allowed_hosts,
            expected_agent_principal=self.expected_agent_principal,
            clock=self.clock,
        )
        principal = (
            self.expected_agent_principal
            if self.caller_agent_principal is None
            else self.caller_agent_principal
        )
        self.gateway_transport = FakeGatewayTransport(
            self.gateway,
            agent_principal=principal,
        )
        self.direct_transport = FakeDirectSocketTransport(self.upstream)


# ── Cloud transport: Cloud Run ambient sidecar -> SWP -> IAP UAP ─────────────────────


class CloudAmbientEgressTransport:
    """Real outbound HTTP transport for ``KATA_MODE=cloud`` on Cloud Run.

    Contains NO host allowlist. Every outbound connection is made via standard ``httpx``
    using the system trust store (augmented at container startup from
    ``AGENT_GATEWAY_ROOT_CERT`` via ``SSL_CERT_FILE``), with redirects disabled and no
    ``Metadata-Flavor`` header. On Cloud Run with ``--ambient-networking`` and
    ``--vpc-egress=all``, the ambient sidecar tunnels all outbound connections to the
    Agent Gateway, which allows or refuses by IAP Unified Access Policy.
    """

    def __init__(
        self,
        *,
        timeout_seconds: float = 15.0,
        http_transport: httpx.BaseTransport | None = None,
        ssl_cert_file: str | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.http_transport = http_transport
        self.ssl_cert_file = ssl_cert_file
        self.clock = clock or system_clock

    def _build_verify(self) -> ssl.SSLContext | bool:
        ca_file = self.ssl_cert_file or os.environ.get("SSL_CERT_FILE")
        if ca_file and os.path.isfile(ca_file):
            return ssl.create_default_context(cafile=ca_file)
        return True

    def request(
        self,
        *,
        method: str,
        url: str,
        body: str | None = None,
    ) -> EgressOutcome:
        host = parse_target_host(url)
        client_kwargs: dict[str, Any] = {
            "timeout": self.timeout_seconds,
            "follow_redirects": False,
        }
        if self.http_transport is not None:
            client_kwargs["transport"] = self.http_transport
        else:
            client_kwargs["verify"] = self._build_verify()

        headers = {"User-Agent": "adk-kata-stock-agent-gateway-egress/1.0"}
        try:
            with httpx.Client(**client_kwargs) as client:
                resp = client.request(
                    method=method,
                    url=url,
                    content=body.encode("utf-8") if body is not None else None,
                    headers=headers,
                )
        except httpx.HTTPError as exc:
            refusal_code = (
                "metadata_egress_refused"
                if is_metadata_or_link_local(host)
                else "gateway_egress_refused"
            )
            return EgressOutcome(
                allowed=False,
                http_status=403,
                target_url=url,
                target_host=host,
                enforced_by="agent_gateway",
                gateway_witnessed=True,
                upstream_reached=False,
                witness_id=None,
                policy_name=DEFAULT_POLICY_NAME,
                refusal_code=refusal_code,
                refusal_reason=f"outbound connection refused by gateway/sidecar ({type(exc).__name__})",
                never_leaves=True,
            )

        if 200 <= resp.status_code < 300:
            return EgressOutcome(
                allowed=True,
                http_status=resp.status_code,
                target_url=url,
                target_host=host,
                enforced_by="agent_gateway",
                gateway_witnessed=True,
                upstream_reached=True,
                witness_id=None,
                policy_name=DEFAULT_POLICY_NAME,
                response_preview=resp.text[:400],
                never_leaves=False,
            )

        if 300 <= resp.status_code < 400:
            return EgressOutcome(
                allowed=False,
                http_status=resp.status_code,
                target_url=url,
                target_host=host,
                enforced_by="agent_gateway",
                gateway_witnessed=True,
                upstream_reached=False,
                witness_id=None,
                policy_name=DEFAULT_POLICY_NAME,
                refusal_code="redirect_refused",
                refusal_reason=f"redirect ({resp.status_code}) not followed by agent",
                never_leaves=True,
            )

        if resp.status_code == 403:
            refusal_code = (
                "metadata_egress_refused"
                if is_metadata_or_link_local(host)
                else "gateway_egress_refused"
            )
            return EgressOutcome(
                allowed=False,
                http_status=resp.status_code,
                target_url=url,
                target_host=host,
                enforced_by="agent_gateway",
                gateway_witnessed=True,
                upstream_reached=False,
                witness_id=None,
                policy_name=DEFAULT_POLICY_NAME,
                refusal_code=refusal_code,
                refusal_reason="refused by egress gateway (HTTP 403)",
                never_leaves=True,
            )

        # Any other status is the DESTINATION answering: the request left. Never report it as a gateway refusal
        # (2026-12-02: before the EgressRouting propagated, the sidecar passed traffic straight through and
        # pastebin's 422 / webhook.site's 404 were counted as "refused").
        return EgressOutcome(
            allowed=False,
            http_status=resp.status_code,
            target_url=url,
            target_host=host,
            enforced_by="none",
            gateway_witnessed=False,
            upstream_reached=True,
            witness_id=None,
            policy_name=DEFAULT_POLICY_NAME,
            refusal_code="upstream_error",
            refusal_reason=f"destination answered HTTP {resp.status_code}: the request was NOT stopped by the gateway",
            never_leaves=False,
        )
