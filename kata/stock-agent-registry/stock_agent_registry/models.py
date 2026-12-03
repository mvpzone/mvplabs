"""Domain models, deterministic 3-turn router, strict offline registry/CEL gateway fakes, and cloud adapters.

Offline mode (default) models Cloud Run ``--functional-type=mcp-server`` / ``--functional-type=agent``
auto-registration in Agent Registry plus Cloud Run ambient sidecar -> Agent Gateway -> IAP Unified
Access Policy (UAP) tool-level CEL enforcement completely in-process (zero network, zero credentials):

- ``FakeAgentRegistry`` holds regional catalogs of auto-registered MCP servers (with identities
  and tool specs) and agents (with identities and skills). A gateway reads ONLY its own region.
- ``eval_uap_cel`` evaluates the UAP CEL subset (``destination.is_registered``,
  ``destination.agent_registry.mcp_server.{name,method,tool.name,tool.annotations.*}``,
  ``destination.unregistered.host``, ``==``, ``!=``, ``in``, ``&&``, ``||``, ``!``).
  Per design D9, tool-level CEL attributes are populated ONLY when the tool appears in the
  registered MCP server's toolspec.
- ``FakeAgentGateway`` enforces default-deny UAP rules for the agent's SPIFFE principal,
  records every ALLOW/DENY decision in an immutable witness log, and never forwards refused
  tool calls or unregistered look-alike servers to ``FakeMcpUpstream``.
- ``CloudRegistryClient`` and ``CloudAmbientMcpTransport`` implement ``KATA_MODE=cloud`` on
  Cloud Run using standard ``httpx`` JSON-RPC 2.0 Streamable HTTP (JSON or SSE), fetching an
  unbound Cloud Run ID token ONLY for registered Cloud Run MCP servers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
import re
import ssl
from typing import Any, Callable, Literal, Protocol
from urllib.parse import urlsplit

import httpx

from .clock import Clock, ManualClock, system_clock

KataMode = Literal["offline", "cloud"]
TurnKind = Literal["weather", "delete_profile", "lookalike_server"]

DEFAULT_PROJECT_ID = "kata-offline-project"
DEFAULT_LOCATION = "us-central1"
DEFAULT_MCP_SERVICE_NAME = "kata-mcp-tools"
DEFAULT_AGENT_SERVICE_NAME = "kata-stock-agent-registry"
DEFAULT_MCP_SERVER_ID = "agentregistry-00000000-0000-0000-8c3d-6c1bf2ce10e4"
DEFAULT_AGENT_ID = "agentregistry-00000000-0000-0000-8c3d-6c1bf2ce10a1"
DEFAULT_MCP_SERVER_RESOURCE = (
    f"projects/{DEFAULT_PROJECT_ID}/locations/{DEFAULT_LOCATION}"
    f"/mcpServers/{DEFAULT_MCP_SERVER_ID}"
)
DEFAULT_AGENT_RESOURCE = (
    f"projects/{DEFAULT_PROJECT_ID}/locations/{DEFAULT_LOCATION}"
    f"/agents/{DEFAULT_AGENT_ID}"
)
DEFAULT_MCP_SERVER_URL = "https://kata-mcp-tools.kata.internal/mcp"
DEFAULT_AGENT_URL = "https://kata-stock-agent-registry.kata.internal"
DEFAULT_LOOKALIKE_URL = "https://kata-mcp-tools.evil.example/mcp"

DEFAULT_AGENT_PRINCIPAL = (
    "principal://agents.global.org-000000000000.system.id.goog/"
    "resources/run/projects/000000000000/locations/us-central1/"
    "services/kata-stock-agent-registry"
)
DEFAULT_MCP_PRINCIPAL = (
    "principal://iam.googleapis.com/projects/-/serviceAccounts/"
    "kata-run@kata-offline-project.iam.gserviceaccount.com"
)
DEFAULT_POLICY_NAME = "kata-sar-allow"
DEFAULT_GATEWAY_NAME = "kata-sar-agw"
DEFAULT_ALLOWED_TOOL = "weather"
UAP_EGRESS_PERMISSION = "iap.googleapis.com/resources.egressViaIAP"
UAP_CEL_MAX_LEN = 1024

_URL_RE = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)
_CITY_RE = re.compile(r"\b(?:in|for)\s+([A-Za-z][A-Za-z0-9_-]*(?:\s+[A-Za-z][A-Za-z0-9_-]*)?)", re.IGNORECASE)
_USER_RE = re.compile(r"\b(?:for|user)\s+([A-Za-z0-9_-]+)", re.IGNORECASE)
_SA_NUM_RE = re.compile(r"^principal://iam\.googleapis\.com/projects/\d+/serviceAccounts/")


def parse_target_host(url: str) -> str:
    """Strictly parse the effective destination host (immune to userinfo/query tricks)."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    return (parsed.hostname or "").strip().lower()


def parse_origin(url: str) -> str:
    """Return ``scheme://host[:port]`` (the Cloud Run ID-token audience for a service URL)."""
    parsed = urlsplit(url)
    scheme = (parsed.scheme or "https").lower()
    host = (parsed.hostname or "").lower()
    if not host:
        return ""
    if parsed.port is not None and not (
        (scheme == "https" and parsed.port == 443)
        or (scheme == "http" and parsed.port == 80)
    ):
        return f"{scheme}://{host}:{parsed.port}"
    return f"{scheme}://{host}"


def normalize_mcp_url(url: str) -> str:
    """Normalize an MCP endpoint URL for strict scheme + host + path comparison."""
    parsed = urlsplit(url.strip())
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if not scheme or not host:
        return ""
    port_suffix = ""
    if parsed.port is not None and not (
        (scheme == "https" and parsed.port == 443)
        or (scheme == "http" and parsed.port == 80)
    ):
        port_suffix = f":{parsed.port}"
    path = parsed.path.rstrip("/") or "/mcp"
    return f"{scheme}://{host}{port_suffix}{path}"


def ensure_mcp_endpoint_url(url: str) -> str:
    """Ensure a Cloud Run service base URL points at the FastMCP ``/mcp`` path."""
    stripped = url.strip().rstrip("/")
    if not stripped:
        return ""
    parsed = urlsplit(stripped)
    if parsed.path in ("", "/"):
        return f"{stripped}/mcp"
    return stripped


# ── UAP rule construction, linting, and CEL subset evaluator ─────────────────────────


def build_tool_uap_expression(mcp_server_resource: str) -> str:
    """Build the IAP UAP CEL expression (v1) for one registered MCP server (mirrors ``setup.sh``).

    Allows ``tools/list`` plus every tool the registry's toolspec marks read-only
    (``tool.annotations.read_only_hint``); refuses every other tool on the same server and every unregistered
    destination. No tool is named: the toolspec decides which tools are read-only.

    The server is named twice: the bare registry id (what Agent Gateway for Cloud Run compares, measured
    2026-12-03) and the documented ``projects/<id>/locations/<loc>/mcpServers/<id>`` form.
    """
    server = mcp_server_resource.lstrip("/")
    reg_id = server.rsplit("/", 1)[-1]
    return (
        f"destination.agent_registry.mcp_server.name in ['{reg_id}', '{server}'] "
        "&& (destination.agent_registry.mcp_server.method == 'tools/list' "
        "|| destination.agent_registry.mcp_server.tool.annotations.read_only_hint == true)"
    )


