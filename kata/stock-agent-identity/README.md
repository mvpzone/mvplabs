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

## The problem

Suppose Alice asks an inventory agent to read a product catalog bucket. In `stock_agent_identity/broken/identity.py`, the agent forwards Alice's bearer token or ships a downloaded service-account key, and even falls back to Alice's token when certificate exchange fails. Storage audit logs then record Alice rather than the agent, or share a long-lived static key with no workload proof. When something goes wrong, nobody can tell which workload made the call.

## How this kata solves it

- **Stop user tokens and static keys early.** `admit_request` strips caller tokens and refuses user bearers or static keys before any cloud call.
- **Exchange a workload certificate over mTLS.** `exchange_workload_identity` presents the agent's SPIFFE SVID at STS while keeping the private key strictly local.
- **Fail closed on every certificate check.** Untrusted CAs, expired certs, handshake mismatches, or wrong SPIFFE IDs halt instead of falling back to user tokens.
- **Scope storage to the workload principal.** `read_bucket_as_workload` calls storage with only the workload token, so audit logs record the workload, never the user.

## Solution architecture

What runs where across local X.509 federation and the Cloud Run tier. Boxes marked *this kata* are created and removed by `setup.sh` / `teardown.sh`; the runtime service account is *shared*.

```mermaid
flowchart TB
    caller(["You: ADK client<br/>smoke.sh"])

    subgraph laptop["Your laptop · local X.509 mode (this kata)"]
        pki[("Local kata CA & SVIDs<br/>stock_agent_identity/pki.py")]
        agent["ADK agent · front door<br/>stock_agent_identity/fixed/identity.py"]
        frontrefused["Refused, zero cloud calls:<br/>user bearer · static SA key"]
        pki -.->|"private key stays local"| agent
    end

    subgraph project["Your Google Cloud project"]
        subgraph wifbox["Workload Identity Federation · this kata"]
            sts["Google mTLS STS<br/>RealLocalStsClient"]
            wif{{"WIF X.509 provider<br/>kata-sai-x509"}}
        end
        stsrefused["Refused, fails closed:<br/>wrong SPIFFE · bad CA · expired"]
        bucket[("Read-only GCS bucket · this kata<br/>RealGcsStorageClient")]
        cloudrun["Cloud Run service · this kata<br/>CloudRunMetadataIdentityClient"]
    end

    caller -->|"1 · catalog request"| agent
    agent -->|"2 · bad credential"| frontrefused
    agent -->|"3 · mTLS SVID exchange"| sts
    sts -->|"4 · check trust & SPIFFE"| wif
    sts -->|"5 · federated token"| bucket
    sts -->|"5 · refused"| stsrefused
    caller -->|"6 · cloud turn"| cloudrun
    cloudrun -.->|"6 · keyless metadata"| bucket
```

1. You send a catalog read request to the agent (locally via `stock_agent_identity/run_local.py` or over the ADK REST API).
2. The front door strips caller tokens and immediately refuses forwarded user bearers or downloaded static keys with zero cloud calls.
3. For a valid workload SVID, the agent sends the public certificate chain to Google mTLS STS while keeping its private key local.
4. STS verifies the chain against the uploaded public trust store and enforces the `kata-sai-x509` SPIFFE attribute condition.
5. Valid SVIDs receive a short-lived federated token to read the bucket as the workload principal; bad certificates fail closed with zero storage calls.
6. In cloud mode, the Cloud Run service acquires its own keyless runtime identity under the shared service account and still refuses user tokens.

## The guarantee

