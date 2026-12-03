# `stock-agent-identity`

**Agent workload identity via X.509 SPIFFE SVID and mTLS STS**

**Lesson (one line):** *Give the agent its own verifiable workload identity (an X.509 SPIFFE SVID exchanged at mTLS STS for a short-lived federated token); never forward the user's bearer token and never ship a downloaded service-account key.*

```
user bearer ──▶ [front_door_admit] ──(user token & static SA keys REFUSED)──▶ agent workload
                                                                                    │
  offline / local: X.509 SVID (SAN URI = spiffe://kata.invalid/agent/inventory-reader)
                   private key stays local (mTLS handshake only; NEVER uploaded)     │
                   ──▶ POST https://sts.mtls.googleapis.com/v1/token                 │
                       subject_token_type = urn:ietf:params:oauth:token-type:mtls    │
                       WIF pool kata-sai / provider kata-sai-x509                    │
                       mapping:   google.subject = assertion.subject.dn.cn           │
                                  attribute.spiffe_id = assertion.san.uri            │
                       condition: assertion.san.uri == expected SPIFFE ID            │
                                                                                     ▼
                                                            short-lived federated token
                                                            (principalSet://.../attribute.spiffe_id/...)
                                                                                     │
  cloud:           Cloud Run runtime identity (keyless platform metadata;            │
                   managed SPIFFE issuance is the platform's step)                   ▼
                                                            read-only Cloud Storage bucket
                                                            (audit records workload principal, NEVER user)
                                                                                     │
                                                                                     ▼
                                                                             synthesize_report
                                                                           (completed | refused)
```

This is a **platform kata**: it teaches the managed cloud half of workload identity alongside its in-process twin ([`../delegation-hop-envelope/`](../delegation-hop-envelope/)). Every node is deterministic (no LLM, no `.env`), running in three modes via `KATA_MODE`:

- **`offline`** (default for `pytest`): generates an in-memory P-256 kata CA (root + intermediate) and leaf SVIDs, validates chains cryptographically in a strict fake mTLS STS, and audits calls in a fake read-only storage bucket — zero network, zero credentials.
- **`local`**: runs the agent on your laptop against **real** Google Cloud Workload Identity Federation (`sts.mtls.googleapis.com`) and a real read-only Cloud Storage bucket. Only the **public** CA trust store is uploaded; private keys stay local in `.kata/` (`0700`, keys `0400`, gitignored).
- **`cloud`**: deploys the `fixed` app to Cloud Run as `kata-stock-agent-identity` under the shared zero-role runtime service account; smoke checks verify the runtime uses its own keyless identity and refuses user tokens and static keys. Managed platform SPIFFE issuance in cloud runtimes is the platform's step.

## Files

| File | Purpose |
|---|---|
| [`clock.py`](clock.py) | Injectable UTC clock (`system_clock`, `ManualClock`) for deterministic X.509 validity and expiry tests |
| [`pki.py`](pki.py) | P-256 (ES256) kata CA (root + intermediate), SPIFFE SVID issuance, cryptographic chain verification, and local `.kata/` PKI writer |
| [`models.py`](models.py) | Domain models, strict offline fakes (`FakeMtlsSts`, `FakeStorageBucket`), real laptop mTLS STS client (`RealLocalStsClient`), GCS JSON reader, and Cloud Run metadata identity client |
| [`fixed/identity.py`](fixed/identity.py) | Fixed primitive: refuses user bearer tokens and downloaded static SA keys, exchanges the agent's X.509 SVID at mTLS STS, fails closed on any STS rejection, and calls the bucket strictly as the workload principal |
| [`broken/identity.py`](broken/identity.py) | Broken starting point: forwards the user's bearer token or a downloaded static SA key to storage, and falls back to the user's token when STS rejects a bad SVID |
| [`phases.py`](phases.py) | Deterministic `@node` phases (`front_door_admit` → `exchange_svid_at_sts` → `read_catalog_bucket` → `synthesize_report`) |
| [`flows.py`](flows.py) | Both ADK 2.x workflow expressions (`dynamic_app` / `dynamic_root` and `graph_app` / `graph_root`) |
| [`agent.py`](agent.py) | Root `adk web` / `adk api_server` entry point (`fixed` variant) |
| [`apps/dynamic/agent.py`](apps/dynamic/agent.py) | `adk web` entry for the dynamic expression |
| [`apps/graph/agent.py`](apps/graph/agent.py) | `adk web` entry for the graph expression |
| [`run_local.py`](run_local.py) | Laptop CLI runner for `KATA_MODE=local` against real mTLS STS and GCS |
| [`conftest.py`](conftest.py) | `KATA=fixed\|broken` selector for `pytest` (keeps `KATA_MODE=offline`) |
| [`tests/test_stock_agent_identity.py`](tests/test_stock_agent_identity.py) | Offline `InMemoryRunner`, PKI, cloud-adapter, and REST contract suite covering both expressions and broken self-checks |
| [`Dockerfile`](Dockerfile) | Container build serving the `fixed` app via `adk api_server` (`.dockerignore` excludes `.kata/`) |
| [`setup.sh`](setup.sh) / [`smoke.sh`](smoke.sh) / [`teardown.sh`](teardown.sh) | Idempotent provisioning of WIF X.509 + bucket + local `.kata/` PKI + Cloud Run deploy, live cloud + local smoke checks, and verified teardown |
| [`.gitignore`](.gitignore) | Ignores `.kata/` so local CA and leaf private keys are never committed |

