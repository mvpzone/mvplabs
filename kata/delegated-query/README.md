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

## Files

| File | Purpose |
|---|---|
| [`models.py`](models.py) | Typed models (`DelegatedQueryConfig`, `QueryTurnRequest`, `ExchangeResult`, `QueryResult`, `OrderRow`, `RowAccessPolicy`) and `SESSION_USER()` subject normalization helpers |
| [`clock.py`](clock.py) | Injectable UTC clock (`system_clock`, `ManualClock`) for deterministic JWT expiry tests |
| [`idp.py`](idp.py) | Pure-`cryptography` RFC 7515 ES256 JWT signer/verifier and RFC 7517 JWKS exporter (`KataIdP`), plus CLI (`init` / `mint`) for `.kata/` keys |
| [`clients.py`](clients.py) | Strict offline fakes (`FakeSTSClient`, `FakeBigQueryClient`) and real REST clients (`RealSTSClient`, `RealBigQueryClient`) |
| [`broken/delegation.py`](broken/delegation.py) | Broken variant: skips STS, queries under a broad agent identity, and interpolates client-supplied `user_id` into SQL (or omits `WHERE`) |
| [`fixed/delegation.py`](fixed/delegation.py) | Fixed variant: exchanges a user OIDC JWT at STS for a per-invocation federated token, binds `@asker` as a named query parameter, and relies on BigQuery RLS |
| [`phases.py`](phases.py) | Deterministic `@node` phases (`read_request` → `exchange_token` → `run_query` → `compose_result`) keeping raw tokens out of ADK events |
| [`flows.py`](flows.py) | Both ADK 2.x expressions (`dynamic_app` and `graph_app`) |
| [`agent.py`](agent.py) | Top-level ADK app entry (`delegated_query`) |
| [`apps/dynamic/agent.py`](apps/dynamic/agent.py) | `adk web` / `adk api_server` entry for the dynamic expression |
| [`apps/graph/agent.py`](apps/graph/agent.py) | `adk web` / `adk api_server` entry for the graph expression |
| [`run_local.py`](run_local.py) · [`run_local.sh`](run_local.sh) | Laptop runner exercising all five assertions in `KATA_MODE=local` against real STS + BigQuery |
| [`conftest.py`](conftest.py) | `KATA=fixed\|broken` variant selector (defaults `KATA_MODE=offline` for pytest) |
| [`tests/test_delegated_query.py`](tests/test_delegated_query.py) | Offline `InMemoryRunner` tests (both expressions, broken self-check, RFC 7515 ES256 conformance, `AgentLoader`, and REST smoke contract) |
| [`Dockerfile`](Dockerfile) | Container image running the fixed ADK API server (`KATA_MODE=cloud`, `memory://` storage, zero private keys) |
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

## Which question it answers

Of the four platform questions (in claim order):

1. **What may it do, and spend, right now? (Scrutinise)** — *Paired.* The WIF provider's attribute condition refuses unlisted actors at token exchange, and warehouse row-level security denies rows to any principal without an explicit policy grant.
2. **Whose agent is it? (Tell apart)** — *Primary.* Every warehouse query executes under a short-lived federated credential naming the signed-in user (`SESSION_USER()` = `principal://.../subject/<sub>`), never under the agent's own broad identity.
3. Can you prove it? (Witness)
4. **Can it be taken back? (Recall)** — *Not covered by this kata.*
