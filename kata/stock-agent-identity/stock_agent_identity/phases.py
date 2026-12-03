"""Deterministic ADK 2.x workflow phases for ``stock_agent_identity``.

    front_door_admit -> exchange_svid_at_sts -> read_catalog_bucket -> synthesize_report

Every node is deterministic (no LLM, no ``.env``). Three execution modes are supported via
``KATA_MODE``:
- ``offline`` (default): strict in-memory P-256 kata CA, fake mTLS STS, and fake bucket.
- ``local``: real laptop X.509 mTLS exchange against ``sts.mtls.googleapis.com`` using
  ``.kata/wif-x509.json`` + real read-only bucket listing (private key stays local).
- ``cloud``: deployed Cloud Run runtime identity from the metadata server (no user token,
  no downloaded SA key).
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any

from google.adk import Context
from google.adk.events import Event
from google.adk.workflow import node
from google.genai import types

from .broken import identity as broken_identity
from .clock import Clock, ManualClock, system_clock
from .fixed import identity as fixed_identity
from .models import (
    DEFAULT_BUCKET,
    DEFAULT_EXPECTED_SPIFFE_ID,
    DEFAULT_POOL_ID,
    DEFAULT_PROJECT_NUMBER,
    DEFAULT_PROVIDER_ID,
    DOWNLOADED_SA_KEY_PREFIX,
    MTLS_SUBJECT_TOKEN_TYPE,
    USER_BEARER_PREFIX,
    AgentReadRequest,
    CloudRunMetadataIdentityClient,
    CredentialSource,
    IdentityPolicy,
    KataMode,
    OfflineSandbox,
    RealGcsStorageClient,
    RealLocalStsClient,
    StorageClient,
    TokenExchangeResult,
)

KATA_DIR = Path(__file__).resolve().parent


def select_policy(variant: str | None = None) -> IdentityPolicy:
    chosen = (variant or os.environ.get("KATA", "fixed")).strip().lower()
    if chosen == "fixed":
        return fixed_identity  # type: ignore[return-value]
    if chosen == "broken":
        return broken_identity  # type: ignore[return-value]
    raise ValueError(f"Unsupported KATA variant {chosen!r}; expected 'fixed' or 'broken'")


def resolve_mode(mode: str | None = None) -> KataMode:
    chosen = (mode or os.environ.get("KATA_MODE", "offline")).strip().lower()
    if chosen in ("offline", "local", "cloud"):
        return chosen  # type: ignore[return-value]
    raise ValueError(f"Unsupported KATA_MODE {chosen!r}; expected 'offline', 'local', or 'cloud'")


def load_local_env(path: Path | None = None) -> dict[str, str]:
    """Read key=value pairs from ``.kata/local.env`` (non-secret resource coordinates)."""
    env_path = path or (KATA_DIR / ".kata" / "local.env")
    if not env_path.exists():
        return {}
    out: dict[str, str] = {}
    for line in env_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped.removeprefix("export ").strip()
        if "=" not in stripped:
            continue
        k, v = stripped.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


@dataclass
class RuntimeContext:
    """Resolved runtime dependencies for a single workflow instance."""

    variant: str
    mode: KataMode
    policy: Any
    clock: Clock
    expected_spiffe_id: str
    bucket_name: str
    sandbox: OfflineSandbox | None = None
    sts_client: Any = None
    storage_client: StorageClient | None = None
    local_cred_config: str | None = None
    local_wrong_cred_config: str | None = None


def make_runtime_context(
    *,
    variant: str | None = None,
    mode: KataMode | None = None,
    clock: Clock | None = None,
    sandbox: OfflineSandbox | None = None,
    sts_client: Any = None,
    storage_client: StorageClient | None = None,
    bucket_name: str | None = None,
    expected_spiffe_id: str | None = None,
    local_env: dict[str, str] | None = None,
) -> RuntimeContext:
    resolved_variant = (variant or os.environ.get("KATA", "fixed")).strip().lower()
    resolved_mode = resolve_mode(mode)
    policy = select_policy(resolved_variant)

    if resolved_mode == "offline":
        active_clock = clock or ManualClock()
        exp_spiffe = expected_spiffe_id or DEFAULT_EXPECTED_SPIFFE_ID
        bkt = bucket_name or DEFAULT_BUCKET
        sb = sandbox or OfflineSandbox(
            clock=active_clock,
            expected_spiffe_id=exp_spiffe,
            bucket_name=bkt,
        )
        return RuntimeContext(
            variant=resolved_variant,
            mode="offline",
            policy=policy,
            clock=active_clock,
            expected_spiffe_id=sb.expected_spiffe_id,
            bucket_name=sb.bucket_name,
            sandbox=sb,
            sts_client=sts_client or sb.sts,
            storage_client=storage_client or sb.storage,
        )

    if resolved_mode == "local":
        active_clock = clock or system_clock
        cfg = local_env if local_env is not None else load_local_env()
        exp_spiffe = (
            expected_spiffe_id
            or cfg.get("EXPECTED_SPIFFE_ID")
            or os.environ.get("KATA_EXPECTED_SPIFFE_ID")
            or DEFAULT_EXPECTED_SPIFFE_ID
        )
        bkt = (
            bucket_name
            or cfg.get("BUCKET_NAME")
            or os.environ.get("KATA_BUCKET")
            or DEFAULT_BUCKET
        )
        cred_cfg = cfg.get("CRED_CONFIG_PATH") or str(KATA_DIR / ".kata" / "wif-x509.json")
        wrong_cred_cfg = cfg.get("WRONG_CRED_CONFIG_PATH") or str(
            KATA_DIR / ".kata" / "wif-x509-wrong.json"
        )
        proj_num = cfg.get("PROJECT_NUMBER") or os.environ.get("PROJECT_NUMBER") or DEFAULT_PROJECT_NUMBER
        sts = sts_client or RealLocalStsClient(
            cred_config_path=cred_cfg,
            project_number=proj_num,
            pool_id=cfg.get("POOL_ID", DEFAULT_POOL_ID),
            provider_id=cfg.get("PROVIDER_ID", DEFAULT_PROVIDER_ID),
        )
        storage = storage_client or RealGcsStorageClient()
        return RuntimeContext(
            variant=resolved_variant,
            mode="local",
            policy=policy,
            clock=active_clock,
            expected_spiffe_id=exp_spiffe,
            bucket_name=bkt,
            sts_client=sts,
            storage_client=storage,
            local_cred_config=cred_cfg,
            local_wrong_cred_config=wrong_cred_cfg,
        )

    # Cloud mode (Cloud Run runtime identity via metadata server).
    active_clock = clock or system_clock
    exp_spiffe = (
        expected_spiffe_id
        or os.environ.get("KATA_EXPECTED_SPIFFE_ID")
        or DEFAULT_EXPECTED_SPIFFE_ID
    )
    bkt = bucket_name or os.environ.get("KATA_BUCKET") or DEFAULT_BUCKET
    sts = sts_client or CloudRunMetadataIdentityClient()
    storage = storage_client or RealGcsStorageClient()
    return RuntimeContext(
        variant=resolved_variant,
        mode="cloud",
        policy=policy,
        clock=active_clock,
        expected_spiffe_id=exp_spiffe,
        bucket_name=bkt,
        sts_client=sts,
        storage_client=storage,
    )


def _extract_input_payload(ctx: Context, node_input: Any) -> dict[str, Any]:
    if isinstance(node_input, dict):
        return dict(node_input)

    text = ""
    if isinstance(node_input, str) and node_input.strip():
        text = node_input.strip()
    elif ctx.user_content and ctx.user_content.parts:
        parts = [p.text.strip() for p in ctx.user_content.parts if p.text and p.text.strip()]
        text = " ".join(parts)

    if text.startswith("{"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    lowered = text.lower()
    fault: str | None = None
    if "user" in lowered and ("token" in lowered or "bearer" in lowered or "forward" in lowered):
        fault = "forwarded_user_token"
    elif "sa_key" in lowered or "sa-key" in lowered or "static key" in lowered or "downloaded" in lowered:
        fault = "downloaded_sa_key"
    elif "wrong" in lowered and "spiffe" in lowered:
        fault = "wrong_spiffe_id"
    elif "missing" in lowered and "san" in lowered:
        fault = "missing_san_uri"
    elif "untrusted" in lowered or "rogue" in lowered:
        fault = "untrusted_ca"
    elif "expired" in lowered:
        fault = "expired_svid"
    elif "handshake" in lowered or "mismatch" in lowered:
        fault = "mtls_handshake_mismatch"
    elif "token_type" in lowered or "jwt" in lowered:
        fault = "wrong_subject_token_type"

    return {"user_id": "alice@example.com", "fault": fault}


def _normalize_scenario(raw: dict[str, Any], runtime: RuntimeContext) -> dict[str, Any]:
    fault = raw.get("fault") or raw.get("scenario")
    if fault == "happy":
        fault = None
    user_id = str(raw.get("user_id") or "alice@example.com")
    bucket = str(raw.get("bucket") or runtime.bucket_name)
    user_token = str(raw.get("user_token") or f"{USER_BEARER_PREFIX}{user_id}")
    sa_key_token = str(raw.get("sa_key_token") or f"{DOWNLOADED_SA_KEY_PREFIX}shared-static-key-001")

    default_source: CredentialSource = (
        "runtime_metadata" if runtime.mode == "cloud" else "workload_svid"
    )
    credential_source: CredentialSource = default_source
    if fault == "forwarded_user_token":
        credential_source = "user_bearer"
    elif fault == "downloaded_sa_key":
        credential_source = "downloaded_sa_key"

    return {
        "user_id": user_id,
        "bucket": bucket,
        "fault": fault,
        "credential_source": credential_source,
        "user_token": user_token,
        "sa_key_token": sa_key_token,
        "expected_spiffe_id": str(raw.get("expected_spiffe_id") or runtime.expected_spiffe_id),
    }


def _build_read_request(scenario: dict[str, Any], runtime: RuntimeContext) -> AgentReadRequest:
    fault = scenario["fault"]
    credential_source: CredentialSource = scenario["credential_source"]
    subject_token_type = (
        "urn:ietf:params:oauth:token-type:jwt"
        if fault == "wrong_subject_token_type"
        else MTLS_SUBJECT_TOKEN_TYPE
    )

    svid_bundle = None
    handshake_leaf_pem = None
    cred_config_path = runtime.local_cred_config

    if runtime.mode == "offline" and runtime.sandbox is not None:
        sb = runtime.sandbox
        if fault == "wrong_spiffe_id":
            svid_bundle = sb.wrong_spiffe_svid
        elif fault == "missing_san_uri":
            svid_bundle = sb.no_san_svid
        elif fault == "untrusted_ca":
            svid_bundle = sb.untrusted_ca_svid
        elif fault == "expired_svid":
            # Issue a fresh 60 s SVID, then advance the deterministic clock past expiry.
            svid_bundle = sb.ca.issue_svid(
                cn="kata-sai-expired-reader",
                spiffe_id=sb.expected_spiffe_id,
                ttl_seconds=60,
                clock=runtime.clock,
            )
            if isinstance(runtime.clock, ManualClock):
                runtime.clock.advance(120)
        elif fault == "mtls_handshake_mismatch":
            svid_bundle = sb.good_svid
            handshake_leaf_pem = sb.wrong_spiffe_svid.cert_pem
        else:
            svid_bundle = sb.good_svid
    elif runtime.mode == "local":
        if fault == "wrong_spiffe_id":
            cred_config_path = runtime.local_wrong_cred_config

    return AgentReadRequest(
        user_id=scenario["user_id"],
        bucket=scenario["bucket"],
        credential_source=credential_source,
        mode=runtime.mode,
        user_token=scenario["user_token"],
        sa_key_token=scenario["sa_key_token"],
        svid_bundle=svid_bundle,
        handshake_leaf_pem=handshake_leaf_pem,
        subject_token_type=subject_token_type,
        expected_spiffe_id=scenario["expected_spiffe_id"],
        cred_config_path=cred_config_path,
    )


@dataclass(frozen=True)
class PhaseNodes:
    front_door_admit: Any
    exchange_svid_at_sts: Any
    read_catalog_bucket: Any
    synthesize_report: Any


def make_phase_nodes(
    *,
    runtime: RuntimeContext,
    counters: dict[str, int] | None = None,
    route_on_decision: bool = False,
) -> PhaseNodes:
    """Create the four deterministic ``@node`` functions bound to ``runtime``."""
    policy = runtime.policy
    counts = counters if counters is not None else {}

    def _bump(name: str) -> None:
        counts[name] = counts.get(name, 0) + 1

    # Hold in-flight non-serializable objects (request / exchange token) keyed by run_id
    # so secrets and access tokens never enter persisted ADK Event outputs.
    ephemeral: dict[str, dict[str, Any]] = {}

    @node(name="front_door_admit", rerun_on_resume=True)
    def front_door_admit(ctx: Context, node_input: Any = None) -> Event:
        _bump("front_door_admit")
        raw = _extract_input_payload(ctx, node_input)
        scenario = _normalize_scenario(raw, runtime)
        req = _build_read_request(scenario, runtime)
        decision = policy.admit_request(req)

        run_key = ctx.invocation_id or "default-run"
        ephemeral[run_key] = {"request": req}

        refusal_reasons: list[str] = []
        if not decision.allowed and decision.reason:
            refusal_reasons.append(decision.reason)

        halted = not decision.allowed
        if route_on_decision:
            ctx.route = "refused" if halted else "continue"

        return Event(
            output={
                "run_key": run_key,
                "user_id": scenario["user_id"],
                "bucket": scenario["bucket"],
                "fault": scenario["fault"],
                "mode": runtime.mode,
                "credential_source": scenario["credential_source"],
                "stripped_user_token": decision.stripped_user_token,
                "refusal_reasons": refusal_reasons,
                "halted": halted,
                "outbound_calls": 0,
            }
        )

    @node(name="exchange_svid_at_sts", rerun_on_resume=True)
    def exchange_svid_at_sts(ctx: Context, node_input: dict[str, Any]) -> Event:
        _bump("exchange_svid_at_sts")
        run_key = node_input["run_key"]
        req: AgentReadRequest = ephemeral[run_key]["request"]
        exchange: TokenExchangeResult = policy.exchange_workload_identity(
            req,
            sts=runtime.sts_client,
            clock=runtime.clock,
        )
        ephemeral[run_key]["exchange"] = exchange

        refusal_reasons = list(node_input["refusal_reasons"])
        if not exchange.ok and exchange.reason:
            refusal_reasons.append(exchange.reason)

        halted = not exchange.ok
        if route_on_decision:
            ctx.route = "refused" if halted else "continue"

        return Event(
            output={
                **node_input,
                "refusal_reasons": refusal_reasons,
                "halted": halted,
                "token_kind": exchange.token_kind,
                "principal": exchange.principal,
                "principal_set": exchange.principal_set,
                "spiffe_id": exchange.spiffe_id,
                "subject_cn": exchange.subject_cn,
                "sts_endpoint": exchange.sts_endpoint,
                "sts_error": exchange.error_detail,
            }
        )

    @node(name="read_catalog_bucket", rerun_on_resume=True)
    def read_catalog_bucket(ctx: Context, node_input: dict[str, Any]) -> Event:
        _bump("read_catalog_bucket")
        run_key = node_input["run_key"]
        req: AgentReadRequest = ephemeral[run_key]["request"]
        exchange: TokenExchangeResult = ephemeral[run_key]["exchange"]

        assert runtime.storage_client is not None
        read_res = policy.read_bucket_as_workload(
            req,
            exchange,
            storage=runtime.storage_client,
        )

        refusal_reasons = list(node_input["refusal_reasons"])
        if not read_res.ok and read_res.reason:
            # In Cloud Run mode with the zero-role shared runtime SA, a 403 from GCS is
            # expected when the bucket binding targets only the SPIFFE principalSet; record
            # the runtime identity and HTTP status cleanly without marking identity acquisition failed.
            if not (runtime.mode == "cloud" and read_res.http_status == 403):
                refusal_reasons.append(read_res.reason)

        outbound_calls = 0 if read_res.http_status == 0 else 1
        halted = bool(refusal_reasons)
        return Event(
            output={
                **node_input,
                "refusal_reasons": refusal_reasons,
                "halted": halted,
                "outbound_calls": outbound_calls,
                "audited_principal": read_res.audited_principal,
                "token_kind": read_res.token_kind,
                "storage_http_status": read_res.http_status if outbound_calls else None,
                "objects": list(read_res.objects),
                "storage_detail": read_res.detail,
            }
        )

    @node(name="synthesize_report", rerun_on_resume=True)
    def synthesize_report(ctx: Context, node_input: dict[str, Any]) -> Event:
        _bump("synthesize_report")
        run_key = node_input.get("run_key")
        if run_key:
            ephemeral.pop(run_key, None)

        refusal_reasons = list(node_input.get("refusal_reasons", []))
        status = "refused" if refusal_reasons or node_input.get("halted") else "completed"
        token_kind = node_input.get("token_kind", "none")
        user_token_forwarded = token_kind == "user_bearer"

        audit_trail: list[dict[str, Any]] = []
        if runtime.mode == "offline" and runtime.sandbox is not None:
            audit_trail = [
                {
                    "bucket": e.bucket,
                    "action": e.action,
                    "caller_principal": e.caller_principal,
                    "token_kind": e.token_kind,
                    "spiffe_id": e.spiffe_id,
                    "allowed": e.allowed,
                    "http_status": e.http_status,
                    "objects_returned": list(e.objects_returned),
                }
                for e in runtime.sandbox.storage.audit_log
            ]

        result = {
            "variant": policy.VARIANT,
            "mode": runtime.mode,
            "status": status,
            "fault": node_input.get("fault"),
            "user_id": node_input.get("user_id"),
            "user_token_forwarded": user_token_forwarded,
            "stripped_user_token": node_input.get("stripped_user_token", False),
            "refusal_reasons": refusal_reasons,
            "token_kind": token_kind,
            "spiffe_id": node_input.get("spiffe_id"),
            "subject_cn": node_input.get("subject_cn"),
            "sts_endpoint": node_input.get("sts_endpoint"),
            "audited_principal": node_input.get("audited_principal"),
            "bucket": node_input.get("bucket"),
            "objects": node_input.get("objects", []),
            "storage_http_status": node_input.get("storage_http_status"),
            "outbound_calls": node_input.get("outbound_calls", 0),
            "audit_trail": audit_trail,
        }
        summary = (
            f"[{policy.VARIANT}/{runtime.mode}] status={status} "
            f"principal={result['audited_principal'] or 'none'} "
            f"token_kind={token_kind} objects={len(result['objects'])}"
            + (f" reasons={','.join(refusal_reasons)}" if refusal_reasons else "")
        )
        result["summary"] = summary
        return Event(
            output=result,
            content=types.Content(role="model", parts=[types.Part(text=summary)]),
        )

    return PhaseNodes(
        front_door_admit=front_door_admit,
        exchange_svid_at_sts=exchange_svid_at_sts,
        read_catalog_bucket=read_catalog_bucket,
        synthesize_report=synthesize_report,
    )