- **Invariant:** For every request handled by `stock_agent_identity/fixed/identity.py`, `admit_request` and `exchange_workload_identity` refuse `user_bearer` and `downloaded_sa_key` credentials before any cloud call, `exchange_workload_identity` presents only the public X.509 certificate chain over mTLS while keeping the private key local, fails closed on any STS or SPIFFE attribute mismatch without falling back to caller tokens, and `read_bucket_as_workload` calls storage only with a verified workload token. A leaf must carry exactly one `spiffe://` URI — more than one, or a non-SPIFFE URI, fails chain verification; none fails the pool's attribute condition.
- **Assumes:** The front door separates caller credentials from workload credentials; the local filesystem (`0700` dir, `0400` keys) or macOS Keychain protects the SVID private key; the WIF provider's public trust store contains only legitimate CA roots/intermediates; the clock used for certificate validity checks is accurate; and Cloud Run's metadata server is authentic in cloud mode.
- **Does not cover:** Compromised workloads that already hold a valid leaf private key exfiltrating authorized bucket objects, certificate revocation lists (CRL/OCSP) for prematurely compromised SVIDs before expiry, end-user authorization/delegation chains (covered by `delegation_hop_envelope`), or automated SVID rotation in local mode.
- **Checked by:** `test_1_happy_svid_mtls_sts_exchange_lists_bucket_as_spiffe_principal`, `test_2_user_bearer_token_refused_before_any_cloud_call`, `test_3_downloaded_static_sa_key_refused`, `test_4_different_spiffe_id_refused_by_attribute_condition`, `test_5_missing_san_uri_refused_by_attribute_condition`, `test_6_untrusted_ca_refused_even_with_matching_spiffe_id`, `test_7_expired_svid_refused_via_injectable_clock`, `test_8_mtls_handshake_leaf_mismatch_refused`, `test_9_wrong_subject_token_type_refused`, `test_10_private_key_never_leaves_local_boundary`, `test_11_defence_in_depth_storage_helper_refuses_user_and_static_tokens`, `test_12_cloud_mode_uses_runtime_metadata_and_refuses_user_token`, `test_13_local_pki_writer_enforces_permissions_and_public_only_trust_store`, `test_14_svid_profile_x509_extensions_and_uri_san_rules`, `test_adk_rest_api_matches_smoke_contract`.

## Design notes and standards

- **mTLS X.509 SVID exchange over static service-account keys or user token forwarding.** Shipping JSON keys or relaying user bearers — leaks long-lived credentials and hides which workload acted; mTLS STS proves private-key possession locally and mints a short-lived workload principal.
- **Provider attribute condition on `assertion.san.uri` over trust-store membership alone.** Trusting any leaf signed by the kata CA — lets a sibling agent (`other-agent`) obtain storage access; pinning `attribute.spiffe_id` in the WIF condition and bucket IAM binding isolates one workload.
- **Defence-in-depth token-kind check inside `read_bucket_as_workload`.** Checking credentials only at the front door — fails if a bug or refactor passes a raw user bearer directly to the storage helper; rejecting `user_bearer` and `downloaded_sa_key` at both boundaries prevents fallback leaks.
- **Builds on:** SPIFFE X.509-SVID (`SAN URI` `spiffe://...`), X.509 v3 / PKIX (RFC 5280) with ECDSA P-256 (`SECP256R1`) and SHA-256, OAuth 2.0 Token Exchange (RFC 8693, `urn:ietf:params:oauth:grant-type:token-exchange`), mutual-TLS client-certificate exchange (`urn:ietf:params:oauth:token-type:mtls`, a Google Cloud STS token type (not an IANA-registered RFC 8693 type), with an RFC 7515 `x5c`-shaped DER chain), Google Cloud Workload Identity Federation / mTLS STS, and ADK `Workflow` / `@node` events.
- **Related work:** RFC 8705 (OAuth 2.0 Mutual-TLS Client Authentication and Certificate-Bound Access Tokens) standardizes mTLS client auth and cert-bound tokens (differs: Google mTLS STS issues a short-lived bearer federated token via its own `mtls` subject-token type rather than an RFC 8705 cert-bound token); SPIFFE Federation standardizes cross-domain trust-bundle exchange (this kata uploads a static local CA bundle to WIF); IETF WIMSE (IETF drafts `draft-ietf-wimse-arch`, `draft-ietf-wimse-workload-creds`) defines multi-system workload credentials.
- **Where the standard is silent:** SPIFFE X.509-SVID, RFC 8693, RFC 8705, and the IETF WIMSE drafts define how a workload authenticates and exchanges its own credential, not refusing forwarded user bearer tokens and static service-account keys at the agent boundary or failing closed without falling back to caller credentials when exchange fails.
- **Measured:** On macOS Keychain hardening runs, OpenSSL 3's default AES-256 PKCS#12 cipher is rejected by Keychain (requiring legacy PBE-SHA1-3DES export), and `ecp_http_proxy` (`libecp`) collides when multiple client certificates share a CA because its selector matches only issuer and keychain type.

## Files

