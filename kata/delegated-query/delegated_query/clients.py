"""STS and BigQuery clients: strict offline fakes plus real cloud REST clients.

Modes (selected by ``KATA_MODE``):
    - ``offline`` (default): ``FakeSTSClient`` + ``FakeBigQueryClient`` — zero network,
      zero credentials, strict signature/audience/actor-condition/RLS enforcement.
    - ``local`` / ``cloud``: ``RealSTSClient`` (RFC 8693 to ``sts.googleapis.com``) +
      ``RealBigQueryClient`` (BigQuery REST ``jobs.query`` authenticated ONLY with the
      federated access token — never ADC and never a service account key).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import json
import re
import secrets
import time
from typing import Any, Protocol
import urllib.error
import urllib.parse
import urllib.request

from .clock import Clock, system_clock, to_epoch_seconds
from .idp import KataIdP, verify_es256_jwt
from .models import (
    BQ_READONLY_SCOPE,
    BROAD_AGENT_PRINCIPAL,
    DEFAULT_ORDERS,
    DEFAULT_RLS_USERS,
    GRANT_TYPE_TOKEN_EXCHANGE,
    STS_TOKEN_URL,
    TOKEN_TYPE_ACCESS,
    TOKEN_TYPE_JWT,
    DelegatedQueryConfig,
    ExchangeResult,
    OrderRow,
    QueryResult,
    RowAccessPolicy,
    token_fingerprint,
)

_WHERE_PARAM_RE = re.compile(r"\bWHERE\s+owner\s*=\s*@([A-Za-z_][A-Za-z0-9_]*)\b", re.IGNORECASE)
_WHERE_CLAUSE_RE = re.compile(r"\bWHERE\s+(.+?)(?:\s+ORDER\s+BY\b|\s*$)", re.IGNORECASE)
_OWNER_LITERAL_RE = re.compile(r"^owner\s*=\s*'([^']*)'$", re.IGNORECASE)
_SQL_TAUTOLOGY_RE = re.compile(r"\bOR\s+(?:'1'\s*=\s*'1'|1\s*=\s*1|true)\b", re.IGNORECASE)

HttpPostFn = Callable[[str, dict[str, Any], bool, dict[str, str] | None], tuple[int, dict[str, Any]]]


class STSClient(Protocol):
    """RFC 8693 token exchange surface."""

    def exchange(
        self,
        *,
        audience: str,
        subject_token: str,
        scope: str = BQ_READONLY_SCOPE,
    ) -> tuple[int, dict[str, Any]]: ...


class BigQueryClient(Protocol):
    """BigQuery ``jobs.query`` surface."""

    def query(
        self,
        *,
        project_id: str,
        access_token: str,
        sql: str,
        query_parameters: Mapping[str, str] | None = None,
    ) -> QueryResult: ...


class FakeSTSClient:
    """Strict offline fake of Google STS + WIF OIDC provider ``kata-dq-users``.

    Enforces:
      1. Exact RFC 8693 provider audience (``//iam.googleapis.com/projects/.../providers/...``).
      2. ES256 JWT signature verified against the provider's uploaded JWKS.
      3. Exact ``iss`` match and token lifetime (``iat`` / ``exp``) via the injectable clock.
      4. Provider ``--attribute-condition`` checking the actor claim (``azp`` / ``act.sub``).
    """

    def __init__(
        self,
        *,
        config: DelegatedQueryConfig,
        jwks: Mapping[str, Any],
        clock: Clock | None = None,
    ) -> None:
        self.config = config
        self._jwks = dict(jwks)
        self._clock: Clock = clock if clock is not None else system_clock
        self._issued_tokens: dict[str, tuple[str, int]] = {}
        self.exchange_calls: list[dict[str, Any]] = []

    def resolve_principal(self, access_token: str) -> str | None:
        """Resolve an opaque federated access token minted by this fake STS to its principal."""
        entry = self._issued_tokens.get(access_token)
        if entry is None:
            return None
        principal, expires_at = entry
        if to_epoch_seconds(self._clock()) >= expires_at:
            return None
        return principal

    def exchange(
        self,
        *,
        audience: str,
        subject_token: str,
        scope: str = BQ_READONLY_SCOPE,
    ) -> tuple[int, dict[str, Any]]:
        call_record: dict[str, Any] = {
            "grant_type": GRANT_TYPE_TOKEN_EXCHANGE,
            "audience": audience,
            "scope": scope,
            "subject_token_type": TOKEN_TYPE_JWT,
            "requested_token_type": TOKEN_TYPE_ACCESS,
            "subject_token_fingerprint": token_fingerprint(subject_token),
        }
        self.exchange_calls.append(call_record)

        if audience != self.config.audience:
            return 400, {
                "error": "invalid_target",
                "error_description": f"The target service indicated by the 'audience' parameter is invalid: {audience}",
            }

        try:
            _, claims = verify_es256_jwt(subject_token, self._jwks)
        except ValueError as exc:
            return 400, {
                "error": "invalid_grant",
                "error_description": f"Error verifying subject token signature: {exc}",
            }

        if claims.get("iss") != self.config.issuer:
            return 400, {
                "error": "invalid_grant",
                "error_description": f"Token issuer {claims.get('iss')!r} does not match provider issuer.",
            }

        token_aud = claims.get("aud")
        aud_matches = (token_aud == self.config.audience) or (
            isinstance(token_aud, list) and self.config.audience in token_aud
        )
        if not aud_matches:
            return 400, {
                "error": "invalid_grant",
                "error_description": "Token 'aud' claim does not match allowed_audiences.",
            }

        now = to_epoch_seconds(self._clock())
        iat = claims.get("iat")
        exp = claims.get("exp")
        if not isinstance(iat, (int, float)) or not isinstance(exp, (int, float)):
            return 400, {
                "error": "invalid_grant",
                "error_description": "Token is missing numeric 'iat' or 'exp' claims.",
            }
        if now >= int(exp):
            return 400, {
                "error": "invalid_grant",
                "error_description": "The provided subject token has expired.",
            }
        if int(iat) > now + 60:
            return 400, {
                "error": "invalid_grant",
                "error_description": "The provided subject token is not yet valid.",
            }

        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject.strip():
            return 400, {
                "error": "invalid_grant",
                "error_description": "Token is missing required 'sub' claim.",
            }

        # Provider --attribute-condition on the actor claim (azp / act.sub):
        actor_azp = claims.get("azp")
        act_claim = claims.get("act")
        if isinstance(act_claim, Mapping) and act_claim.get("sub") != actor_azp:
            return 400, {
                "error": "unauthorized_client",
                "error_description": "The given credential is rejected by the attribute condition (act/azp mismatch).",
            }
        if actor_azp != self.config.allowed_actor:
            return 400, {
                "error": "unauthorized_client",
                "error_description": (
                    "The given credential is rejected by the attribute condition "
                    f"(actor {actor_azp!r} is not permitted)."
                ),
            }

        principal = self.config.principal_for(subject)
        expires_in = 3600
        federated_token = f"ya29.kata-federated-{secrets.token_urlsafe(24)}"
        self._issued_tokens[federated_token] = (principal, now + expires_in)
        return 200, {
            "access_token": federated_token,
            "issued_token_type": TOKEN_TYPE_ACCESS,
            "token_type": "Bearer",
            "expires_in": expires_in,
        }


class FakeBigQueryClient:
    """Strict offline fake of BigQuery with ``SESSION_USER()`` row-level security."""

    def __init__(
        self,
        *,
        config: DelegatedQueryConfig,
        sts_client: FakeSTSClient,
        orders: tuple[OrderRow, ...] = DEFAULT_ORDERS,
        rls_users: tuple[str, ...] = DEFAULT_RLS_USERS,
    ) -> None:
        self.config = config
        self._sts_client = sts_client
        self._orders = orders
        self._policies: tuple[RowAccessPolicy, ...] = tuple(
            RowAccessPolicy(
                policy_name=f"kata_dq_rls_{user}",
                grantee_principal=config.principal_for(user),
            )
            for user in rls_users
        )
        self.broad_agent_token = "broad-sa-ambient-token-kata-demo"
        self.query_calls: list[dict[str, Any]] = []

    @property
    def policies(self) -> tuple[RowAccessPolicy, ...]:
        return self._policies

    def _resolve_session_user(self, access_token: str) -> str | None:
        if access_token == self.broad_agent_token:
            return BROAD_AGENT_PRINCIPAL
        return self._sts_client.resolve_principal(access_token)

    def query(
        self,
        *,
        project_id: str,
        access_token: str,
        sql: str,
        query_parameters: Mapping[str, str] | None = None,
    ) -> QueryResult:
        params = dict(query_parameters) if query_parameters else {}
        session_user = self._resolve_session_user(access_token)
        self.query_calls.append(
            {
                "project_id": project_id,
                "token_fingerprint": token_fingerprint(access_token),
                "session_user": session_user,
                "sql": sql,
                "query_parameters": dict(params),
            }
        )
        if session_user is None:
            return QueryResult(
                allowed=False,
                status_code=401,
                reason="invalid_bigquery_token",
                sql=sql,
                parameterized=bool(params),
                query_parameters=params,
                session_user=None,
                rows=(),
                rls_applied=False,
                error_message="Request had invalid authentication credentials.",
            )

        # Lock 2: BigQuery row-level security on `orders`.
        # The broken broad service account bypasses user RLS; federated principals are strictly
        # filtered by the granted `kata_dq_rls_<user>` policies (no matching policy -> 0 rows).
        if session_user == BROAD_AGENT_PRINCIPAL:
            visible: list[OrderRow] = list(self._orders)
            rls_applied = False
        else:
            rls_applied = True
            visible = [
                row
                for row in self._orders
                if any(policy.allows_row(session_user, row) for policy in self._policies)
            ]

        # Apply the SQL WHERE clause AFTER RLS (matching BigQuery's execution order).
        param_match = _WHERE_PARAM_RE.search(sql)
        if param_match:
            param_name = param_match.group(1)
            if param_name not in params:
                return QueryResult(
                    allowed=False,
                    status_code=400,
                    reason="missing_query_parameter",
                    sql=sql,
                    parameterized=True,
                    query_parameters=params,
                    session_user=session_user,
                    rows=(),
                    rls_applied=rls_applied,
                    error_message=f"Query parameter @{param_name} was not provided.",
                )
            bound_val = params[param_name]
            filtered = [row for row in visible if row.owner == bound_val]
            parameterized = True
        else:
            clause_match = _WHERE_CLAUSE_RE.search(sql)
            parameterized = False
            if clause_match:
                where_clause = clause_match.group(1).strip()
                if _SQL_TAUTOLOGY_RE.search(where_clause):
                    filtered = list(visible)
                else:
                    owner_match = _OWNER_LITERAL_RE.match(where_clause)
                    if owner_match:
                        filtered = [row for row in visible if row.owner == owner_match.group(1)]
                    else:
                        filtered = list(visible)
            else:
                filtered = list(visible)

        result_rows = tuple(
            {**row.to_dict(), "session_user": session_user}
            for row in sorted(filtered, key=lambda r: r.order_id)
        )
        return QueryResult(
            allowed=True,
            status_code=200,
            reason="ok",
            sql=sql,
            parameterized=parameterized,
            query_parameters=params,
            session_user=session_user,
            rows=result_rows,
            rls_applied=rls_applied,
        )


def _http_post(
    url: str,
    data: dict[str, Any],
    form: bool = False,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    body = urllib.parse.urlencode(data).encode("utf-8") if form else json.dumps(data).encode("utf-8")
    req_headers = {
        "Content-Type": "application/x-www-form-urlencoded" if form else "application/json",
        **(headers or {}),
    }
    req = urllib.request.Request(url, data=body, headers=req_headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read()
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except ValueError:
            parsed = {"raw_error": raw.decode("utf-8", errors="replace")}
        return err.code, parsed


class RealSTSClient:
    """Real RFC 8693 client calling ``https://sts.googleapis.com/v1/token``."""

    def __init__(
        self,
        *,
        retries: int = 4,
        retry_delay_seconds: float = 5.0,
        post_fn: HttpPostFn | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self._retries = retries
        self._retry_delay_seconds = retry_delay_seconds
        self._post: HttpPostFn = post_fn or _http_post
        self._sleep = sleep_fn or time.sleep

    def exchange(
        self,
        *,
        audience: str,
        subject_token: str,
        scope: str = BQ_READONLY_SCOPE,
    ) -> tuple[int, dict[str, Any]]:
        form = {
            "grant_type": GRANT_TYPE_TOKEN_EXCHANGE,
            "audience": audience,
            "scope": scope,
            "requested_token_type": TOKEN_TYPE_ACCESS,
            "subject_token": subject_token,
            "subject_token_type": TOKEN_TYPE_JWT,
        }
        status = 0
        body: dict[str, Any] = {}
        for attempt in range(self._retries):
            status, body = self._post(STS_TOKEN_URL, form, True, None)
            err_code = str(body.get("error", ""))
            err_desc = str(body.get("error_description", ""))
            # Immediately return success or deterministic policy/condition rejections.
            if status == 200 or err_code == "unauthorized_client" or "attribute condition" in err_desc.lower():
                break
            if attempt + 1 < self._retries:
                self._sleep(self._retry_delay_seconds)
        return status, body


class RealBigQueryClient:
    """Real BigQuery REST ``jobs.query`` client using ONLY the federated Bearer token.

    Never reads ADC, never reads a service account key, and never sends ``x-goog-user-project``
    (only ``roles/bigquery.jobUser`` + dataset ``roles/bigquery.dataViewer`` are granted).
    """

    def __init__(
        self,
        *,
        retries: int = 6,
        retry_delay_seconds: float = 5.0,
        post_fn: HttpPostFn | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self._retries = retries
        self._retry_delay_seconds = retry_delay_seconds
        self._post: HttpPostFn = post_fn or _http_post
        self._sleep = sleep_fn or time.sleep

    def _run_rest_query(
        self,
        *,
        project_id: str,
        access_token: str,
        sql: str,
        query_parameters: Mapping[str, str] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        url = f"https://bigquery.googleapis.com/bigquery/v2/projects/{project_id}/queries"
        payload: dict[str, Any] = {"query": sql, "useLegacySql": False}
        if query_parameters:
            payload["parameterMode"] = "NAMED"
            payload["queryParameters"] = [
                {
                    "name": name,
                    "parameterType": {"type": "STRING"},
                    "parameterValue": {"value": str(value)},
                }
                for name, value in query_parameters.items()
            ]
        headers = {"Authorization": f"Bearer {access_token}"}
        status = 0
        body: dict[str, Any] = {}
        for attempt in range(self._retries):
            status, body = self._post(url, payload, False, headers)
            if status == 200:
                return status, body
            # Retry only on 403 (fresh IAM propagation) or 5xx transient responses.
            if status not in (403, 500, 502, 503, 504):
                break
            if attempt + 1 < self._retries:
                self._sleep(self._retry_delay_seconds)
        return status, body

    @staticmethod
    def _parse_rows(body: Mapping[str, Any]) -> tuple[dict[str, Any], ...]:
        fields = [f["name"] for f in body.get("schema", {}).get("fields", [])]
        parsed: list[dict[str, Any]] = []
        for raw_row in body.get("rows", []):
            row_dict: dict[str, Any] = {}
            for name, cell in zip(fields, raw_row.get("f", [])):
                val = cell.get("v")
                if name == "amount_cents" and val is not None:
                    try:
                        val = int(val)
                    except (TypeError, ValueError):
                        pass
                row_dict[name] = val
            parsed.append(row_dict)
        return tuple(parsed)

    def query(
        self,
        *,
        project_id: str,
        access_token: str,
        sql: str,
        query_parameters: Mapping[str, str] | None = None,
    ) -> QueryResult:
        params = dict(query_parameters) if query_parameters else {}
        status, body = self._run_rest_query(
            project_id=project_id,
            access_token=access_token,
            sql=sql,
            query_parameters=params,
        )
        if status != 200:
            err_msg = body.get("error", {}).get("message") if isinstance(body.get("error"), dict) else str(body)
            return QueryResult(
                allowed=False,
                status_code=status,
                reason="bigquery_query_failed",
                sql=sql,
                parameterized=bool(params),
                query_parameters=params,
                session_user=None,
                rows=(),
                rls_applied=True,
                error_message=str(err_msg),
            )

        rows = self._parse_rows(body)
        session_user: str | None = rows[0].get("session_user") if rows else None
        if session_user is None:
            who_status, who_body = self._run_rest_query(
                project_id=project_id,
                access_token=access_token,
                sql="SELECT SESSION_USER() AS session_user",
            )
            if who_status == 200:
                who_rows = self._parse_rows(who_body)
                if who_rows:
                    session_user = str(who_rows[0].get("session_user") or "") or None

        return QueryResult(
            allowed=True,
            status_code=200,
            reason="ok",
            sql=sql,
            parameterized=bool(params),
            query_parameters=params,
            session_user=session_user,
            rows=rows,
            rls_applied=True,
        )


@dataclass
class DelegatedRuntime:
    """Bundled runtime dependencies (offline fakes OR real local/cloud clients)."""

    config: DelegatedQueryConfig
    sts: STSClient
    bigquery: BigQueryClient
    idp: KataIdP | None = None
    clock: Clock = system_clock
    broad_agent_token: str | None = None


def build_offline_runtime(
    *,
    config: DelegatedQueryConfig | None = None,
    clock: Clock | None = None,
    orders: tuple[OrderRow, ...] = DEFAULT_ORDERS,
    rls_users: tuple[str, ...] = DEFAULT_RLS_USERS,
) -> DelegatedRuntime:
    """Build a fully offline runtime with an ephemeral ES256 IdP and strict STS + BigQuery fakes."""
    clk = clock if clock is not None else system_clock
    cfg = config or DelegatedQueryConfig(mode="offline")
    idp = KataIdP.generate(issuer=cfg.issuer, kid=cfg.kid, clock=clk)
    fake_sts = FakeSTSClient(config=cfg, jwks=idp.jwks(), clock=clk)
    fake_bq = FakeBigQueryClient(
        config=cfg,
        sts_client=fake_sts,
        orders=orders,
        rls_users=rls_users,
    )
    return DelegatedRuntime(
        config=cfg,
        sts=fake_sts,
        bigquery=fake_bq,
        idp=idp,
        clock=clk,
        broad_agent_token=fake_bq.broad_agent_token,
    )


def build_real_runtime(
    *,
    config: DelegatedQueryConfig,
    idp: KataIdP | None = None,
    clock: Clock | None = None,
) -> DelegatedRuntime:
    """Build a real STS + BigQuery runtime for ``local`` (with ``.kata/`` IdP) or ``cloud`` (no private key)."""
    clk = clock if clock is not None else system_clock
    return DelegatedRuntime(
        config=config,
        sts=RealSTSClient(),
        bigquery=RealBigQueryClient(),
        idp=idp,
        clock=clk,
        broad_agent_token=None,
    )