## Run it

From this kata folder:

### 1 · Offline (no network, no credentials)

```bash
# Offline acceptance suite (fixed variant; broken self-checks skipped by default):
uv run pytest -q

# Maintainers: also run the broken-variant self-checks:
KATA_SELFCHECK=1 uv run pytest -q

# Participant exercise: run against broken/ to see every security invariant fail:
KATA=broken uv run pytest -q

# Interactive UI:
uv run adk web . --port 8766
uv run adk web stock_agent_identity/apps --port 8766
```

In `adk web`, send a plain prompt (for example, `"read catalog"`, `"forward user token"`, `"wrong spiffe"`, or `"untrusted ca"`) or JSON such as `{"fault": "wrong_spiffe_id"}` or `{"fault": "expired_svid"}`.

### 2 · Local laptop X.509 WIF (real cloud services, local private key)

After `PROJECT_ID=<your-project> ./setup.sh` (from this kata folder):

```bash
./setup.sh
KATA_MODE=local uv run python -m stock_agent_identity.run_local
```

This runs four live checks from your laptop against `https://sts.mtls.googleapis.com/v1/token` and `gs://kata-stock-agent-identity-<project-id>`:

1. **Expected SVID** (`spiffe://kata.invalid/agent/inventory-reader`) → exchanges over mTLS → lists `inventory/catalog-sample.json` as the federated `attribute.spiffe_id` principal.
2. **Different SPIFFE ID** (`spiffe://kata.invalid/agent/other-agent`, signed by the **same** kata CA) → refused by the provider's attribute condition.
3. **Forwarded user token** → refused by the agent before any cloud call.
4. **Downloaded static SA key** → refused by the agent before any cloud call.

You can also inspect the local mode interactively via `KATA_MODE=local uv run adk web . --port 8766`.

### 3 · Cloud tier (Cloud Run + local verification + teardown)

```bash
./setup.sh
./smoke.sh
./teardown.sh
```

Always run `./teardown.sh` even if `smoke.sh` fails.

## Platform resources provisioned by `setup.sh`

| Resource | Name | Teardown |
|---|---|---|
| Local kata CA + leaf SVIDs + cred configs | `.kata/` (`0700`, keys `0400`, gitignored; never uploaded) | Deleted by `teardown.sh` |
| WIF pool + X.509 provider (`create-x509`, public trust store only, mapping `google.subject=assertion.subject.dn.cn,attribute.spiffe_id=assertion.san.uri`, condition on expected SPIFFE ID) | `kata-sai` / `kata-sai-x509` | Deleted by name and listed to prove absent |
| Read-only storage bucket (label `adk-kata=stock-agent-identity`, 1 synthetic object) | `kata-stock-agent-identity-<project-id>` | Label-checked, emptied, deleted, listed |
| Single IAM binding on that bucket | `roles/storage.objectViewer` for `principalSet://…/workloadIdentityPools/kata-sai/attribute.spiffe_id/spiffe://kata.invalid/agent/inventory-reader` | Removed with bucket |
| Cloud Run service (label `adk-kata=stock-agent-identity`, zero-role shared runtime SA) | `kata-stock-agent-identity` | Deleted by label + images removed |