| File | Purpose |
|---|---|
| [`clock.py`](stock_agent_identity/clock.py) | Injectable UTC clock (`system_clock`, `ManualClock`) for deterministic X.509 validity and expiry tests |
| [`pki.py`](stock_agent_identity/pki.py) | P-256 (ES256) kata CA (root + intermediate), SPIFFE SVID issuance, cryptographic chain verification, and local `.kata/` PKI writer |
| [`models.py`](stock_agent_identity/models.py) | Domain models, strict offline fakes (`FakeMtlsSts`, `FakeStorageBucket`), real laptop mTLS STS client (`RealLocalStsClient`), GCS JSON reader, and Cloud Run metadata identity client |
| [`fixed/identity.py`](stock_agent_identity/fixed/identity.py) | Fixed primitive: refuses user bearer tokens and downloaded static SA keys, exchanges the agent's X.509 SVID at mTLS STS, fails closed on any STS rejection, and calls the bucket strictly as the workload principal |
| [`broken/identity.py`](stock_agent_identity/broken/identity.py) | Broken starting point: forwards the user's bearer token or a downloaded static SA key to storage, and falls back to the user's token when STS rejects a bad SVID |
| [`phases.py`](stock_agent_identity/phases.py) | Deterministic `@node` phases (`front_door_admit` → `exchange_svid_at_sts` → `read_catalog_bucket` → `synthesize_report`) |
| [`flows.py`](stock_agent_identity/flows.py) | Both ADK 2.x workflow expressions (`dynamic_app` / `dynamic_root` and `graph_app` / `graph_root`) |
| [`agent.py`](stock_agent_identity/agent.py) | Root `adk web` / `adk api_server` entry point (`fixed` variant) |
| [`apps/dynamic/agent.py`](stock_agent_identity/apps/dynamic/agent.py) | `adk web` entry for the dynamic expression |
| [`apps/graph/agent.py`](stock_agent_identity/apps/graph/agent.py) | `adk web` entry for the graph expression |
| [`run_local.py`](stock_agent_identity/run_local.py) | Laptop CLI runner for `KATA_MODE=local` against real mTLS STS and GCS |
| [`conftest.py`](conftest.py) | `KATA=fixed\|broken` selector for `pytest` (keeps `KATA_MODE=offline`) |
| [`tests/test_stock_agent_identity.py`](stock_agent_identity/tests/test_stock_agent_identity.py) | Offline `InMemoryRunner`, PKI, cloud-adapter, and REST contract suite covering both expressions and broken self-checks |
| [`Dockerfile`](stock_agent_identity/Dockerfile) | Container build serving the `fixed` app via `adk api_server` (`.dockerignore` excludes `.kata/`) |
| [`setup.sh`](setup.sh) / [`smoke.sh`](smoke.sh) / [`teardown.sh`](teardown.sh) | Idempotent provisioning of WIF X.509 + bucket + local `.kata/` PKI + Cloud Run deploy, live cloud + local smoke checks, and verified teardown |
| [`.gitignore`](.gitignore) | Ignores `.kata/` so local CA and leaf private keys are never committed |

## Run it

From this kata folder (after installing dependencies once with `uv venv && uv pip install -e .`):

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

From this kata folder, export your project variables and run `./setup.sh` once (bootstraps shared resources, writes `env.sh`, and provisions the kata):

```bash
export PROJECT_ID=<your-project>
export REGION=us-central1                   # optional; default us-central1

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

From this kata folder (skip the exports and `./setup.sh` if you already ran them above):

```bash
export PROJECT_ID=<your-project>
export REGION=us-central1                   # optional; default us-central1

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

## Where you saw this

When an agent acts for a person and calls a cloud API, forwarding the user's bearer token or shipping a static service-account key blurs accountability. Companion to [`delegation-hop-envelope`](../delegation-hop-envelope/), this kata stops user tokens at the front door and gives the agent its own workload identity. It exchanges a SPIFFE X.509 workload certificate over mutual TLS at a Security Token Service (STS) for a short-lived principal scoped to one read-only resource, rejecting invalid chains or wrong identities.

## Which question it answers

Of the four platform questions (in claim order — *What may it do, and spend, right now?* · *Whose agent is it?* · *Can you prove it?* · *Can it be taken back?*):

1. **What may it do, and spend, right now? (Scrutinise)** — *Supporting.* The bucket's single read-only IAM binding (`roles/storage.objectViewer`) is scoped to the federated `attribute.spiffe_id` principal, blocking wrong SPIFFE IDs and ungranted runtimes.
2. **Whose agent is it? (Tell apart)** — *Primary.* Every storage call executes under a cryptographically verified, short-lived workload principal from the agent's X.509 SPIFFE SVID (or keyless runtime identity), never forwarding user tokens or static keys.
3. **Can you prove it? (Witness)** — *Supporting.* Storage audit logs record the federated workload principal rather than the end user, proving which workload read the bucket.
4. **Can it be taken back? (Recall)** — *Not the lesson here.* Deleting the WIF provider or removing the bucket IAM binding stops new exchanges and reads once short-lived federated tokens expire.

**The claim behind it:** *The agent acts under authority, not as authority.*
