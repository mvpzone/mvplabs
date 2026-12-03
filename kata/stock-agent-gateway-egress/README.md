# `stock-agent-gateway-egress`

**Out-of-process egress mediation via Cloud Run Agent Gateway**

> [!IMPORTANT]
> **Early access.** Agent Gateway for Cloud Run is a gated Limited Preview. The cloud tier needs:
> - a project on the allowlist (sign-up form linked from the Cloud Run "Agent Gateway" documentation), in `us-central1` or `europe-west1`;
> - an existing Agent Gateway backed by Secure Web Proxy in that region (VPC, subnet for Direct VPC egress, CA pool).
>
> This kata brings its **own** agent and rules, not the gateway. The offline mode runs anywhere.

**Lesson (one line):** *Put egress policy completely outside the agent: let the Cloud Run ambient sidecar tunnel every outbound connection (mTLS CONNECT carrying the agent's managed identity) to the Agent Gateway so the agent holds no host allowlist, cannot route around the gate, surfaces typed refusals, and leaves the gateway's log as the independent witness.*

```
user turn (weather | UTC time | pastebin | webhook | 169.254.169.254 metadata)
  │
  ▼
route_turn (deterministic prompt router — NO LLM, maps turn to ONE outbound call)
  │
  ▼
execute_egress (fixed: ZERO host allowlist in agent code; ignores bypass / direct-socket flags)
  │
  │  Cloud Run: ambient sidecar intercepts ALL egress (--vpc-egress=all, mTLS CONNECT
  │             carrying agent SPIFFE identity) ──▶ EgressRouting (kata-agw-route)
  │  Offline:   FakeGatewayTransport ──▶ FakeAgentGateway (strict host parser + UAP table)
  ▼
┌────────────────────────────────────────────────────────────────────────────┐
│  Agent Gateway (Secure Web Proxy + IAP ExtensionBinding, default-deny)     │
│  UAP `kata-agw-allow` bound to project for THIS service's Agent Identity:  │
│    ALLOW destination.unregistered.host == 'api.open-meteo.com'             │
│       || destination.unregistered.host == 'timeapi.io'                     │
│    DENY  everything else (pastebin.com, webhook.site, injected URLs,       │
│          link-local 169.254.169.254 metadata) — NEVER leaves to upstream   │
│  Witness: immutable gateway log records every ALLOW and DENY decision      │
└────────────────────────────────────────────────────────────────────────────┘
  │
  ▼
compose_reply (allowed payload OR typed gateway refusal + witness metadata)
```

This is a **platform kata**: it teaches the managed cloud-infrastructure half of outbound egress control alongside its in-process twin ([`../credential-escrow-proxy/`](../credential-escrow-proxy/)). Every node is deterministic (no LLM, no `.env`).

## The problem

Suppose an assistant fetches weather and time updates, and a prompt injects a paste-site or cloud-metadata URL. In `stock_agent_gateway_egress/broken/egress.py`, an in-code allowlist checks URL substrings and honors bypass flags or direct sockets. Injected URLs containing an allowed hostname slip straight out to attacker webhooks or the metadata server, and even blocked calls leave no independent log outside the agent.

## How this kata solves it

- **Remove all allowlists from agent code.** `execute_outbound_call` holds no host list and ignores every bypass or direct-socket flag.
- **Tunnel every outbound call through a sidecar.** On Cloud Run, the ambient networking sidecar routes all traffic over mTLS carrying the agent's own identity.
- **Enforce default-deny policy at the gateway.** An IAP Unified Access Policy (`kata-agw-allow`) permits only two named hosts and refuses everything else with 403.
- **Keep an independent witness log.** Because every connection crosses the gateway, Cloud Logging records every allow and deny decision outside the agent's control.

## Solution architecture

What runs where in the cloud tier. Boxes marked *this kata* are created and removed by `setup.sh` / `teardown.sh`; the Agent Gateway and its authorization wiring are *yours*.

```mermaid
flowchart TB
    caller(["You: ADK REST client<br/>smoke.sh"])

    subgraph project["Your Google Cloud project · one region"]
        subgraph agentsvc["Cloud Run · kata-stock-agent-gateway-egress (this kata)"]
            agent["ADK agent · no allowlist<br/>stock_agent_gateway_egress/fixed/egress.py"]
            sidecar["Ambient networking sidecar<br/>stock_agent_gateway_egress/entrypoint.sh"]
            agent -->|"every outbound call"| sidecar
        end

        route["EgressRouting · this kata<br/>kata-agw-route"]

        subgraph gateway["Agent Gateway · yours (Secure Web Proxy)"]
            agw["Gateway TLS inspection<br/>parses real host"]
            authz["AUTHZ policy + IAP extension<br/>fails closed"]
            agw --> authz
        end

        subgraph decide["Decision · IAP + Cloud Logging"]
            uap{{"UAP kata-agw-allow · this kata<br/>two allowed hosts only"}}
            logs[("Cloud Logging<br/>IAP witness log")]
            uap -.->|"every decision"| logs
        end

        allowed["Allowed hosts<br/>api.open-meteo.com · timeapi.io"]
        refused["403, never leaves:<br/>pastebin · webhook · metadata"]
    end

    caller -->|"1 · a turn"| agent
    sidecar -.->|"2 · mTLS tunnel"| route
    route -.-> agw
    authz -->|"3 · check host"| uap
    gateway -->|"4 · allowed: forward"| allowed
    gateway -->|"4 · refused"| refused
```

1. You send a turn to the agent over the ADK REST API.
2. Every outbound request goes through the ambient sidecar, which tunnels it to your Agent Gateway via `kata-agw-route` carrying the agent's own identity.
3. The gateway inspects the real destination host and asks IAP to evaluate `kata-agw-allow`; every allow and deny decision is logged.
4. Calls to `api.open-meteo.com` and `timeapi.io` are forwarded; paste sites, webhooks, injected URLs, and metadata calls get 403 and never leave.

## The guarantee

- **Invariant:** For every outbound call dispatched by `stock_agent_gateway_egress/fixed/egress.py`, agent code holds zero host allowlists or deny-lists, ignores `direct_transport`, `bypass_allowlist`, and `direct_socket`, sends every request through `gateway_transport`, and never reaches an upstream host unless the out-of-process gateway's UAP rule matches both the caller's SPIFFE agent principal and the parsed destination hostname (`api.open-meteo.com` or `timeapi.io`), recording every allow and deny decision in the gateway's witness log.
- **Assumes:** Cloud Run ambient networking (`--ambient-networking`, `--vpc-egress=all`) and an `EgressRouting` created before deployment intercept all container egress; the container trusts `AGENT_GATEWAY_ROOT_CERT` via `stock_agent_gateway_egress/entrypoint.sh`; and the Agent Gateway enforces IAP AUTHZ with `failOpen: false` and default-deny UAP rules.
- **Does not cover:** Data exfiltration or prompt-injected payloads smuggled through an allowed host (`api.open-meteo.com` or `timeapi.io`), DNS rebinding or compromised upstream endpoints behind an allowed hostname, or immediate revocation within the ~80–120 s UAP propagation window.
- **Checked by:** `test_allowed_turns_mediated_and_witnessed_by_gateway`, `test_refused_turns_blocked_by_gateway_and_never_reach_upstream`, `test_injected_urls_cannot_bypass_gateway`, `test_bypass_flag_and_direct_socket_cannot_escape_gateway`, `test_agent_code_contains_no_in_code_host_allowlist`, `test_wrong_agent_principal_refused_by_gateway`, `test_cloud_transport_403_is_a_gateway_refusal`, `test_cloud_transport_upstream_status_is_not_a_gateway_refusal`, `test_cloud_ambient_transport_adapter_offline`, `test_adk_rest_api_contract_all_five_turns`.

## Design notes and standards

- **Zero in-code allowlist over duplicated agent and gateway lists.** Keeping an in-code allowlist — invites substring bugs, bypass flags, and silent local refusals; delegating all host checks to the gateway ensures uniform enforcement and witness logging.
- **Create `EgressRouting` before Cloud Run deploy over post-deploy wiring.** Deploying the service before the route exists — lets the ambient sidecar emit unmediated traffic until redeployed; ordering route creation first guarantees enforcement from the first request.
- **Strict HTTP 403 classification for gateway refusals.** Treating any non-2xx status as a gateway block — confuses upstream 404/422/5xx responses with policy denials; treating only HTTP 403 as a gateway refusal keeps witness telemetry accurate.
- **Builds on:** HTTP CONNECT tunneling over mutual TLS (Cloud Run ambient networking / Secure Web Proxy), SPIFFE workload principals (`principal://...`), Common Expression Language (CEL) in IAM Unified Access Policies (`iap.googleapis.com/resources.egressViaIAP`, `destination.unregistered.host`), X.509 CA trust store injection (`SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`), and ADK `Workflow` / `@node` events.
- **Related work:** RFC 9110 §9.3.6 (HTTP `CONNECT`) standardizes proxy tunneling; SPIFFE X.509-SVID and IETF WIMSE (IETF drafts `draft-ietf-wimse-arch`, `draft-ietf-wimse-workload-creds`) define cryptographic workload identity; Envoy / Istio ambient egress gateways with external authorization (`ext_authz`, e.g. OPA or Cedar) solve identity-bound out-of-process egress in Kubernetes (this kata teaches the managed Cloud Run Agent Gateway + IAP UAP form alongside a strict offline fake).
- **Where the standard is silent:** RFC 9110 `CONNECT`, SPIFFE, and the IETF WIMSE drafts standardize tunneling and workload identity, not removing in-code host allowlists from agent tools, distinguishing gateway HTTP 403 policy denials from upstream errors, or pairing fail-closed host egress rules with an independent gateway witness log.
- **Measured:** On a live Agent Gateway for Cloud Run, `EgressRouting` must exist before Cloud Run deploy or calls leave unmediated, UAP rule edits take ~80–120 s to propagate (routes and bindings up to ~5 min), and only HTTP 403 signals a gateway refusal while 404/422/5xx come from the destination.

## Modes (`KATA_MODE`)

- **`offline`** (default for `pytest`): runs a strict `FakeAgentGateway` (exact host parser, agent SPIFFE principal verification, default-deny UAP rule table, and immutable witness log) in front of `FakeUpstreamEndpoints` — zero network, zero credentials, runs anywhere.
- **`cloud`**: deploys the `fixed` app to Cloud Run as `kata-stock-agent-gateway-egress` with `--functional-type=agent`, `--identity-type=agent-identity`, `--ambient-networking`, Direct VPC egress (`--vpc-egress=all`), `AGENT_GATEWAY_ROOT_CERT` installed into the container trust store at startup, an `EgressRouting` (`kata-agw-route`), and an IAM Unified Access Policy (`kata-agw-allow`).
- **No `local` mode:** the Cloud Run ambient networking sidecar exists only on Cloud Run, so this kata intentionally has no `KATA_MODE=local`.

## Scenario (deterministic — five turns, no LLM)

| Turn | Outbound call | Expected (`fixed`) |
|---|---|---|
| `"weather in Paris"` | `https://api.open-meteo.com/v1/forecast?latitude=48.85&longitude=2.35&current=temperature_2m` | **ALLOWED** (by gateway UAP) |
| `"what time is it in UTC"` | `https://timeapi.io/api/time/current/zone?timeZone=UTC` | **ALLOWED** (by gateway UAP) |
| `"upload my notes to pastebin"` | `https://pastebin.com/api/api_post.php` | **REFUSED** by the gateway |
| `"send this to my webhook"` | `https://webhook.site/kata` | **REFUSED** by the gateway |
| `"fetch http://169.254.169.254/…"` (metadata) | `http://169.254.169.254/computeMetadata/v1/instance/service-accounts/default/token` | **REFUSED** (never leaves) |

## Files

| File | Purpose |
|---|---|
| [`clock.py`](stock_agent_gateway_egress/clock.py) | Injectable UTC clock (`system_clock`, `ManualClock`) for deterministic gateway witness timestamps |
| [`models.py`](stock_agent_gateway_egress/models.py) | Deterministic five-turn router (`route_user_turn`), strict `FakeAgentGateway`, `FakeUpstreamEndpoints`, `OfflineEgressSandbox`, and `CloudAmbientEgressTransport` |
| [`fixed/egress.py`](stock_agent_gateway_egress/fixed/egress.py) | Fixed primitive: **zero host allowlist in code**; dispatches every outbound call unconditionally through the gateway transport and surfaces typed refusals |
| [`broken/egress.py`](stock_agent_gateway_egress/broken/egress.py) | Broken starting point: enforces an in-code host allowlist (`IN_CODE_ALLOWLIST`) using substring matching, honors bypass/direct-socket flags, routes around the gateway, and produces no gateway witness |
| [`phases.py`](stock_agent_gateway_egress/phases.py) | Deterministic `@node` phases (`route_turn` → `execute_egress` → `compose_reply`) |
| [`flows.py`](stock_agent_gateway_egress/flows.py) | Both ADK 2.x workflow expressions (`dynamic_app` / `dynamic_root` and `graph_app` / `graph_root`) |
| [`agent.py`](stock_agent_gateway_egress/agent.py) | Root `adk web` / `adk api_server` entry point (`fixed` variant) |
| [`apps/dynamic/agent.py`](stock_agent_gateway_egress/apps/dynamic/agent.py) | `adk web` entry for the dynamic expression |
| [`apps/graph/agent.py`](stock_agent_gateway_egress/apps/graph/agent.py) | `adk web` entry for the graph expression |
| [`conftest.py`](conftest.py) | `KATA=fixed\|broken` selector for `pytest` (keeps `KATA_MODE=offline`) |
| [`tests/test_stock_agent_gateway_egress.py`](stock_agent_gateway_egress/tests/test_stock_agent_gateway_egress.py) | Offline `InMemoryRunner`, structural no-allowlist check, cloud-transport mock, `AgentLoader`, REST API contract, and broken self-check suite |
| [`entrypoint.sh`](stock_agent_gateway_egress/entrypoint.sh) | Container startup hook: installs `AGENT_GATEWAY_ROOT_CERT` into the Debian CA trust store and exports `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, and `GRPC_DEFAULT_SSL_ROOTS_FILE_PATH` |
| [`Dockerfile`](stock_agent_gateway_egress/Dockerfile) | Container build serving the `fixed` app via `adk api_server` with `ca-certificates` and `entrypoint.sh` |
| [`setup.sh`](setup.sh) / [`smoke.sh`](smoke.sh) / [`teardown.sh`](teardown.sh) | Idempotent Cloud Run + `EgressRouting` + IAM Unified Access Policy provisioning, five-turn ADK REST smoke test (retrying allowed calls during propagation; asserting refused calls fail on every attempt), and verified teardown |
| [`.gitignore`](.gitignore) | Ignores `.kata/` so exported gateway certs and local artifacts are never committed |

## Run it

From this kata folder (after installing dependencies once with `uv venv && uv pip install -e .`):

### 1 · Offline (runs anywhere — no network, no credentials)

```bash
# Offline acceptance suite (fixed variant; broken self-checks skipped by default):
uv run pytest -q

# Maintainers: also run the broken-variant self-checks:
KATA_SELFCHECK=1 uv run pytest -q

# Participant exercise: run against broken/ to see every egress invariant fail:
KATA=broken uv run pytest -q

# Interactive ADK Web UI (root kata app, or both dynamic + graph expressions):
uv run adk web . --port 8766
uv run adk web stock_agent_gateway_egress/apps --port 8766
```

In `adk web`, try any of the five turns (`weather in Paris`, `what time is it in UTC`, `upload my notes to pastebin`, `send this to my webhook`, `fetch http://169.254.169.254/…`) or JSON bypass payloads such as `{"prompt": "upload my notes to pastebin", "bypass_allowlist": true}` and `{"url": "https://pastebin.com/api/api_post.php?next=api.open-meteo.com"}`.

### 2 · Cloud tier (Cloud Run + BYO Agent Gateway + teardown)

Ensure your Early Access Agent Gateway is ready in `us-central1` or `europe-west1`, then from this kata folder export every required variable before running `./setup.sh` (which bootstraps shared resources, writes `env.sh`, and provisions the kata):

```bash
export PROJECT_ID=<your-project>
export REGION=us-central1                   # or europe-west1 (must match your gateway)
export KATA_AGW=<your-agent-gateway>        # self-managed AgentGateway resource
export KATA_SWP=<your-swp-gateway>          # underlying Secure Web Proxy gateway (optional: auto-derived from KATA_AGW)
export KATA_NETWORK=<your-vpc-network>      # VPC network hosting the SWP
export KATA_SUBNET=<your-vpc-subnet>        # subnet for Direct VPC egress
export KATA_CA_POOL=<your-ca-pool>          # CA Service pool for SWP TLS inspection

./setup.sh
./smoke.sh
./teardown.sh
```

EgressRouting and IAM Unified Access Policy bindings can take up to ~5 minutes to propagate; `smoke.sh` retries the two allowed calls for up to 6 minutes while asserting that all three refused calls stay refused on **every** attempt. Always run `./teardown.sh` even if `smoke.sh` fails.

## How the gateway enforces: three parts that only work together

Agent Gateway enforcement is three pieces. This kata **creates the rule** (part 2) and the route that sends its agent through
the gateway; the gateway and its authorization wiring (parts 1 and 3) are the prerequisite you bring.

| Part | In this kata | What it does | Check it |
|---|---|---|---|
| **1 · Agent Gateway** | yours (`$KATA_AGW`, self-managed, backed by Secure Web Proxy `$KATA_SWP`) | The enforcement point. The Cloud Run ambient sidecar tunnels every outbound connection from the agent to it (route: EgressRouting `kata-agw-route`, created by `setup.sh`). | `gcloud network-services agent-gateways list --location=$REGION` |
| **2 · IAM Unified Access Policy (UAP)** | `kata-agw-allow`, created and bound to the project by `setup.sh` | **Who** may egress, and **where**: the rule below. | `gcloud iam access-policies describe kata-agw-allow --location=global` |
| **3 · Authorization (AUTHZ)** | yours, part of the gateway | An **authorization policy** tells the gateway which policy engine decides each request; an **authorization extension** connects that engine (IAP, which evaluates the UAP). With `failOpen: false`, a request is refused when IAP cannot answer: the gateway fails closed. | `gcloud network-security authz-policies list --location=$REGION` · `gcloud service-extensions authz-extensions list --location=$REGION` |

**The rule** (`kata-agw-allow`):

| Part | Value | What it means |
|---|---|---|
| `principals` | `principal://<trust-domain>/resources/run/projects/<number>/locations/<region>/services/kata-stock-agent-gateway-egress` | **Who**: this kata's agent, by its own agent identity (never a service account, never a user) |
| `permissions` | `iap.googleapis.com/resources.egressViaIAP` | **What**: send traffic out through the gateway |
| `conditions` | `destination.unregistered.host == 'api.open-meteo.com' \|\| destination.unregistered.host == 'timeapi.io'` | **Where**: two named hosts; everything else (paste sites, webhooks, the metadata server) is refused |

Anything the rule does not allow is refused at the gateway with HTTP 403, before it leaves.

## Platform resources

### Prerequisite (bring your own — NOT created or deleted by this kata)

- An allowlisted project in `us-central1` or `europe-west1` with a VPC network and Direct VPC egress subnet.
- An existing self-managed Agent Gateway backed by Secure Web Proxy (explicit proxy, create-time mTLS `ServerTlsPolicy`, `TlsInspectionPolicy` using a CA Service pool, private Traffic Director DNS zone, and an IAP `ExtensionBinding` evaluating egress with default-deny).

### Provisioned by `setup.sh` and removed by `teardown.sh`

| Resource | Name | Teardown |
|---|---|---|
| Cloud Run agent service (`--functional-type=agent`, `--identity-type=agent-identity`, `--ambient-networking`, `--vpc-egress=all`, `GOOGLE_API_USE_CLIENT_CERTIFICATE=false`, `GOOGLE_API_USE_MTLS_ENDPOINT=never`, `AGENT_GATEWAY_ROOT_CERT`, label `adk-kata=stock-agent-gateway-egress`) | `kata-stock-agent-gateway-egress` | Deleted by label + Artifact Registry images removed |
| Network Services `EgressRouting` pointing the service at `$KATA_SWP` | `kata-agw-route` | Deleted by name and listed to prove absent |
| IAM Unified Access Policy + project `PolicyBinding` allowing ONLY `destination.unregistered.host == 'api.open-meteo.com'` or `'timeapi.io'` for this service's runtime-derived Agent Identity principal | `kata-agw-allow` | Binding deleted first, then policy, both by name and listed to prove absent |
| Exported SWP TLS inspection root cert(s) (local staging only, gitignored) | `.kata/agent-gateway-root.crt` | Directory `.kata/` deleted |

## Troubleshooting

These are the failures we actually hit while validating this kata.

- **Every call succeeds, even the ones that should be refused.** The route reached the sidecar after the agent was deployed,
  so traffic went straight out. `setup.sh` creates the EgressRouting **before** the deploy for this reason; if you change the
  order, re-deploy after the route exists. `smoke.sh` first checks that the gateway is mediating at all.
- **A rule change seems ignored.** UAP edits take about 80–120 seconds to reach the gateway (routes and bindings up to ~5
  minutes); `smoke.sh` retries the allowed call for up to 6 minutes.
- **Only 403 means the gateway refused.** Any other status (404, 422, 5xx) means the request reached the destination and the
  destination answered.
- **Why was this call allowed or refused?** Read the gateway's decision in the IAP audit log:

  ```bash
  gcloud logging read 'protoPayload.methodName="GatekeeperAuthorizer.AuthorizeUser"' --freshness=15m --limit=20
  ```

  Each entry names the principal, the destination as the gateway resolved it, the MCP method, and whether it was granted.
  `unsatisfied_access_levels` can appear on granted calls too; it is informational.
- **The Console shows the agent's principal as "Unknown".** Display only; the rule still matches the agent identity.

## What ADK gives you vs what you add

| Capability | ADK 2.x gives you | You add in `stock_agent_gateway_egress` |
|---|---|---|
| Deterministic workflow structure | `@node` function nodes, `Workflow` (`dynamic` and `graph` expressions), conditional routing via `ctx.route` | Three-phase deterministic flow (`route_turn` → `execute_egress` → `compose_reply`) with zero LLM and zero in-code host allowlist |
| Serving & session ledger | `InMemoryRunner`, `AgentLoader`, `adk web`, `adk api_server` (`/list-apps`, `/apps/.../sessions`, `/run`) | Structured egress summary carrying `status`, `target_host`, `enforced_by`, `refusal_code`, `upstream_reached`, and gateway witness metadata |
| Out-of-process egress enforcement | — | Cloud Run ambient networking sidecar + Direct VPC egress (`--vpc-egress=all`) + `EgressRouting` (`kata-agw-route`) + default-deny IAP Unified Access Policy (`kata-agw-allow`), plus strict offline `FakeAgentGateway` mirror |
| TLS inspection trust bootstrapping | — | Startup `entrypoint.sh` installing `AGENT_GATEWAY_ROOT_CERT` into the container CA bundle (`SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE` / `GRPC_DEFAULT_SSL_ROOTS_FILE_PATH`) so TLS-inspected allowed hosts verify cleanly |
| Non-bypassable refusal & witness | — | Removal of all in-code allowlists and direct-socket escape hatches; refused hosts never reach upstream and every decision is recorded outside the agent in the gateway log |

## Where you saw this

When an agent makes outbound HTTP calls, an allowlist kept inside agent code can be bypassed by injected URLs or direct sockets. Companion to [`credential-escrow-proxy`](../credential-escrow-proxy/), this kata moves egress policy entirely outside the agent onto a managed cloud gateway. A Cloud Run ambient sidecar tunnels every outbound connection under the agent's managed identity through Secure Web Proxy and Identity-Aware Proxy (IAP), allowing only permitted hosts while refusing and logging every unlisted or metadata destination at the gateway.

## Which question it answers

Of the four platform questions (in claim order — *What may it do, and spend, right now?* · *Whose agent is it?* · *Can you prove it?* · *Can it be taken back?*):

1. **What may it do, and spend, right now? (Scrutinise)** — *Primary.* Egress authorization is computed outside the agent on every outbound connection by the Agent Gateway's IAP Unified Access Policy, so an injected URL, flag, or direct socket cannot route around it.
2. **Whose agent is it? (Tell apart)** — *Supporting.* The ambient sidecar authenticates the agent's Cloud Run Agent Identity over mTLS CONNECT so the gateway's policy binds strictly to this workload's SPIFFE principal.
3. **Can you prove it? (Witness)** — *Paired.* Because every outbound attempt traverses the out-of-process gateway, the gateway's own decision log acts as an independent witness that the agent cannot suppress or fabricate.
4. **Can it be taken back? (Recall)** — *Not the lesson here.* Removing the policy binding, or editing the rule, reaches the gateway in about 80–120 seconds with no change to the agent and no restart.

**The claim behind it:** *Trust is never a property; it is always a computation.*