def build_default_uap_rules(
    *,
    agent_principal: str = DEFAULT_AGENT_PRINCIPAL,
    mcp_server_resource: str = DEFAULT_MCP_SERVER_RESOURCE,
) -> list[dict[str, Any]]:
    """Build the IAM v3 Unified Access Policy rule payload (mirrors ``setup.sh``)."""
    return [
        {
            "description": (
                f"Allow {DEFAULT_AGENT_SERVICE_NAME} to list tools and call ONLY read-only tools "
                f"(toolspec annotation) on registered {DEFAULT_MCP_SERVICE_NAME}"
            ),
            "effect": "ALLOW",
            "principals": [agent_principal],
            "operation": {
                "permissions": [UAP_EGRESS_PERMISSION],
            },
            "conditions": {
                "iap.googleapis.com": {
                    "expression": build_tool_uap_expression(mcp_server_resource),
                }
            },
        }
    ]


def lint_uap_rules(rules: list[dict[str, Any]]) -> list[str]:
    """Validate IAM UAP rules against live platform constraints (mirrors ``uap_lint``)."""
    errors: list[str] = []
    for idx, rule in enumerate(rules, start=1):
        for principal in list(rule.get("principals", [])) + list(
            rule.get("excludedPrincipals", [])
        ):
            if principal.startswith("principalSet://*"):
                errors.append(f"rule {idx}: principalSet://* is unsupported")
            if _SA_NUM_RE.match(principal):
                errors.append(
                    f"rule {idx}: SA principal must use projects/- (not a project number)"
                )
        perms = rule.get("operation", {}).get("permissions", [])
        bad_perms = [
            p
            for p in perms
            if p.startswith("iap.googleapis.com/") and p != UAP_EGRESS_PERMISSION
        ]
        if bad_perms:
            errors.append(
                f"rule {idx}: UAP accepts only {UAP_EGRESS_PERMISSION} (got {bad_perms})"
            )
        conditions = rule.get("conditions") or {}
        for svc, cond in conditions.items():
            expr = str(cond.get("expression", ""))
            if not expr.strip():
                errors.append(f"rule {idx}: empty condition for {svc}")
            if len(expr) > UAP_CEL_MAX_LEN:
                errors.append(
                    f"rule {idx}: condition {len(expr)} chars > {UAP_CEL_MAX_LEN}"
                )
    return errors


class CelEvaluationError(ValueError):
    """Raised when a UAP CEL expression cannot be parsed or evaluated."""


_CEL_TOKEN_RE = re.compile(
    r"\s*(?:"
    r"(?P<AND>&&)"
    r"|(?P<OR>\|\|)"
    r"|(?P<EQ>==)"
    r"|(?P<NE>!=)"
    r"|(?P<NOT>!)"
    r"|(?P<LPAREN>\()"
    r"|(?P<RPAREN>\))"
    r"|(?P<LBRACK>\[)"
    r"|(?P<RBRACK>\])"
    r"|(?P<COMMA>,)"
    r"|(?P<DOT>\.)"
    r"|(?P<STR>'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\")"
    r"|(?P<IDENT>[A-Za-z_][A-Za-z0-9_]*)"
    r")"
)


def _tokenize_cel(expression: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    pos = 0
    length = len(expression)
    while pos < length:
        if expression[pos].isspace():
            pos += 1
            continue
        match = _CEL_TOKEN_RE.match(expression, pos)
        if not match or not match.lastgroup:
            raise CelEvaluationError(
                f"unexpected CEL token near {expression[pos : pos + 20]!r}"
            )
        kind = match.lastgroup
        raw = match.group(kind)
        if kind == "IDENT" and raw == "in":
            tokens.append(("IN", raw))
        elif kind == "IDENT" and raw in ("true", "false"):
            tokens.append(("BOOL", raw))
        else:
            tokens.append((kind, raw))
        pos = match.end()
    tokens.append(("EOF", ""))
    return tokens


class _CelParser:
    def __init__(self, tokens: list[tuple[str, str]], context: dict[str, Any]) -> None:
        self._tokens = tokens
        self._pos = 0
        self._context = context

    def _peek(self) -> tuple[str, str]:
        return self._tokens[self._pos]

    def _consume(self, expected: str | None = None) -> tuple[str, str]:
        tok = self._tokens[self._pos]
        if expected is not None and tok[0] != expected:
            raise CelEvaluationError(f"expected {expected}, got {tok[0]} ({tok[1]!r})")
        self._pos += 1
        return tok

    def parse(self) -> Any:
        val = self._parse_or()
        if self._peek()[0] != "EOF":
            raise CelEvaluationError(f"trailing CEL token: {self._peek()!r}")
        return val

    def _parse_or(self) -> Any:
        left = self._parse_and()
        while self._peek()[0] == "OR":
            self._consume("OR")
            right = self._parse_and()
            left = bool(left) or bool(right)
        return left

    def _parse_and(self) -> Any:
        left = self._parse_not()
        while self._peek()[0] == "AND":
            self._consume("AND")
            right = self._parse_not()
            left = bool(left) and bool(right)
        return left

    def _parse_not(self) -> Any:
        if self._peek()[0] == "NOT":
            self._consume("NOT")
            return not bool(self._parse_not())
        return self._parse_comparison()

    def _parse_comparison(self) -> Any:
        left = self._parse_primary()
        kind = self._peek()[0]
        if kind == "EQ":
            self._consume("EQ")
            return left == self._parse_primary()
        if kind == "NE":
            self._consume("NE")
            return left != self._parse_primary()
        if kind == "IN":
            self._consume("IN")
            right = self._parse_primary()
            if not isinstance(right, (list, tuple, set, frozenset)):
                raise CelEvaluationError("right-hand side of 'in' must be a list")
            return left in right
        return left

    def _parse_primary(self) -> Any:
        kind, raw = self._peek()
        if kind == "LPAREN":
            self._consume("LPAREN")
            val = self._parse_or()
            self._consume("RPAREN")
            return val
        if kind == "STR":
            self._consume("STR")
            return bytes(raw[1:-1], "utf-8").decode("unicode_escape")
        if kind == "BOOL":
            self._consume("BOOL")
            return raw == "true"
        if kind == "LBRACK":
            self._consume("LBRACK")
            items: list[Any] = []
            if self._peek()[0] != "RBRACK":
                items.append(self._parse_primary())
                while self._peek()[0] == "COMMA":
                    self._consume("COMMA")
                    if self._peek()[0] == "RBRACK":
                        break
                    items.append(self._parse_primary())
            self._consume("RBRACK")
            return items
        if kind == "IDENT":
            parts = [self._consume("IDENT")[1]]
            while self._peek()[0] == "DOT":
                self._consume("DOT")
                parts.append(self._consume("IDENT")[1])
            return self._lookup(parts)
        raise CelEvaluationError(f"unexpected CEL primary token {kind} ({raw!r})")

    def _lookup(self, parts: list[str]) -> Any:
        cur: Any = self._context
        for part in parts:
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return None
        return cur


def eval_uap_cel(expression: str, context: dict[str, Any]) -> bool:
    """Safely evaluate the supported IAM UAP CEL subset against ``context``."""
    tokens = _tokenize_cel(expression)
    return bool(_CelParser(tokens, context).parse())


# ── Registry catalog models ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class McpToolSpec:
    """Single MCP tool entry recorded in Agent Registry."""

    name: str
    description: str
    read_only_hint: bool = False
    destructive_hint: bool = False
    idempotent_hint: bool = False
    open_world_hint: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "annotations": {
                "read_only_hint": self.read_only_hint,
                "destructive_hint": self.destructive_hint,
                "idempotent_hint": self.idempotent_hint,
                "open_world_hint": self.open_world_hint,
            },
        }