## Optional macOS Keychain hardening (advanced, not required)

By default, `setup.sh` writes a `google-auth` key-file credential config (`wif-x509.json` + `certificate_config.json`) pointing at `.kata/agent-svid.key` (mode `0400`), because `google-auth`'s X.509 supplier reads key files only.

On macOS, you can optionally harden private key custody so the key never sits as a readable file on disk:

1. Export the leaf cert and key into a legacy-compatible PKCS#12 bundle (macOS Keychain rejects OpenSSL 3's default AES-256 PKCS#12 cipher) and import it **non-exportable** (`-x`) into the login Keychain:

   ```bash
   PASS=$(openssl rand -hex 16)
   openssl pkcs12 -export -keypbe PBE-SHA1-3DES -certpbe PBE-SHA1-3DES -macalg sha1 \
     -inkey stock_agent_identity/.kata/agent-svid.key \
     -in stock_agent_identity/.kata/agent-svid.pem \
     -name kata-sai-inventory-reader \
     -out /tmp/kata-sai.p12 -passout "pass:$PASS"
   security import /tmp/kata-sai.p12 -k ~/Library/Keychains/login.keychain-db -P "$PASS" -x
   rm -f /tmp/kata-sai.p12
   ```

2. Perform the mTLS STS exchange using Apple's `/usr/bin/curl` with `CURL_SSL_BACKEND=secure-transport`, selecting the Keychain identity by its **colon-free CN** (`--cert kata-sai-inventory-reader`) and sending `subject_token` as a JSON array of base64 DER leaf certificate(s) to `https://sts.mtls.googleapis.com/v1/token`.
3. **Do not use ECP (`ecp_http_proxy` / `libecp`) on macOS**: its macOS selector matches only by issuer and keychain type, which collides when multiple client certificates share a CA and causes STS to reject the handshake with a client-certificate mismatch.
4. After testing, delete the imported Keychain identity: `security delete-identity -c 'kata-sai-inventory-reader' ~/Library/Keychains/login.keychain-db`.

## What ADK gives you vs what you add

| Capability | ADK 2.x gives you | You add in `stock_agent_identity` |
|---|---|---|
| Deterministic workflow structure | `@node` function nodes, `Workflow` (`dynamic` and `graph` expressions), conditional routing via `ctx.route` | Four-phase identity boundary (`front_door_admit` → `exchange_svid_at_sts` → `read_catalog_bucket` → `synthesize_report`) keeping secrets out of persisted events |
| Serving & session ledger | `InMemoryRunner`, `adk web`, `adk api_server` (`/apps/.../sessions`, `/run`) | Structured audit summary distinguishing front-door `user_id` from `audited_principal`, `token_kind`, and `user_token_forwarded` |
| Front-door credential separation | — | Explicit refusal of forwarded user bearer tokens (`user_token_refused`) and downloaded static SA keys (`downloaded_sa_key_refused`) |
| Workload X.509 SVID + mTLS STS | — | P-256 kata CA, strict offline mTLS STS chain + attribute-condition verifier, and real WIF X.509 provider (`kata-sai` / `kata-sai-x509`) with private key kept local |
| Least-privilege resource binding | — | Single bucket IAM binding scoped to `principalSet://…/attribute.spiffe_id/<expected>` so wrong SPIFFE IDs and ungranted runtimes fail closed |

## Which question it answers

Of the four questions (in claim order — *What may it do, and spend, right now?* · *Whose agent is it?* · *Can you prove it?* · *Can it be taken back?*):

- **Primary — Question 2: Whose agent is it?** (*The agent acts under authority, not as authority.*) Every cloud API call executes under a cryptographically verified, short-lived workload principal derived from the agent's own X.509 SPIFFE SVID (or the platform's keyless runtime identity), never masquerading as the end user and never relying on a downloaded static key.
