# `delegated-query`

**Two-lock authorized data query ("read as you")**

**Lesson (one line):** *Never let an agent query a shared warehouse under its own broad service account with a string-filtered `user_id`; exchange a signed user OIDC JWT at STS (gated by the provider's actor attribute condition) for a short-lived federated user token, bind the asker as a query parameter, and let BigQuery row-level security on `SESSION_USER()` enforce isolation even if the SQL filter is omitted.*

```
user request (alice / bob / carol / unlisted actor / dropped WHERE)
  │
  ▼
read_request ──▶ exchange_token (Lock 1: ES256 user OIDC JWT → RFC 8693 STS exchange)
                    │
                    ├─ verifies ES256 signature against uploaded provider JWKS
                    ├─ verifies aud == //iam.googleapis.com/.../providers/kata-dq-users
                    ├─ enforces provider --attribute-condition on actor claim (azp / act)
                    │     └─ unlisted actor ──▶ 400 unauthorized_client (0 BigQuery calls)
                    └─ returns short-lived federated token for:
                         principal://iam.googleapis.com/projects/<NUM>/locations/global/workloadIdentityPools/kata-dq/subject/<sub>
                    │
                    ▼
                 run_query (Lock 2: parameterized @asker + BigQuery RLS on SESSION_USER())
                    │
                    ├─ authenticates to BigQuery ONLY with the federated Bearer token
                    ├─ evaluates kata_dq_rls_<user>:
                    │    owner = REPLACE(REPLACE(REPLACE(REGEXP_EXTRACT(SESSION_USER(), r'/subject/(.+)$'), '.', '_'), ':', '-'), '/', '_')
                    ├─ alice ──▶ only Alice's rows (even when WHERE is dropped)
                    ├─ bob   ──▶ only Bob's rows
                    └─ carol ──▶ 0 rows (no row access policy grant)
                    │
                    ▼
                 compose_result (clean answer + token-free event metadata)
```

This is a **platform kata** with three modes selected by `KATA_MODE`:

- **`offline` (default, what `pytest` runs):** strict fakes of Google STS (verifying ES256 signatures against the kata JWKS, `aud`, expiry, and the actor attribute condition) and BigQuery (evaluating `SESSION_USER()` row-access policies) — no LLM, no network, no credentials.
- **`local`:** the agent runs on your laptop and calls **real Google STS + real BigQuery** using only the federated access token minted from `.kata/` (no service account key, no ADC for the query itself).
- **`cloud`:** deploys the `fixed` app to Cloud Run (`kata-delegated-query`) with zero secrets in the container and zero IAM roles on the runtime service account; `smoke.sh` proves the same isolation and refusal assertions over the ADK REST API.

## The problem

Suppose Alice asks a support agent to list her orders from a shared warehouse table. In `delegated_query/broken/delegation.py`, the agent skips token exchange, queries under its own broad service account, and pastes the requested username straight into SQL. A dropped filter, a spoofed username, or a SQL injection string returns Bob's and Carol's orders, and even an unlisted rogue agent can run queries unchecked.

## How this kata solves it

- **Exchange a signed user JWT per turn.** `obtain_query_credential` swaps the user's ES256 token at STS for a short-lived federated credential naming that user.
- **Block unlisted actors at token exchange.** The WIF provider rejects unlisted actors, forged signatures, wrong audiences, and expired tokens before any warehouse call.
- **Bind filters as query parameters.** `build_orders_query` passes the asker as a named parameter instead of interpolating strings into SQL.
- **Enforce row-level security in BigQuery.** Row policies match `SESSION_USER()` to each owner, isolating users even when a filter is dropped.

## Solution architecture

What runs where in the cloud tier. Boxes marked *this kata* are created and removed by `setup.sh` / `teardown.sh`; the zero-role Cloud Run service account is *shared*.

```mermaid
flowchart TB
    idp["Local ES256 IdP · this kata<br/>delegated_query/idp.py"]
    caller(["You: ADK REST client<br/>smoke.sh"])
    idp -.->|"mints user JWT"| caller

    subgraph project["Your Google Cloud project"]
        agent["Cloud Run agent · shared SA<br/>delegated_query/fixed/delegation.py"]

        subgraph lock1["Lock 1 · WIF + Google STS (this kata)"]
            sts["Google STS exchange<br/>RealSTSClient"]
            wif{{"OIDC provider · kata-dq-users<br/>JWKS + actor condition"}}
        end

        stsrefused["400 refused, 0 BQ calls:<br/>unlisted actor · bad JWT"]

        subgraph lock2["Lock 2 · BigQuery RLS (this kata)"]
            bq[("BigQuery orders table<br/>RealBigQueryClient")]
            rls{{"Row access policies<br/>match SESSION_USER"}}
        end

        zerorows["0 rows returned:<br/>Carol has no RLS grant"]
    end

    caller -->|"1 · query + user JWT"| agent
    agent -->|"2 · exchange user JWT"| sts
    sts -->|"3 · verify JWKS & actor"| wif
    sts -->|"4 · refused"| stsrefused
    sts -->|"4 · federated token"| agent
    agent -->|"5 · parameterized query"| bq
    bq -->|"6 · apply RLS"| rls
    rls -->|"6 · no grant"| zerorows
```

1. You send a query request carrying a signed ES256 user OIDC JWT minted by the local test IdP.
2. The agent submits that user JWT to Google STS over RFC 8693 without persisting tokens in events or session state.
3. STS validates the signature against the uploaded JWKS, audience, expiry, and the provider's actor attribute condition.
4. Unlisted actors or invalid JWTs fail closed with 400 and zero BigQuery calls; valid turns return a short-lived federated user token.
5. The agent runs a parameterized query against BigQuery authenticating strictly with that federated user token.
6. BigQuery evaluates row access policies against `SESSION_USER()`, isolating Alice and Bob even without a filter and returning zero rows for Carol.

## The guarantee

- **Invariant:** For every query turn handled by `delegated_query/fixed/delegation.py`, `obtain_query_credential` exchanges a signed user OIDC JWT at STS and fails closed with zero BigQuery calls on any signature, audience, expiry, or actor-condition rejection; `build_orders_query` binds any user filter as a named `@asker` parameter rather than string interpolation; and BigQuery executes solely under the short-lived federated user principal so row-level security on `SESSION_USER()` never returns another user's rows even when `WHERE` is dropped or `filter_user` is spoofed.
- **Assumes:** The upstream IdP accurately authenticates the end user and protects its ES256 signing key; the WIF provider holds the authentic JWKS and enforces the actor attribute condition; the BigQuery table has active row access policies matching normalized `SESSION_USER()` subjects; the agent's own runtime service account holds zero BigQuery data roles; and the clock checking JWT expiry is monotonic.
- **Does not cover:** The token exchange itself does not authenticate the calling agent (no RFC 8693 `actor_token` or client authentication); the allowlist binds the token's `azp`, and the cloud setup's pool condition checks `azp` only, while the offline fake also checks `act.sub`. Also not covered: revoking an already-minted federated STS access token before its expiry (`expires_in`), preventing a compromised allowlisted actor from exfiltrating rows belonging to a user whose valid JWT it holds, column-level masking/aggregation inference across authorized rows, or multi-hop delegation beyond a single actor claim (`azp`/`act`).
- **Checked by:** `test_1_user_a_sees_only_user_a_rows_via_federated_principal`, `test_2_user_b_sees_only_user_b_rows_no_cross_tenant_leak`, `test_3_dropped_filter_and_client_spoof_still_isolated_by_rls`, `test_4_unlisted_actor_refused_at_sts_exchange`, `test_5_forged_signature_wrong_audience_and_expired_jwt_refused`, `test_6_user_without_rls_policy_grant_gets_zero_rows`, `test_8_es256_jwt_jwks_and_rls_subject_normalization`, `test_10_adk_rest_api_smoke_contract`.

## Design notes and standards

- **Two locks (STS user federation + BigQuery RLS) over agent-SA `WHERE` filters.** Querying under a privileged SA — leaks all tenants if `WHERE` is dropped or injected; binding `SESSION_USER()` to the federated user enforces warehouse isolation.
- **Provider `--attribute-condition` on `azp`/`act` over accepting any valid user JWT.** Exchanging any signed user token regardless of caller — lets an unlisted agent reuse a user's JWT; gating the actor claim at STS refuses unauthorized agents before any warehouse call.
- **Ephemeral in-memory token slots over persisting tokens in ADK session state.** Storing OIDC JWTs or federated access tokens in `session.state` or events — exposes bearer credentials in transcripts and replay logs; single-use memory slots keep event streams token-free.
- **Builds on:** OAuth 2.0 Token Exchange (RFC 8693), JSON Web Signature / JWT ES256 (RFC 7515 / RFC 7519), JSON Web Key Sets (RFC 7517), OpenID Connect ID-token claims (`sub`, `aud`, `azp`; OIDC Core 1.0 §2) and the OAuth 2.0 Token Exchange actor claim (`act`, RFC 8693 §4.1), Google Cloud Workload Identity Federation / STS, BigQuery parameterized queries (`@asker`) and Row-Level Security (`SESSION_USER()`), and ADK `Workflow` / `@node` events.
- **Related work:** OAuth Identity and Authorization Chaining Across Domains (IETF draft `draft-ietf-oauth-identity-chaining`) profiles RFC 8693 for cross-domain delegation (differs: this kata runs a single STS exchange gated by a provider attribute condition on `azp`/`act` without a separate `actor_token`); Transaction Tokens (IETF draft `draft-ietf-oauth-transaction-tokens`) uses RFC 8693 for short-lived internal call-graph tokens; RFC 8705 (OAuth 2.0 Mutual-TLS Client Authentication and Certificate-Bound Access Tokens) authenticates the exchanging client and binds issued tokens to a certificate (not used here; see *Does not cover*).
- **Where the standard is silent:** RFC 8693, OIDC Core 1.0, and the OAuth Identity Chaining draft standardize token exchange and cross-domain chaining on the wire, but leave the STS actor-allowlist policy, mapping the federated principal into warehouse-enforced `SESSION_USER()` row-level security, and keeping raw tokens out of agent session state and event streams to the deployment architecture.

## Files

| File | Purpose |
|---|---|
| [`models.py`](delegated_query/models.py) | Typed models (`DelegatedQueryConfig`, `QueryTurnRequest`, `ExchangeResult`, `QueryResult`, `OrderRow`, `RowAccessPolicy`) and `SESSION_USER()` subject normalization helpers |
| [`clock.py`](delegated_query/clock.py) | Injectable UTC clock (`system_clock`, `ManualClock`) for deterministic JWT expiry tests |
| [`idp.py`](delegated_query/idp.py) | Pure-`cryptography` RFC 7515 ES256 JWT signer/verifier and RFC 7517 JWKS exporter (`KataIdP`), plus CLI (`init` / `mint`) for `.kata/` keys |
| [`clients.py`](delegated_query/clients.py) | Strict offline fakes (`FakeSTSClient`, `FakeBigQueryClient`) and real REST clients (`RealSTSClient`, `RealBigQueryClient`) |
| [`broken/delegation.py`](delegated_query/broken/delegation.py) | Broken variant: skips STS, queries under a broad agent identity, and interpolates client-supplied `user_id` into SQL (or omits `WHERE`) |
| [`fixed/delegation.py`](delegated_query/fixed/delegation.py) | Fixed variant: exchanges a user OIDC JWT at STS for a per-invocation federated token, binds `@asker` as a named query parameter, and relies on BigQuery RLS |
| [`phases.py`](delegated_query/phases.py) | Deterministic `@node` phases (`read_request` → `exchange_token` → `run_query` → `compose_result`) keeping raw tokens out of ADK events |
| [`flows.py`](delegated_query/flows.py) | Both ADK 2.x expressions (`dynamic_app` and `graph_app`) |
| [`agent.py`](delegated_query/agent.py) | Top-level ADK app entry (`delegated_query`) |
| [`apps/dynamic/agent.py`](delegated_query/apps/dynamic/agent.py) | `adk web` / `adk api_server` entry for the dynamic expression |
| [`apps/graph/agent.py`](delegated_query/apps/graph/agent.py) | `adk web` / `adk api_server` entry for the graph expression |
| [`run_local.py`](delegated_query/run_local.py) · [`run_local.sh`](delegated_query/run_local.sh) | Laptop runner exercising all five assertions in `KATA_MODE=local` against real STS + BigQuery |
| [`conftest.py`](conftest.py) | `KATA=fixed\|broken` variant selector (defaults `KATA_MODE=offline` for pytest) |
| [`tests/test_delegated_query.py`](delegated_query/tests/test_delegated_query.py) | Offline `InMemoryRunner` tests (both expressions, broken self-check, RFC 7515 ES256 conformance, `AgentLoader`, and REST smoke contract) |
| [`Dockerfile`](delegated_query/Dockerfile) | Container image running the fixed ADK API server (`KATA_MODE=cloud`, `memory://` storage, zero private keys) |
| [`setup.sh`](setup.sh) · [`smoke.sh`](smoke.sh) · [`teardown.sh`](teardown.sh) | Provision WIF pool/provider, BigQuery dataset/table/RLS, approved IAM bindings, and Cloud Run service; verify over REST; tear everything down cleanly |

## Run it

From this kata folder (after installing dependencies once with `uv venv && uv pip install -e .`):

```bash
# 1. Offline acceptance tests against the fixed variant (default)
uv run pytest -q

# Start the exercise from the broken variant (12 core tests fail for the right reasons)
KATA=broken uv run pytest -q

# Interactive ADK Web UI (shows dynamic and graph in the dropdown)
uv run adk web delegated_query/apps --port 8766

# 2. Local mode (laptop -> real Google STS + real BigQuery, after setup.sh)
./setup.sh
KATA_MODE=local uv run python -m delegated_query.run_local
# or: ./delegated_query/run_local.sh

# 3. Cloud mode (Cloud Run service -> real Google STS + real BigQuery) + full teardown
./smoke.sh; rc=$?
./teardown.sh; td=$?
echo "smoke=$rc teardown=$td"
```

Sample inputs to try in the UI (offline mode):
- Alice's orders via federated principal: `{"user": "alice"}`
- Alice with dropped SQL filter (RLS still isolates): `{"user": "alice", "drop_filter": true}`
- Bob's orders via Bob's federated principal: `{"user": "bob"}`
- Unlisted actor refused at STS exchange: `{"user": "alice", "actor": "rogue-unlisted-agent"}`
- User with no RLS policy grant (0 rows): `{"user": "carol", "drop_filter": true}`

## Platform resources (`setup.sh` / `teardown.sh`)

| Resource | Name | Label / Cleanup |
|---|---|---|
| Workload Identity Pool | `kata-dq` | Deleted by name in `teardown.sh` (verified not `ACTIVE`) |
| OIDC Provider (`https://kata.invalid/dq`, uploaded JWKS, actor condition) | `kata-dq-users` | Deleted by name in `teardown.sh` (verified not `ACTIVE`) |
| BigQuery dataset + `orders` table (3 users' synthetic rows) | `kata_delegated_query` | Labelled `adk-kata=delegated-query`; dropped in `teardown.sh` |
| Row access policies on `orders` (`alice`, `bob`) | `kata_dq_rls_<user>` | Dropped with table/dataset in `teardown.sh` |
| IAM grants for `principalSet://…/workloadIdentityPools/kata-dq/*` | dataset `roles/bigquery.dataViewer` + project `roles/bigquery.jobUser` | Removed by pool member match in `teardown.sh` |
| Cloud Run service + container image | `kata-delegated-query` | Labelled `adk-kata=delegated-query`; deleted and verified empty |
| Local ES256 test IdP keypair + JWKS | `.kata/` (gitignored) | Removed in `teardown.sh` |

## What ADK gives you vs what you add

| Capability | ADK 2.x gives you | You add in `delegated_query` |
|---|---|---|
| Deterministic multi-step orchestration | `Workflow` + `@node` functions in both `dynamic` (`ctx.run_node`) and `graph` (explicit edges) expressions | Four deterministic phase nodes separating request parsing, STS token exchange, parameterized BigQuery execution, and result composition |
| Uniform local & HTTP execution | `InMemoryRunner`, `AgentLoader`, `adk web`, and `adk api_server` (`/list-apps`, `/apps/.../sessions`, `/run`) | Single-use ephemeral in-memory token slots so raw OIDC JWTs and federated access tokens never enter ADK event streams or session state |
| Per-invocation user federation (Lock 1) | — | RFC 7515 ES256 user OIDC JWT + RFC 8693 STS exchange gated by the WIF provider's `--attribute-condition` on the actor claim (`azp` / `act`) |
| Parameterized SQL + warehouse RLS (Lock 2) | — | Named `@asker` BigQuery query parameters paired with `SESSION_USER()` row access policies (`kata_dq_rls_<user>`) enforced by BigQuery even when `WHERE` is dropped |
| Offline-to-cloud parity | — | `KATA_MODE=offline\|local\|cloud` switching seamlessly between strict local fakes and real STS + BigQuery REST endpoints |

## Where you saw this

When an agent queries a shared warehouse on a signed-in person's behalf, running under a broad service account and trusting a SQL `WHERE` filter risks cross-user data leaks. This kata locks data access twice: first by exchanging the user's identity at a Security Token Service (STS) for a short-lived federated credential naming that user while rejecting unlisted agent actors, and second by enforcing BigQuery row-level security on `SESSION_USER()`. The warehouse isolates each user's rows even if a query omits its filter.

## Which question it answers

Of the four platform questions (in claim order — *What may it do, and spend, right now?* · *Whose agent is it?* · *Can you prove it?* · *Can it be taken back?*):

1. **What may it do, and spend, right now? (Scrutinise)** — *Paired.* The WIF provider's attribute condition refuses unlisted actors at token exchange, and warehouse row-level security denies rows to any principal without an explicit policy grant.
2. **Whose agent is it? (Tell apart)** — *Primary.* Every warehouse query executes under a short-lived federated credential naming the signed-in user (`SESSION_USER()` = `principal://.../subject/<sub>`), never under the agent's own broad identity.
3. **Can you prove it? (Witness)** — *Not covered by this kata.* Independent attestation of delegated warehouse queries would be covered by BigQuery audit logs or an external witness.
4. **Can it be taken back? (Recall)** — *Not covered by this kata.* Removing a row access policy or WIF provider stops future queries once short-lived federated tokens expire.

**The claim behind it:** *The agent acts under authority, not as authority.*