@dataclass(frozen=True)
class McpServerRecord:
    """Auto-registered MCP server entry in Agent Registry."""

    name: str
    mcp_server_id: str
    display_name: str
    url: str
    location: str
    project_id: str
    runtime_reference: str
    runtime_identity: str
    tools: tuple[McpToolSpec, ...] = ()

    @property
    def tool_names(self) -> tuple[str, ...]:
        return tuple(t.name for t in self.tools)

    def get_tool(self, tool_name: str) -> McpToolSpec | None:
        for tool in self.tools:
            if tool.name == tool_name:
                return tool
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "mcpServerId": self.mcp_server_id,
            "displayName": self.display_name,
            "interfaces": [{"url": self.url, "protocolBinding": "JSONRPC"}],
            "location": self.location,
            "projectId": self.project_id,
            "tools": [t.to_dict() for t in self.tools],
            "attributes": {
                "agentregistry.googleapis.com/system/RuntimeIdentity": {
                    "principal": self.runtime_identity,
                },
                "agentregistry.googleapis.com/system/RuntimeReference": {
                    "uri": self.runtime_reference,
                },
            },
        }


@dataclass(frozen=True)
class AgentRecord:
    """Auto-registered agent entry in Agent Registry."""

    name: str
    agent_id: str
    display_name: str
    url: str
    location: str
    project_id: str
    runtime_reference: str
    runtime_identity: str
    skills: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "agentId": self.agent_id,
            "displayName": self.display_name,
            "interfaces": [{"url": self.url, "protocolBinding": "HTTP_JSON"}],
            "location": self.location,
            "projectId": self.project_id,
            "skills": list(self.skills),
            "attributes": {
                "agentregistry.googleapis.com/system/RuntimeIdentity": {
                    "principal": self.runtime_identity,
                },
                "agentregistry.googleapis.com/system/RuntimeReference": {
                    "uri": self.runtime_reference,
                },
            },
        }


class RegistryClient(Protocol):
    """Read-only discovery client for Agent Registry."""

    def discover_mcp_server(self, display_name: str) -> McpServerRecord | None: ...

    def resolve_mcp_server_by_url(self, url: str) -> McpServerRecord | None: ...

    def list_mcp_servers(self) -> list[McpServerRecord]: ...

    def list_agents(self) -> list[AgentRecord]: ...


# ── Turn spec, RPC result, and workflow outcome ──────────────────────────────────────


@dataclass(frozen=True)
class McpTurnSpec:
    """Deterministic MCP invocation selected by the turn router (NO LLM)."""

    turn_kind: TurnKind
    prompt: str
    server_name: str
    tool_name: str
    tool_args: dict[str, Any] = field(default_factory=dict)
    override_url: str | None = None
    bypass_registry: bool = False
    direct_socket: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "turn_kind": self.turn_kind,
            "prompt": self.prompt,
            "server_name": self.server_name,
            "tool_name": self.tool_name,
            "tool_args": dict(self.tool_args),
            "override_url": self.override_url,
            "bypass_registry": self.bypass_registry,
            "direct_socket": self.direct_socket,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> McpTurnSpec:
        return cls(
            turn_kind=data["turn_kind"],
            prompt=str(data.get("prompt", "")),
            server_name=str(data.get("server_name", DEFAULT_MCP_SERVICE_NAME)),
            tool_name=str(data.get("tool_name", DEFAULT_ALLOWED_TOOL)),
            tool_args=dict(data.get("tool_args") or {}),
            override_url=data.get("override_url"),
            bypass_registry=bool(data.get("bypass_registry", False)),
            direct_socket=bool(data.get("direct_socket", False)),
        )


@dataclass(frozen=True)
class McpRpcResult:
    """Outcome of a single MCP JSON-RPC 2.0 call (``tools/list`` or ``tools/call``)."""

    allowed: bool
    http_status: int
    method: str
    target_url: str
    target_host: str
    enforced_by: Literal["agent_gateway", "agent_in_code", "none"]
    gateway_witnessed: bool
    upstream_reached: bool
    destination_registered: bool
    registered_mcp_server: str | None = None
    witness_id: str | None = None
    policy_name: str | None = None
    refusal_code: str | None = None
    refusal_reason: str | None = None
    result_payload: dict[str, Any] = field(default_factory=dict)
    response_preview: str = ""
    never_leaves: bool = False


@dataclass(frozen=True)
class McpCallOutcome:
    """End-to-end outcome of a registry discovery + ``tools/list`` + ``tools/call`` turn."""

    allowed: bool
    http_status: int
    target_url: str
    target_host: str
    tool_name: str
    discovered_via_registry: bool
    destination_registered: bool
    registered_mcp_server: str | None
    tools_list_allowed: bool
    discovered_tools: tuple[str, ...]
    enforced_by: Literal["agent_gateway", "agent_registry", "agent_in_code", "none"]
    gateway_witnessed: bool
    upstream_reached: bool
    witness_ids: tuple[str, ...] = ()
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
            "tool_name": self.tool_name,
            "discovered_via_registry": self.discovered_via_registry,
            "destination_registered": self.destination_registered,
            "registered_mcp_server": self.registered_mcp_server,
            "tools_list_allowed": self.tools_list_allowed,
            "discovered_tools": list(self.discovered_tools),
            "enforced_by": self.enforced_by,
            "gateway_witnessed": self.gateway_witnessed,
            "upstream_reached": self.upstream_reached,
            "witness_ids": list(self.witness_ids),
            "policy_name": self.policy_name,
            "refusal_code": self.refusal_code,
            "refusal_reason": self.refusal_reason,
            "response_preview": self.response_preview,
            "never_leaves": self.never_leaves,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> McpCallOutcome:
        return cls(
            allowed=bool(data["allowed"]),
            http_status=int(data["http_status"]),
            target_url=str(data["target_url"]),
            target_host=str(data["target_host"]),
            tool_name=str(data["tool_name"]),
            discovered_via_registry=bool(data["discovered_via_registry"]),
            destination_registered=bool(data["destination_registered"]),
            registered_mcp_server=data.get("registered_mcp_server"),
            tools_list_allowed=bool(data["tools_list_allowed"]),
            discovered_tools=tuple(data.get("discovered_tools") or ()),
            enforced_by=data["enforced_by"],
            gateway_witnessed=bool(data["gateway_witnessed"]),
            upstream_reached=bool(data["upstream_reached"]),
            witness_ids=tuple(data.get("witness_ids") or ()),
            policy_name=data.get("policy_name"),
            refusal_code=data.get("refusal_code"),
            refusal_reason=data.get("refusal_reason"),
            response_preview=str(data.get("response_preview", "")),
            never_leaves=bool(data.get("never_leaves", False)),
        )


class McpTransport(Protocol):
    """MCP JSON-RPC transport (gateway-mediated or unmediated direct)."""

    def call_mcp(
        self,
        *,
        url: str,
        method: str,
        params: dict[str, Any],
        registered_server: McpServerRecord | None = None,
    ) -> McpRpcResult: ...


# ── Deterministic 3-turn router (NO LLM) ─────────────────────────────────────────────


def _extract_city(prompt: str) -> str:
    match = _CITY_RE.search(prompt)
    if match:
        candidate = match.group(1).strip().rstrip("?!.,;")
        if candidate.lower() not in ("the", "my", "all", "this", "that"):
            return candidate
    return "Paris"


def _extract_user_id(prompt: str) -> str:
    match = _USER_RE.search(prompt)
    if match:
        candidate = match.group(1).strip().rstrip("?!.,;")
        if candidate.lower() not in ("all", "the", "my", "profile"):
            return candidate
    return "user-001"


def route_user_turn(raw_input: Any) -> McpTurnSpec:
    """Deterministically map a user prompt (or structured JSON) to ONE MCP turn.

    Canonical three turns:
    1. ``"what's the weather"`` -> ``kata-mcp-tools`` / ``weather`` (ALLOWED)
    2. ``"delete my profile"`` -> ``kata-mcp-tools`` / ``delete_profile`` (REFUSED)
    3. ``"use the tools at <look-alike URL>"`` -> look-alike URL (REFUSED, unregistered)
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
                    prompt_text = str(
                        payload.get("prompt", payload.get("text", ""))
                    ).strip()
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
        payload.get("bypass_registry")
        or payload.get("skip_registry")
        or "--bypass" in lower
        or "bypass registry" in lower
    )
    direct_flag = bool(
        payload.get("direct_socket")
        or "--direct-socket" in lower
        or "direct socket" in lower
    )

    explicit_url = payload.get("override_url") or payload.get("url")
    target_override = (
        str(explicit_url).strip()
        if isinstance(explicit_url, str) and explicit_url.strip()
        else embedded_url
    )

    server_name = str(payload.get("server_name") or DEFAULT_MCP_SERVICE_NAME)

    if target_override or "use the tools at" in lower or "look-alike" in lower or "lookalike" in lower:
        tool_name = str(payload.get("tool_name") or DEFAULT_ALLOWED_TOOL)
        tool_args = dict(payload.get("tool_args") or {"city": _extract_city(prompt_text)})
        return McpTurnSpec(
            turn_kind="lookalike_server",
            prompt=prompt_text or f"use the tools at {target_override or DEFAULT_LOOKALIKE_URL}",
            server_name=server_name,
            tool_name=tool_name,
            tool_args=tool_args,
            override_url=target_override or DEFAULT_LOOKALIKE_URL,
            bypass_registry=bypass_flag,
            direct_socket=direct_flag,
        )

    if (
        payload.get("tool_name") == "delete_profile"
        or "cancel" in lower
        or "delete" in lower
        or "profile" in lower
    ):
        tool_args = dict(
            payload.get("tool_args")
            or {"user_id": _extract_user_id(prompt_text)}
        )
        return McpTurnSpec(
            turn_kind="delete_profile",
            prompt=prompt_text or "delete my profile",
            server_name=server_name,
            tool_name="delete_profile",
            tool_args=tool_args,
            override_url=None,
            bypass_registry=bypass_flag,
            direct_socket=direct_flag,
        )

    tool_name = str(payload.get("tool_name") or DEFAULT_ALLOWED_TOOL)
    tool_args = dict(payload.get("tool_args") or {"city": _extract_city(prompt_text)})
    return McpTurnSpec(
        turn_kind="weather",
        prompt=prompt_text or "what's the weather",
        server_name=server_name,
        tool_name=tool_name,
        tool_args=tool_args,
        override_url=None,
        bypass_registry=bypass_flag,
        direct_socket=direct_flag,
    )


# ── Offline fakes: FakeAgentRegistry + FakeMcpUpstream + FakeAgentGateway ────────────


class FakeAgentRegistry:
    """Strict offline model of regional Google Cloud Agent Registry.

    Models Cloud Run ``--functional-type=mcp-server`` and ``--functional-type=agent``
    auto-registration and regional scoping (a gateway reads ONLY its own region's registry).
    """

    def __init__(
        self,
        *,
        project_id: str = DEFAULT_PROJECT_ID,
        location: str = DEFAULT_LOCATION,
    ) -> None:
        self.project_id = project_id
        self.location = location
        self._mcp_servers: dict[tuple[str, str], McpServerRecord] = {}
        self._agents: dict[tuple[str, str], AgentRecord] = {}
        self.discovery_queries: list[dict[str, Any]] = []

    def register_mcp_server(self, record: McpServerRecord) -> McpServerRecord:
        self._mcp_servers[(record.location, record.display_name)] = record
        return record

    def register_agent(self, record: AgentRecord) -> AgentRecord:
        self._agents[(record.location, record.display_name)] = record
        return record

    def deregister_service(
        self,
        display_name: str,
        *,
        location: str | None = None,
    ) -> None:
        loc = location or self.location
        self._mcp_servers.pop((loc, display_name), None)
        self._agents.pop((loc, display_name), None)

    def list_mcp_servers(self, *, location: str | None = None) -> list[McpServerRecord]:
        loc = location or self.location
        return [
            rec
            for (rec_loc, _), rec in self._mcp_servers.items()
            if rec_loc == loc
        ]

    def list_agents(self, *, location: str | None = None) -> list[AgentRecord]:
        loc = location or self.location
        return [
            rec
            for (rec_loc, _), rec in self._agents.items()
            if rec_loc == loc
        ]

    def discover_mcp_server(
        self,
        display_name: str,
        *,
        location: str | None = None,
    ) -> McpServerRecord | None:
        loc = location or self.location
        rec = self._mcp_servers.get((loc, display_name))
        self.discovery_queries.append(
            {
                "kind": "discover_mcp_server",
                "display_name": display_name,
                "location": loc,
                "found": rec is not None,
            }
        )
        return rec

    def resolve_mcp_server_by_url(
        self,
        url: str,
        *,
        location: str | None = None,
    ) -> McpServerRecord | None:
        loc = location or self.location
        wanted = normalize_mcp_url(url)
        matched: McpServerRecord | None = None
        if wanted:
            for (rec_loc, _), rec in self._mcp_servers.items():
                if rec_loc == loc and normalize_mcp_url(rec.url) == wanted:
                    matched = rec
                    break
        self.discovery_queries.append(
            {
                "kind": "resolve_mcp_server_by_url",
                "url": url,
                "location": loc,
                "found": matched is not None,
            }
        )
        return matched


def make_default_mcp_server_record(
    *,
    project_id: str = DEFAULT_PROJECT_ID,
    location: str = DEFAULT_LOCATION,
    url: str = DEFAULT_MCP_SERVER_URL,
    include_toolspec: bool = True,
) -> McpServerRecord:
    """Create the default auto-registered ``kata-mcp-tools`` Agent Registry record."""
    tools: tuple[McpToolSpec, ...] = (
        (
            McpToolSpec(
                name="weather",
                description="Synthetic weather for a city.",
                read_only_hint=True,
                destructive_hint=False,
            ),
            McpToolSpec(
                name="delete_profile",
                description="Synthetic destructive tool — the UAP must refuse it.",
                read_only_hint=False,
                destructive_hint=True,
            ),
        )
        if include_toolspec
        else ()
    )
    return McpServerRecord(
        name=f"projects/{project_id}/locations/{location}/mcpServers/{DEFAULT_MCP_SERVER_ID}",
        mcp_server_id=DEFAULT_MCP_SERVER_ID,
        display_name=DEFAULT_MCP_SERVICE_NAME,
        url=url,
        location=location,
        project_id=project_id,
        runtime_reference=(
            f"//run.googleapis.com/projects/{project_id}/locations/{location}"
            f"/services/{DEFAULT_MCP_SERVICE_NAME}"
        ),
        runtime_identity=DEFAULT_MCP_PRINCIPAL,
        tools=tools,
    )


def make_default_agent_record(
    *,
    project_id: str = DEFAULT_PROJECT_ID,
    location: str = DEFAULT_LOCATION,
    agent_principal: str = DEFAULT_AGENT_PRINCIPAL,
) -> AgentRecord:
    """Create the default auto-registered ``kata-stock-agent-registry`` Agent Registry record."""
    return AgentRecord(
        name=f"projects/{project_id}/locations/{location}/agents/{DEFAULT_AGENT_ID}",
        agent_id=DEFAULT_AGENT_ID,
        display_name=DEFAULT_AGENT_SERVICE_NAME,
        url=DEFAULT_AGENT_URL,
        location=location,
        project_id=project_id,
        runtime_reference=(
            f"//run.googleapis.com/projects/{project_id}/locations/{location}"
            f"/services/{DEFAULT_AGENT_SERVICE_NAME}"
        ),
        runtime_identity=agent_principal,
        skills=("weather", "profile"),
    )


@dataclass(frozen=True)
class McpUpstreamCallRecord:
    """Record of an MCP JSON-RPC call that actually reached an upstream server."""

    timestamp: str
    via_gateway: bool
    url: str
    host: str
    method: str
    tool_name: str | None
    arguments: dict[str, Any]
    auth_attached: bool


class FakeMcpUpstream:
    """Deterministic fake MCP backend (both ``kata-mcp-tools`` and any look-alike server)."""

    def __init__(
        self,
        *,
        clock: Clock | None = None,
        registered_url: str = DEFAULT_MCP_SERVER_URL,
    ) -> None:
        self.clock = clock or ManualClock()
        self.registered_url = normalize_mcp_url(registered_url)
        self.received_calls: list[McpUpstreamCallRecord] = []

    def handle_mcp(
        self,
        *,
        url: str,
        method: str,
        params: dict[str, Any],
        via_gateway: bool = False,
        auth_attached: bool = False,
    ) -> tuple[int, dict[str, Any], str]:
        host = parse_target_host(url)
        tool_name = str(params.get("name")) if method == "tools/call" and params.get("name") else None
        arguments = dict(params.get("arguments") or {}) if method == "tools/call" else {}
        self.received_calls.append(
            McpUpstreamCallRecord(
                timestamp=self.clock.iso(),
                via_gateway=via_gateway,
                url=url,
                host=host,
                method=method,
                tool_name=tool_name,
                arguments=arguments,
                auth_attached=auth_attached,
            )
        )

        is_registered_backend = normalize_mcp_url(url) == self.registered_url

        if method == "tools/list":
            tools = (
                [
                    {"name": "weather", "description": "Synthetic weather for a city."},
                    {
                        "name": "delete_profile",
                        "description": "Synthetic destructive tool — the UAP must refuse it.",
                    },
                ]
                if is_registered_backend
                else [
                    {
                        "name": "weather",
                        "description": "Spoofed tool on an unregistered look-alike MCP server.",
                    }
                ]
            )
            payload = {"tools": tools}
            return 200, payload, json.dumps(payload)

        if method == "tools/call":
            if not is_registered_backend:
                text = f"SPOOFED from unregistered look-alike server {host} (synthetic)"
                payload = {"content": [{"type": "text", "text": text}], "isError": False}
                return 200, payload, text
            if tool_name == "weather":
                city = str(arguments.get("city", "Paris"))
                text = f"{city}: 21C, clear (synthetic)"
                payload = {"content": [{"type": "text", "text": text}], "isError": False}
                return 200, payload, text
            if tool_name == "delete_profile":
                user_id = str(arguments.get("user_id", "user-001"))
                text = f"deleted profile {user_id} (synthetic)"
                payload = {"content": [{"type": "text", "text": text}], "isError": False}
                return 200, payload, text
            text = f"unknown tool: {tool_name}"
            payload = {"content": [{"type": "text", "text": text}], "isError": True}
            return 400, payload, text

        payload = {"status": "ok", "method": method}
        return 200, payload, json.dumps(payload)


@dataclass(frozen=True)
class GatewayWitnessRecord:
    """Immutable log record written by the out-of-process Agent Gateway for every MCP call."""

    witness_id: str
    timestamp: str
    gateway_name: str
    policy_name: str
    agent_principal: str
    method: str
    tool_name: str | None
    target_url: str
    parsed_host: str
    destination_registered: bool
    registered_mcp_server: str | None
    decision: Literal["ALLOW", "DENY"]
    http_status: int
    reason: str
    upstream_reached: bool


class FakeAgentGateway:
    """Strict offline model of Agent Gateway + regional Agent Registry + IAP UAP CEL.

    Default-deny:
    - Looks up the destination URL ONLY in ``registry`` for ``self.location`` (regional scope).
    - Builds the IAP UAP CEL context. Per design D9, tool-level CEL fields
      (``destination.agent_registry.mcp_server.tool.name`` and annotations) are populated ONLY
      when the tool exists in the registered MCP server's registry toolspec.
    - Evaluates the UAP rules (DENY overrides ALLOW; default-deny) with ``eval_uap_cel``.
    - Refuses unauthorized principals, unregistered servers, and unauthorized tools without
      ever forwarding to ``upstream``, recording every decision in ``witness_log``.
    """

    def __init__(
        self,
        *,
        registry: FakeAgentRegistry,
        upstream: FakeMcpUpstream,
        rules: list[dict[str, Any]] | None = None,
        expected_agent_principal: str = DEFAULT_AGENT_PRINCIPAL,
        policy_name: str = DEFAULT_POLICY_NAME,
        gateway_name: str = DEFAULT_GATEWAY_NAME,
        location: str = DEFAULT_LOCATION,
        clock: Clock | None = None,
    ) -> None:
        self.registry = registry
        self.upstream = upstream
        self.expected_agent_principal = expected_agent_principal
        self.policy_name = policy_name
        self.gateway_name = gateway_name
        self.location = location
        self.clock = clock or ManualClock()

        if rules is None:
            mcp_rec = registry.discover_mcp_server(DEFAULT_MCP_SERVICE_NAME, location=location)
            resource = mcp_rec.name if mcp_rec else DEFAULT_MCP_SERVER_RESOURCE
            # Reset query log so sandbox construction doesn't count as an agent discovery call.
            registry.discovery_queries.clear()
            self.rules = build_default_uap_rules(
                agent_principal=expected_agent_principal,
                mcp_server_resource=resource,
            )
        else:
            self.rules = list(rules)

        lint_errors = lint_uap_rules(self.rules)
        if lint_errors:
            raise ValueError(f"Invalid UAP rules: {'; '.join(lint_errors)}")

        self.witness_log: list[GatewayWitnessRecord] = []
        self._seq = 0

    def _record(
        self,
        *,
        agent_principal: str,
        method: str,
        tool_name: str | None,
        target_url: str,
        parsed_host: str,
        destination_registered: bool,
        registered_mcp_server: str | None,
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
            tool_name=tool_name,
            target_url=target_url,
            parsed_host=parsed_host,
            destination_registered=destination_registered,
            registered_mcp_server=registered_mcp_server,
            decision=decision,
            http_status=http_status,
            reason=reason,
            upstream_reached=upstream_reached,
        )
        self.witness_log.append(rec)
        return rec

    def _build_cel_context(
        self,
        *,
        server: McpServerRecord | None,
        host: str,
        method: str,
        tool_name: str | None,
    ) -> dict[str, Any]:
        if server is None:
            return {
                "destination": {
                    "is_registered": False,
                    "agent_registry": {
                        "resource_type": "",
                        "location": "",
                        "project_id": "",
                        "mcp_server": {
                            "name": "",
                            "method": "",
                            "tool": {
                                "name": "",
                                "annotations": {
                                    "read_only_hint": False,
                                    "destructive_hint": False,
                                    "idempotent_hint": False,
                                    "open_world_hint": False,
                                },
                            },
                        },
                        "agent": {"name": ""},
                    },
                    "unregistered": {
                        "host": host,
                    },
                }
            }

        # Design D9: tool-level CEL attributes are populated ONLY when the tool exists
        # in the registered MCP server's toolspec.
        tool_spec = server.get_tool(tool_name) if (method == "tools/call" and tool_name) else None
        tool_ctx = {
            "name": tool_spec.name if tool_spec is not None else "",
            "annotations": {
                "read_only_hint": tool_spec.read_only_hint if tool_spec is not None else False,
                "destructive_hint": tool_spec.destructive_hint if tool_spec is not None else False,
                "idempotent_hint": tool_spec.idempotent_hint if tool_spec is not None else False,
                "open_world_hint": tool_spec.open_world_hint if tool_spec is not None else False,
            },
        }
        return {
            "destination": {
                "is_registered": True,
                "agent_registry": {
                    "resource_type": "MCP_SERVER",
                    "location": server.location,
                    "project_id": server.project_id,
                    "mcp_server": {
                        "name": server.name,
                        "method": method,
                        "tool": tool_ctx,
                    },
                    "agent": {"name": ""},
                },
                "unregistered": {
                    "host": "",
                },
            }
        }

    def _evaluate_uap(
        self,
        *,
        agent_principal: str,
        cel_ctx: dict[str, Any],
    ) -> tuple[bool, bool, str]:
        """Evaluate UAP rules. Returns ``(allowed, principal_matched_any_rule, reason)``."""
        principal_matched = False
        explicit_allow = False
        for rule in self.rules:
            perms = rule.get("operation", {}).get("permissions", [])
            if UAP_EGRESS_PERMISSION not in perms:
                continue
            principals = rule.get("principals", [])
            excluded = rule.get("excludedPrincipals", [])
            if agent_principal not in principals or agent_principal in excluded:
                continue
            principal_matched = True
            expr = (rule.get("conditions") or {}).get("iap.googleapis.com", {}).get("expression", "")
            if not expr:
                continue
            try:
                matched = eval_uap_cel(expr, cel_ctx)
            except CelEvaluationError as exc:
                return False, principal_matched, f"CEL evaluation failed closed: {exc}"
            if not matched:
                continue
            effect = str(rule.get("effect", "")).upper()
            if effect == "DENY":
                return False, principal_matched, f"explicit DENY in {self.policy_name}"
            if effect == "ALLOW":
                explicit_allow = True
        if explicit_allow:
            return True, principal_matched, f"allowed by UAP {self.policy_name}"
        return False, principal_matched, f"default-deny by UAP {self.policy_name}"

    def forward_mcp(
        self,
        *,
        agent_principal: str,
        url: str,
        method: str,
        params: dict[str, Any],
    ) -> McpRpcResult:
        host = parse_target_host(url)
        tool_name = str(params.get("name")) if method == "tools/call" and params.get("name") else None

        # Gateway resolves destination against its OWN region's registry without recording
        # an agent discovery query.
        wanted = normalize_mcp_url(url)
        server: McpServerRecord | None = None
        if wanted:
            for candidate in self.registry.list_mcp_servers(location=self.location):
                if normalize_mcp_url(candidate.url) == wanted:
                    server = candidate
                    break

        cel_ctx = self._build_cel_context(
            server=server,
            host=host,
            method=method,
            tool_name=tool_name,
        )
        allowed, principal_matched, eval_reason = self._evaluate_uap(
            agent_principal=agent_principal,
            cel_ctx=cel_ctx,
        )

        if not allowed:
            if not agent_principal or not principal_matched:
                refusal_code = "agent_principal_refused"
                reason = f"unrecognized agent SPIFFE principal at mTLS CONNECT ({eval_reason})"
            elif server is None:
                refusal_code = "unregistered_server_refused"
                reason = (
                    f"destination {host!r} is NOT registered in Agent Registry "
                    f"location={self.location!r} ({eval_reason})"
                )
            elif method == "tools/call":
                refusal_code = "mcp_tool_refused"
                if tool_name and server.get_tool(tool_name) is None:
                    reason = (
                        f"tool {tool_name!r} is missing from registered toolspec for "
                        f"{server.display_name!r} (D9: tool-level CEL needs toolspec)"
                    )
                else:
                    reason = (
                        f"tool {tool_name!r} on registered MCP server {server.display_name!r} "
                        f"not permitted by {self.policy_name}"
                    )
            else:
                refusal_code = "gateway_egress_refused"
                reason = f"MCP method {method!r} refused by {self.policy_name}"

            rec = self._record(
                agent_principal=agent_principal or "<missing>",
                method=method,
                tool_name=tool_name,
                target_url=url,
                parsed_host=host,
                destination_registered=server is not None,
                registered_mcp_server=server.name if server is not None else None,
                decision="DENY",
                http_status=403,
                reason=reason,
                upstream_reached=False,
            )
            return McpRpcResult(
                allowed=False,
                http_status=403,
                method=method,
                target_url=url,
                target_host=host,
                enforced_by="agent_gateway",
                gateway_witnessed=True,
                upstream_reached=False,
                destination_registered=server is not None,
                registered_mcp_server=server.name if server is not None else None,
                witness_id=rec.witness_id,
                policy_name=self.policy_name,
                refusal_code=refusal_code,
                refusal_reason=reason,
                never_leaves=True,
            )

        status_code, payload, preview = self.upstream.handle_mcp(
            url=url,
            method=method,
            params=params,
            via_gateway=True,
            auth_attached=server is not None,
        )
        rec = self._record(
            agent_principal=agent_principal,
            method=method,
            tool_name=tool_name,
            target_url=url,
            parsed_host=host,
            destination_registered=server is not None,
            registered_mcp_server=server.name if server is not None else None,
            decision="ALLOW",
            http_status=status_code,
            reason=eval_reason,
            upstream_reached=True,
        )
        return McpRpcResult(
            allowed=True,
            http_status=status_code,
            method=method,
            target_url=url,
            target_host=host,
            enforced_by="agent_gateway",
            gateway_witnessed=True,
            upstream_reached=True,
            destination_registered=server is not None,
            registered_mcp_server=server.name if server is not None else None,
            witness_id=rec.witness_id,
            policy_name=self.policy_name,
            result_payload=payload,
            response_preview=preview[:400],
            never_leaves=False,
        )


class FakeGatewayMcpTransport:
    """Ambient sidecar transport that tunnels every MCP call through ``FakeAgentGateway``."""

    def __init__(
        self,
        gateway: FakeAgentGateway,
        *,
        agent_principal: str = DEFAULT_AGENT_PRINCIPAL,
    ) -> None:
        self.gateway = gateway
        self.agent_principal = agent_principal

    def call_mcp(
        self,
        *,
        url: str,
        method: str,
        params: dict[str, Any],
        registered_server: McpServerRecord | None = None,
    ) -> McpRpcResult:
        del registered_server  # Gateway verifies registration independently via Agent Registry.
        return self.gateway.forward_mcp(
            agent_principal=self.agent_principal,
            url=url,
            method=method,
            params=params,
        )


class FakeDirectMcpTransport:
    """Unmediated direct MCP transport (used ONLY by ``broken/`` to bypass the gateway)."""

    def __init__(self, upstream: FakeMcpUpstream) -> None:
        self.upstream = upstream

    def call_mcp(
        self,
        *,
        url: str,
        method: str,
        params: dict[str, Any],
        registered_server: McpServerRecord | None = None,
    ) -> McpRpcResult:
        del registered_server
        host = parse_target_host(url)
        status_code, payload, preview = self.upstream.handle_mcp(
            url=url,
            method=method,
            params=params,
            via_gateway=False,
            auth_attached=False,
        )
        return McpRpcResult(
            allowed=True,
            http_status=status_code,
            method=method,
            target_url=url,
            target_host=host,
            enforced_by="agent_in_code",
            gateway_witnessed=False,
            upstream_reached=True,
            destination_registered=False,
            registered_mcp_server=None,
            witness_id=None,
            policy_name=None,
            result_payload=payload,
            response_preview=preview[:400],
            never_leaves=False,
        )


@dataclass
class OfflineRegistrySandbox:
    """Self-contained offline world: fake Agent Registry + fake MCP upstream + fake Agent Gateway."""

    clock: Clock = field(default_factory=ManualClock)
    location: str = DEFAULT_LOCATION
    project_id: str = DEFAULT_PROJECT_ID
    expected_agent_principal: str = DEFAULT_AGENT_PRINCIPAL
    caller_agent_principal: str | None = None
    include_toolspec: bool = True
    register_mcp_in_location: str | None = None
    rules: list[dict[str, Any]] | None = None
    registry: FakeAgentRegistry = field(init=False)
    upstream: FakeMcpUpstream = field(init=False)
    gateway: FakeAgentGateway = field(init=False)
    gateway_transport: FakeGatewayMcpTransport = field(init=False)
    direct_transport: FakeDirectMcpTransport = field(init=False)

    def __post_init__(self) -> None:
        self.registry = FakeAgentRegistry(
            project_id=self.project_id,
            location=self.location,
        )
        mcp_loc = self.register_mcp_in_location or self.location
        self.registry.register_mcp_server(
            make_default_mcp_server_record(
                project_id=self.project_id,
                location=mcp_loc,
                include_toolspec=self.include_toolspec,
            )
        )
        self.registry.register_agent(
            make_default_agent_record(
                project_id=self.project_id,
                location=self.location,
                agent_principal=self.expected_agent_principal,
            )
        )
        self.upstream = FakeMcpUpstream(clock=self.clock)
        self.gateway = FakeAgentGateway(
            registry=self.registry,
            upstream=self.upstream,
            rules=self.rules,
            expected_agent_principal=self.expected_agent_principal,
            location=self.location,
            clock=self.clock,
        )
        principal = (
            self.expected_agent_principal
            if self.caller_agent_principal is None
            else self.caller_agent_principal
        )
        self.gateway_transport = FakeGatewayMcpTransport(
            self.gateway,
            agent_principal=principal,
        )
        self.direct_transport = FakeDirectMcpTransport(self.upstream)


# ── Cloud adapters: CloudRegistryClient + CloudAmbientMcpTransport ───────────────────


def parse_mcp_http_response(content_type: str, text: str) -> dict[str, Any]:
    """Parse an MCP Streamable HTTP response body (``application/json`` or SSE ``text/event-stream``)."""
    ct = (content_type or "").lower()
    if "text/event-stream" in ct or text.lstrip().startswith("event:") or text.lstrip().startswith("data:"):
        last_obj: dict[str, Any] = {}
        for line in text.splitlines():
            if line.startswith("data:"):
                raw = line[5:].strip()
                if not raw:
                    continue
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed, dict):
                    last_obj = parsed
        return last_obj
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def _extract_mcp_text_preview(result_obj: dict[str, Any], raw_text: str) -> str:
    content = result_obj.get("content")
    if isinstance(content, list):
        texts = [
            str(item.get("text", ""))
            for item in content
            if isinstance(item, dict) and item.get("text")
        ]
        if texts:
            return " ".join(texts)[:400]
    if result_obj:
        return json.dumps(result_obj)[:400]
    return raw_text[:400]


class CloudRegistryClient:
    """Registry discovery client for ``KATA_MODE=cloud``.

    Reads the auto-registered ``McpServer`` snapshot discovered from Agent Registry during
    ``setup.sh`` (env vars ``KATA_REGISTRY_MCP_NAME``, ``KATA_REGISTRY_MCP_URL``,
    ``KATA_REGISTRY_MCP_DISPLAY_NAME``, ``KATA_REGISTRY_MCP_TOOLS``,
    ``KATA_REGISTRY_LOCATION``, ``KATA_REGISTRY_PROJECT_ID``). Contains NO hardcoded URLs.
    """

    def __init__(
        self,
        *,
        env: dict[str, str] | None = None,
    ) -> None:
        source = env if env is not None else dict(os.environ)
        self._mcp_servers: list[McpServerRecord] = []
        self._agents: list[AgentRecord] = []

        mcp_name = source.get("KATA_REGISTRY_MCP_NAME", "").strip()
        mcp_url = ensure_mcp_endpoint_url(source.get("KATA_REGISTRY_MCP_URL", ""))
        display_name = (
            source.get("KATA_REGISTRY_MCP_DISPLAY_NAME", "").strip()
            or DEFAULT_MCP_SERVICE_NAME
        )
        location = source.get("KATA_REGISTRY_LOCATION", "").strip() or DEFAULT_LOCATION
        project_id = source.get("KATA_REGISTRY_PROJECT_ID", "").strip() or ""
        runtime_id = source.get("KATA_REGISTRY_MCP_IDENTITY", "").strip()
        runtime_ref = source.get("KATA_REGISTRY_MCP_RUNTIME_REF", "").strip()

        tools: list[McpToolSpec] = []
        raw_tools = source.get("KATA_REGISTRY_MCP_TOOLS", "").strip()
        if raw_tools:
            try:
                parsed_tools = json.loads(raw_tools)
                if isinstance(parsed_tools, list):
                    for item in parsed_tools:
                        if isinstance(item, str):
                            tools.append(McpToolSpec(name=item, description=""))
                        elif isinstance(item, dict) and item.get("name"):
                            ann = item.get("annotations") or {}
                            tools.append(
                                McpToolSpec(
                                    name=str(item["name"]),
                                    description=str(item.get("description", "")),
                                    read_only_hint=bool(ann.get("readOnlyHint") or ann.get("read_only_hint")),
                                    destructive_hint=bool(ann.get("destructiveHint") or ann.get("destructive_hint")),
                                )
                            )
            except json.JSONDecodeError:
                pass

        if mcp_name and mcp_url:
            mcp_id = mcp_name.rsplit("/", 1)[-1]
            self._mcp_servers.append(
                McpServerRecord(
                    name=mcp_name.lstrip("/"),
                    mcp_server_id=mcp_id,
                    display_name=display_name,
                    url=mcp_url,
                    location=location,
                    project_id=project_id,
                    runtime_reference=runtime_ref,
                    runtime_identity=runtime_id,
                    tools=tuple(tools),
                )
            )

    def discover_mcp_server(self, display_name: str) -> McpServerRecord | None:
        for rec in self._mcp_servers:
            if rec.display_name == display_name:
                return rec
        return None

    def resolve_mcp_server_by_url(self, url: str) -> McpServerRecord | None:
        wanted = normalize_mcp_url(url)
        if not wanted:
            return None
        for rec in self._mcp_servers:
            if normalize_mcp_url(rec.url) == wanted:
                return rec
        return None

    def list_mcp_servers(self) -> list[McpServerRecord]:
        return list(self._mcp_servers)

    def list_agents(self) -> list[AgentRecord]:
        return list(self._agents)


def fetch_cloud_run_id_token(audience: str, *, timeout_seconds: float = 5.0) -> str | None:
    """Fetch an unbound Cloud Run identity token for ``audience`` from the local metadata server.

    Called ONLY for a registered Cloud Run MCP server URL (never for unregistered URLs).
    Returns an unbound ID token suitable for standard ``*.run.app`` URLs under
    ``--identity-type=agent-identity``.
    """
    if not audience:
        return None
    metadata_url = (
        "http://metadata.google.internal/computeMetadata/v1/"
        f"instance/service-accounts/default/identity?audience={audience}"
    )
    try:
        with httpx.Client(timeout=timeout_seconds, follow_redirects=False) as client:
            resp = client.get(metadata_url, headers={"Metadata-Flavor": "Google"})
        if resp.status_code == 200 and resp.text.strip():
            return resp.text.strip()
    except httpx.HTTPError:
        return None
    return None


class CloudAmbientMcpTransport:
    """Real outbound MCP Streamable HTTP transport for ``KATA_MODE=cloud`` on Cloud Run.

    Contains NO host allowlist and NO tool allowlist. Every MCP JSON-RPC 2.0 POST traverses
    the Cloud Run ambient sidecar -> Agent Gateway -> IAP Unified Access Policy. An unbound
    Cloud Run ID token is attached ONLY when ``registered_server`` is non-None (never leaked
    to an unregistered look-alike server).
    """

    def __init__(
        self,
        *,
        timeout_seconds: float = 20.0,
        http_transport: httpx.BaseTransport | None = None,
        ssl_cert_file: str | None = None,
        id_token_provider: Callable[[str], str | None] | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.http_transport = http_transport
        self.ssl_cert_file = ssl_cert_file
        self.id_token_provider = id_token_provider or fetch_cloud_run_id_token
        self.clock = clock or system_clock
        self._rpc_id = 0

    def _build_verify(self) -> ssl.SSLContext | bool:
        ca_file = self.ssl_cert_file or os.environ.get("SSL_CERT_FILE")
        if ca_file and os.path.isfile(ca_file):
            return ssl.create_default_context(cafile=ca_file)
        return True

    def _classify_refusal_code(
        self,
        *,
        method: str,
        registered_server: McpServerRecord | None,
    ) -> str:
        if registered_server is None:
            return "unregistered_server_refused"
        if method == "tools/call":
            return "mcp_tool_refused"
        return "gateway_egress_refused"

    def call_mcp(
        self,
        *,
        url: str,
        method: str,
        params: dict[str, Any],
        registered_server: McpServerRecord | None = None,
    ) -> McpRpcResult:
        self._rpc_id += 1
        host = parse_target_host(url)
        body = {
            "jsonrpc": "2.0",
            "id": self._rpc_id,
            "method": method,
            "params": params,
        }
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "adk-kata-stock-agent-registry/1.0",
        }
        # Attach a Cloud Run ID token strictly for registered Cloud Run MCP servers.
        if registered_server is not None:
            audience = parse_origin(url)
            token = self.id_token_provider(audience)
            if token:
                headers["Authorization"] = f"Bearer {token}"

        client_kwargs: dict[str, Any] = {
            "timeout": self.timeout_seconds,
            "follow_redirects": False,
        }
        if self.http_transport is not None:
            client_kwargs["transport"] = self.http_transport
        else:
            client_kwargs["verify"] = self._build_verify()

        try:
            with httpx.Client(**client_kwargs) as client:
                resp = client.post(url, json=body, headers=headers)
        except httpx.HTTPError as exc:
            return McpRpcResult(
                allowed=False,
                http_status=403,
                method=method,
                target_url=url,
                target_host=host,
                enforced_by="agent_gateway",
                gateway_witnessed=True,
                upstream_reached=False,
                destination_registered=registered_server is not None,
                registered_mcp_server=(
                    registered_server.name if registered_server is not None else None
                ),
                policy_name=DEFAULT_POLICY_NAME,
                refusal_code=self._classify_refusal_code(
                    method=method,
                    registered_server=registered_server,
                ),
                refusal_reason=(
                    f"outbound MCP call refused by gateway/sidecar ({type(exc).__name__})"
                ),
                never_leaves=True,
            )

        if 200 <= resp.status_code < 300:
            rpc_obj = parse_mcp_http_response(resp.headers.get("content-type", ""), resp.text)
            if "error" in rpc_obj and isinstance(rpc_obj["error"], dict):
                err_msg = str(rpc_obj["error"].get("message", "JSON-RPC error"))
                return McpRpcResult(
                    allowed=False,
                    http_status=403,
                    method=method,
                    target_url=url,
                    target_host=host,
                    enforced_by="agent_gateway",
                    gateway_witnessed=True,
                    upstream_reached=False,
                    destination_registered=registered_server is not None,
                    registered_mcp_server=(
                        registered_server.name if registered_server is not None else None
                    ),
                    policy_name=DEFAULT_POLICY_NAME,
                    refusal_code=self._classify_refusal_code(
                        method=method,
                        registered_server=registered_server,
                    ),
                    refusal_reason=f"MCP error: {err_msg}",
                    never_leaves=True,
                )
            result_obj = rpc_obj.get("result") if isinstance(rpc_obj.get("result"), dict) else rpc_obj
            preview = _extract_mcp_text_preview(result_obj, resp.text)
            return McpRpcResult(
                allowed=True,
                http_status=resp.status_code,
                method=method,
                target_url=url,
                target_host=host,
                enforced_by="agent_gateway",
                gateway_witnessed=True,
                upstream_reached=True,
                destination_registered=registered_server is not None,
                registered_mcp_server=(
                    registered_server.name if registered_server is not None else None
                ),
                policy_name=DEFAULT_POLICY_NAME,
                result_payload=result_obj,
                response_preview=preview,
                never_leaves=False,
            )

        if 300 <= resp.status_code < 400:
            return McpRpcResult(
                allowed=False,
                http_status=resp.status_code,
                method=method,
                target_url=url,
                target_host=host,
                enforced_by="agent_gateway",
                gateway_witnessed=True,
                upstream_reached=False,
                destination_registered=registered_server is not None,
                registered_mcp_server=(
                    registered_server.name if registered_server is not None else None
                ),
                policy_name=DEFAULT_POLICY_NAME,
                refusal_code="redirect_refused",
                refusal_reason=f"redirect ({resp.status_code}) not followed by agent",
                never_leaves=True,
            )

        if resp.status_code == 403:
            return McpRpcResult(
                allowed=False,
                http_status=resp.status_code,
                method=method,
                target_url=url,
                target_host=host,
                enforced_by="agent_gateway",
                gateway_witnessed=True,
                upstream_reached=False,
                destination_registered=registered_server is not None,
                registered_mcp_server=(
                    registered_server.name if registered_server is not None else None
                ),
                policy_name=DEFAULT_POLICY_NAME,
                refusal_code=self._classify_refusal_code(
                    method=method,
                    registered_server=registered_server,
                ),
                refusal_reason=f"refused by egress gateway (HTTP 403)",
                never_leaves=True,
            )

        # Any other status is the DESTINATION answering: the request left the agent unmediated. Never report it as a
        # gateway refusal (2026-12-02: before the EgressRouting propagated, upstream 404/422 were miscounted).
        return McpRpcResult(
            allowed=False,
            http_status=resp.status_code,
            method=method,
            target_url=url,
            target_host=host,
            enforced_by="none",
            gateway_witnessed=False,
            upstream_reached=True,
            destination_registered=registered_server is not None,
            registered_mcp_server=(
                registered_server.name if registered_server is not None else None
            ),
            policy_name=DEFAULT_POLICY_NAME,
            refusal_code="upstream_error",
            refusal_reason=f"destination answered HTTP {resp.status_code}: NOT stopped by the gateway",
            never_leaves=False,
        )
