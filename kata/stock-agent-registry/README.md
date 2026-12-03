# `stock-agent-registry`

**Registry-driven discovery and tool-level UAP egress policy**

> [!IMPORTANT]
> **Early access.** Agent Gateway for Cloud Run is a gated Limited Preview. The cloud tier needs:
> - a project on the allowlist (sign-up form linked from the Cloud Run "Agent Gateway" documentation), in `us-central1` or `europe-west1`;
> - an existing Agent Gateway backed by Secure Web Proxy in that region (VPC, subnet for Direct VPC egress, CA pool);
> - **Agent Registry set up in the same region** (the gateway reads ONLY its own region's registry).
>
> This kata brings its **own** agent and rules, not the gateway; the MCP server is the shared [`kata-mcp-tools`](../kata-mcp-tools/). The offline mode runs anywhere.

**Lesson (one line):** *Answer "which agents exist, and what may they reach" from Agent Registry rather than from the agent: deploying Cloud Run services with `--functional-type=agent|mcp-server` auto-registers their identities and tools, so the Agent Gateway's IAP Unified Access Policy can authorize registered destinations down to one MCP tool or method instead of raw hosts.*

**Inside the agent** (the same three nodes offline and in the cloud):

```
user turn ("what's the weather" | "delete my profile" | "use the tools at <look-alike URL>")
  │
  ▼
route_turn (deterministic 3-turn router — NO LLM, maps turn to ONE MCP invocation)
  │
  ▼
invoke_mcp (fixed: ZERO hardcoded tool URLs or tool allowlists; discovers server via registry_client)
  │
  │  Cloud Run: ambient sidecar intercepts ALL egress (--vpc-egress=all, mTLS CONNECT carrying
  │             agent SPIFFE identity) ──▶ EgressRouting (kata-sar-route) ──▶ Agent Gateway
  │  Offline:   FakeGatewayMcpTransport ──▶ FakeAgentGateway (regional FakeAgentRegistry + CEL UAP)
  ▼
┌──────────────────────────────────────────────────────────────────────────────────────────┐
│  Agent Gateway (Secure Web Proxy + IAP ExtensionBinding, default-deny, regional registry)│
│  UAP `kata-sar-allow` bound to project for THIS agent's Cloud Run Agent Identity (v1):   │
│    ALLOW destination.agent_registry.mcp_server.name in ['<registry id>', '<full name>']  │
│       && (mcp_server.method == 'tools/list'                                              │
│           || mcp_server.tool.annotations.read_only_hint == true)                         │
│    → weather, joke, prime… allowed (read-only in the toolspec); no tool is named         │
│    DENY  delete_profile / transfer_credits on the SAME server, and any unregistered host │
│  Witness: immutable gateway log records every ALLOW and DENY decision                    │
└──────────────────────────────────────────────────────────────────────────────────────────┘
  │
  ▼
compose_reply (allowed MCP tool output OR typed gateway refusal + registry/witness metadata)
```

This is a **platform kata** paired with [`../stock-agent-gateway-egress/`](../stock-agent-gateway-egress/). Every node is deterministic (no LLM, no `.env`).

## Solution architecture

What runs where in the cloud tier. Boxes marked *this kata* are created and removed by `setup.sh` / `teardown.sh`; the gateway and its authorization wiring are yours; `kata-mcp-tools` is shared (deployed by `../kata-mcp-tools/setup.sh`).

```mermaid
flowchart TB
    caller(["You: ADK REST client<br/>(smoke.sh or adk web)"])

    subgraph project["Your Google Cloud project · one region (us-central1 or europe-west1)"]
        subgraph agentsvc["Cloud Run · kata-stock-agent-registry (this kata)"]
            agent["ADK agent<br/>functional type: agent<br/>own agent identity"]
            sidecar["Ambient<br/>networking sidecar"]
            agent -->|"every outbound call"| sidecar
        end

        route["EgressRouting kata-sar-route<br/>(this kata, created before the deploy)"]

        subgraph gateway["Agent Gateway · yours (backed by Secure Web Proxy)"]
            agw["Gateway<br/>TLS inspection:<br/>reads MCP method + tool"]
            authz["AUTHZ: authz policy<br/>+ IAP extension<br/>(fails closed)"]
            agw --> authz
        end

        subgraph decide["Decision · IAP + Agent Registry"]
            registry[("Agent Registry · same region<br/>kata-mcp-tools toolspec entry<br/>(23 tools, annotations)")]
            uap{{"IAP evaluates UAP kata-sar-allow<br/>(this kata): tools/list or a<br/>read-only tool, on this server"}}
            logs[("Cloud Logging<br/>IAP audit log")]
            uap -.->|"every decision"| logs
        end

        subgraph toolsvc["Cloud Run · kata-mcp-tools (shared, private)"]
            mcp["MCP server<br/>functional type: mcp-server"]
        end
        refused["403, never leaves:<br/>delete_profile ·<br/>unregistered look-alike"]
    end

    caller -->|"1 · a turn"| agent
    sidecar -.->|"2 · tunnel (mTLS, agent identity)"| route
    route -.-> agw
    agw -->|"3 · resolve"| registry
    authz -->|"4 · allowed?"| uap
    gateway -->|"5 · allowed: forward"| mcp
    gateway -->|"5 · refused"| refused
```

1. You send a turn to the agent over the ADK REST API.
2. Every outbound call from the agent goes through the ambient sidecar, which tunnels it to your Agent Gateway (EgressRouting), carrying the agent's own identity.
3. The gateway reads the MCP method and tool, and resolves the destination against Agent Registry (same region only).
4. Its authorization wiring asks IAP to evaluate the UAP for this agent, server, method and tool; the decision is logged.
5. Allowed calls are forwarded to `kata-mcp-tools`; anything else gets 403 and never leaves.

<details>
<summary>The same flow as text</summary>

```
kata-stock-agent-registry        (Cloud Run, --functional-type=agent, agent identity, ambient sidecar)
   │  "what's the weather"
   │  1. looks up kata-mcp-tools in Agent Registry (gets its URL + tools)
   │  2. POST https://kata-mcp-tools-…run.app/mcp  {tools/call weather}
   ▼
ambient sidecar ──tunnel──► Agent Gateway (Secure Web Proxy)
                             • TLS-intercepts, reads the MCP body (method, tool)
                             • resolves the host against Agent Registry → McpServer entry
                             • asks IAP: may this agent principal call this server / method / tool?  (the UAP)
   ▼  allowed → forwards          refused → 403, never leaves
kata-mcp-tools                   (Cloud Run, --functional-type=mcp-server, agent identity, private;
                                  the agent holds roles/run.invoker on it)
```

</details>

## The guarantee

- **Invariant:** For every turn processed by `stock_agent_registry/fixed/registry.py`, the agent contains zero hardcoded tool URLs or tool allowlists, resolves named servers solely through `registry_client`, sends every `tools/list` and `tools/call` through `gateway_transport`, and never reaches an upstream unless the gateway's UAP CEL policy matches the caller's SPIFFE principal, the regional registry's MCP server entry, and either `tools/list` or a tool whose registered toolspec marks `read_only_hint == true`.
- **Assumes:** Cloud Run ambient networking with `--vpc-egress=all` and an `EgressRouting` created before deploy intercepts all outbound sockets; the Agent Gateway terminates and inspects TLS with a CA trusted by the container and enforces IAP AUTHZ with `failOpen: false`; and the regional Agent Registry entry carries an accurate `toolspec.json` with verified `readOnlyHint` annotations.
- **Does not cover:** Calls initiated by the MCP server itself (unless it also runs behind the gateway), semantic abuse or data exfiltration inside an allowed read-only tool's arguments or response body, compromised registry entries that mislabel destructive tools as read-only, or immediate revocation within the ~80–120 s UAP propagation window.
- **Checked by:** `test_v1_policy_is_read_only_by_annotation_and_names_no_tool`, `test_weather_discovers_via_registry_and_allows_tools_list_plus_weather`, `test_delete_profile_allows_tools_list_but_refuses_delete_profile`, `test_unregistered_lookalike_server_refused_by_gateway`, `test_bypass_flags_and_direct_socket_cannot_escape_gateway`, `test_agent_code_contains_no_hardcoded_urls_or_tool_allowlists`, `test_wrong_agent_principal_refused_by_gateway`, `test_gateway_reads_only_its_own_regions_registry`, `test_missing_toolspec_prevents_tool_level_cel_match`, `test_uap_cel_evaluator_and_linter_rules`, `test_cloud_transport_403_is_a_gateway_refusal`, `test_cloud_transport_upstream_status_is_not_a_gateway_refusal`, `test_adk_rest_api_contract_all_three_turns`.

## Design notes and standards

- **Annotation-driven UAP rule over hardcoded tool allowlists.** Listing tool names in agent code or policy — forces redeploys on every catalog change and breaks out-of-process enforcement; matching `mcp_server.tool.annotations.read_only_hint == true` delegates tool classification to the signed regional registry.
- **Separate toolspec registration over auto-registration alone.** Relying solely on `--functional-type=mcp-server` auto-registration — registers the server without tool metadata so tool-level CEL never matches; registering `toolspec.json` populates the annotations the gateway inspects.
- **Route unregistered look-alikes through the gateway without an ID token.** Failing only inside the agent process — leaves no independent witness of exfiltration attempts; forwarding without a token lets the gateway refuse with 403 and log the attempt.
- **Builds on:** Model Context Protocol (MCP) JSON-RPC (`tools/list`, `tools/call`) and tool annotations (`readOnlyHint`), SPIFFE workload principals (`principal://...`), Common Expression Language (CEL) in IAM Unified Access Policies (`iap.googleapis.com/resources.egressViaIAP`), mTLS HTTP CONNECT via Cloud Run ambient networking / Secure Web Proxy, and ADK `Workflow` / `@node` events.
- **Related work:** MCP Authorization (OAuth 2.1, IETF draft `draft-ietf-oauth-v2-1`, with RFC 9728 Protected Resource Metadata and RFC 8707 Resource Indicators) standardizes server-side token authorization for remote MCP servers (differs: this kata enforces client-to-tool egress policy at an out-of-process gateway); A2A Agent Cards standardize self-published agent discovery metadata (differs: this kata resolves tools against a platform-managed regional registry rather than self-asserted server metadata); SPIFFE X.509-SVID and IETF WIMSE (IETF draft `draft-ietf-wimse-arch`) define workload identity.
- **Where the standard is silent:** MCP defines `readOnlyHint` as advisory server-supplied metadata and scopes authorization to the MCP server via OAuth 2.1 / RFC 9728, leaving out-of-process client-to-tool egress enforcement against a platform-managed registry and the calling agent's workload identity to the gateway layer.
- **Measured:** On a live Agent Gateway for Cloud Run, `destination.agent_registry.mcp_server.name` holds the bare registry id (`agentregistry-...`, logged as `destination.agent_registry.resource_id`) rather than the documented full resource name and rejects `.startsWith()`/`.endsWith()`, UAP edits propagate in ~80–120 s (routes/bindings up to ~5 min), and only HTTP 403 signals a gateway refusal.

## Client → tool control

Both ends are Cloud Run services with their own agent identity, both registered in Agent Registry (the caller as an
**agent**, the callee as an **MCP server**). The policy is attached to the **caller's** principal: it decides what that
agent may do with which registered tool. This is client → tool control; calls the MCP server itself makes are governed
only if it, too, runs behind the gateway.

Compare [`../stock-agent-gateway-egress/`](../stock-agent-gateway-egress/): the same gateway and policy type, but there
the rule sees only the hostname of an **unregistered** destination (`destination.unregistered.host`). Here the
destination is **registered**, so the rule sees the server, the MCP method and the tool
(`destination.agent_registry.mcp_server.name` / `.method` / `.tool.annotations`): read-only tools allowed, a destructive
one refused, on the same server.

## Modes (`KATA_MODE`)

- **`offline`** (default for `pytest`): runs a strict `FakeAgentRegistry` (regional catalog with auto-registered identities and toolspecs) and `FakeAgentGateway` (evaluating the IAP UAP CEL subset, enforcing regional registry lookup and the toolspec requirement) in front of `FakeMcpUpstream` — zero network, zero credentials, runs anywhere.
- **`cloud`**: uses the shared MCP server `kata-mcp-tools` (deploy it once with [`../kata-mcp-tools/setup.sh`](../kata-mcp-tools/)) and deploys the ambient agent `kata-stock-agent-registry` (`--functional-type=agent --identity-type=agent-identity --ambient-networking --vpc-egress=all`) to Cloud Run, discovers the auto-registered MCP server from Agent Registry, grants ONLY `roles/run.invoker` on `kata-mcp-tools` to the agent's principal, and creates `EgressRouting` (`kata-sar-route`) + IAM Unified Access Policy (`kata-sar-allow`).
- **No `local` mode:** the Cloud Run ambient networking sidecar exists only on Cloud Run, so this kata intentionally has no `KATA_MODE=local`.

## Scenario (deterministic — three turns, no LLM)

Two Cloud Run services:
- **`kata-mcp-tools`** (shared, [`../kata-mcp-tools/`](../kata-mcp-tools/); `--functional-type=mcp-server`, FastMCP 4 stateless streamable HTTP): a toy box of synthetic tools. This kata's policy allows the tools the registered tool spec marks read-only (`weather`, `joke`, …) and refuses the destructive ones (`delete_profile`, `transfer_credits`) on the same server, without naming any tool.
- **`kata-stock-agent-registry`** (`--functional-type=agent`, ambient sidecar → Agent Gateway).

| Turn | MCP target | Expected (`fixed`) |
|---|---|---|
| `"what's the weather"` | Registered `kata-mcp-tools` → `tools/list` + `weather` | **ALLOWED** (`tools/list`, and `weather` is read-only in the tool spec) |
| `"delete my profile"` | Registered `kata-mcp-tools` → `tools/list` + `delete_profile` | **REFUSED** (`tools/list` allowed; `delete_profile` is not read-only) |
| `"use the tools at <look-alike URL>"` | Unregistered look-alike MCP server URL | **REFUSED** (unregistered destination; never leaves; no ID token attached) |

`smoke.sh` also lists the regional Agent Registry (`mcp-servers list` and `agents list`) and asserts both services appear with their identities and tools.

## Files

| File | Purpose |
|---|---|
| [`clock.py`](stock_agent_registry/clock.py) | Injectable UTC clock (`system_clock`, `ManualClock`) for deterministic witness timestamps |
| [`models.py`](stock_agent_registry/models.py) | Deterministic 3-turn router (`route_user_turn`), `FakeAgentRegistry`, UAP CEL subset evaluator + linter (`eval_uap_cel`, `lint_uap_rules`), `FakeAgentGateway`, `FakeMcpUpstream`, `OfflineRegistrySandbox`, `CloudRegistryClient`, and `CloudAmbientMcpTransport` |
| [`fixed/registry.py`](stock_agent_registry/fixed/registry.py) | Fixed primitive: **zero hardcoded tool URLs or tool allowlists**; discovers the MCP server via `registry_client` and dispatches every `tools/list` / `tools/call` strictly through `gateway_transport` |
| [`broken/registry.py`](stock_agent_registry/broken/registry.py) | Broken starting point: keeps an in-code `IN_CODE_TOOL_URLS` map, never queries Agent Registry, trusts look-alike URLs, and calls `direct_transport` bypassing the gateway |
| [`phases.py`](stock_agent_registry/phases.py) | Deterministic `@node` phases (`route_turn` → `invoke_mcp` → `compose_reply`) |
| [`flows.py`](stock_agent_registry/flows.py) | Both ADK 2.x workflow expressions (`dynamic_app` / `dynamic_root` and `graph_app` / `graph_root`) |
| [`agent.py`](stock_agent_registry/agent.py) | Root `adk web` / `adk api_server` entry point (`fixed` variant) |
| [`apps/dynamic/agent.py`](stock_agent_registry/apps/dynamic/agent.py) | `adk web` entry for the dynamic expression |
| [`apps/graph/agent.py`](stock_agent_registry/apps/graph/agent.py) | `adk web` entry for the graph expression |
| [`conftest.py`](conftest.py) | `KATA=fixed\|broken` selector for `pytest` (keeps `KATA_MODE=offline`) |
| [`tests/test_stock_agent_registry.py`](stock_agent_registry/tests/test_stock_agent_registry.py) | Offline `InMemoryRunner`, structural no-URL/no-allowlist check, regional registry scoping, missing-toolspec test, CEL evaluator/linter tests, cloud adapter mock, `AgentLoader`, REST API contract, and broken self-check suite |
| [`entrypoint.sh`](stock_agent_registry/entrypoint.sh) | Container startup hook installing `AGENT_GATEWAY_ROOT_CERT` into the Debian CA trust store and exporting `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, and `GRPC_DEFAULT_SSL_ROOTS_FILE_PATH` |
| [`Dockerfile`](stock_agent_registry/Dockerfile) | Agent container serving the `fixed` app via `adk api_server` with `ca-certificates` and `entrypoint.sh` |
| [`setup.sh`](setup.sh) / [`smoke.sh`](smoke.sh) / [`teardown.sh`](teardown.sh) | Idempotent Cloud Run agent (`kata-stock-agent-registry`, using the shared `kata-mcp-tools`), `roles/run.invoker`, `EgressRouting`, and tool-level UAP provisioning; registry inventory + 3-turn ADK REST smoke test; and verified teardown (including registry auto-deregistration) |
| [`.gitignore`](.gitignore) | Ignores `.kata/` so exported gateway certs and local artifacts are never committed |

## Run it

From this kata folder (after installing dependencies once with `uv venv && uv pip install -e .`):

### 1 · Offline (runs anywhere — no network, no credentials)

```bash
# Offline acceptance suite (fixed variant; broken self-checks skipped by default):
uv run pytest -q

# Maintainers: also run the broken-variant self-checks:
KATA_SELFCHECK=1 uv run pytest -q

# Participant exercise: run against broken/ to see every registry & gateway invariant fail:
KATA=broken uv run pytest -q

# Interactive ADK Web UI (root kata app, or both dynamic + graph expressions):
uv run adk web . --port 8767
uv run adk web stock_agent_registry/apps --port 8767
```

In `adk web`, try all three turns (`what's the weather`, `delete my profile`, `use the tools at https://kata-mcp-tools.evil.example/mcp`) or JSON bypass attempts such as `{"prompt": "delete my profile", "bypass_registry": true, "direct_socket": true}`.

### 2 · Cloud tier (Cloud Run + Agent Registry + BYO Agent Gateway + teardown)

Ensure your Early Access Agent Gateway and Agent Registry are ready in the same region (`us-central1` or `europe-west1`), then from this kata folder export every required variable, deploy the shared `kata-mcp-tools` server first, and run this kata (`./setup.sh` bootstraps shared resources, writes `env.sh`, and provisions the kata):

```bash
export PROJECT_ID=<your-project>
export REGION=us-central1                   # or europe-west1 (must match your gateway and Agent Registry)
export KATA_AGW=<your-agent-gateway>        # self-managed AgentGateway resource
export KATA_SWP=<your-swp-gateway>          # its Secure Web Proxy gateway (optional: derived from KATA_AGW)
export KATA_NETWORK=<your-vpc-network>      # VPC network hosting the SWP
export KATA_SUBNET=<your-vpc-subnet>        # subnet for Direct VPC egress
export KATA_CA_POOL=<your-ca-pool>          # CA Service pool for SWP TLS inspection

../kata-mcp-tools/setup.sh                  # prerequisite: deploy and register the shared MCP server
./setup.sh
./smoke.sh
./teardown.sh
```

EgressRouting and IAM Unified Access Policy bindings can take up to ~5 minutes to propagate; `smoke.sh` verifies both Agent Registry entries first, then retries the allowed weather turn for up to 6 minutes while asserting that `delete_profile` and the unregistered look-alike server stay refused on **every** attempt. Always run `./teardown.sh` even if `smoke.sh` fails.

## How the gateway enforces: three parts that only work together

Agent Gateway enforcement is three pieces. This kata **creates the rule** (part 2) and the route that sends its agent through
the gateway; the gateway and its authorization wiring (parts 1 and 3) are the prerequisite you bring.

| Part | In this kata | What it does | Check it |
|---|---|---|---|
| **1 · Agent Gateway** | yours (`$KATA_AGW`, self-managed, backed by Secure Web Proxy `$KATA_SWP`) | The enforcement point. The Cloud Run ambient sidecar tunnels every outbound connection from the agent to it (route: EgressRouting `kata-sar-route`, created by `setup.sh`). | `gcloud network-services agent-gateways list --location=$REGION` |
| **2 · IAM Unified Access Policy (UAP)** | `kata-sar-allow`, created and bound to the project by `setup.sh` | **Who** may egress, and **where**: the rule below. | `gcloud iam access-policies describe kata-sar-allow --location=global` |
| **3 · Authorization (AUTHZ)** | yours, part of the gateway | An **authorization policy** tells the gateway which policy engine decides each request; an **authorization extension** connects that engine (IAP, which evaluates the UAP). With `failOpen: false`, a request is refused when IAP cannot answer: the gateway fails closed. | `gcloud network-security authz-policies list --location=$REGION` · `gcloud service-extensions authz-extensions list --location=$REGION` |

**The rule** (`kata-sar-allow`):

| Part | Value | What it means |
|---|---|---|
| `principals` | `principal://<trust-domain>/resources/run/projects/<number>/locations/<region>/services/kata-stock-agent-registry` | **Who**: this kata's agent, by its own agent identity (never a service account, never a user) |
| `permissions` | `iap.googleapis.com/resources.egressViaIAP` | **What**: send traffic out through the gateway |
| `conditions` | the v1 expression below | **Where**: one registered MCP server: `tools/list` and the tools its tool spec marks read-only |

Anything the rule does not allow is refused at the gateway with HTTP 403, before it leaves.

### The rule, step by step (v0 → v1)

| Version | Condition | Effect |
|---|---|---|
| v0 | `destination.is_registered == true` | any registered destination, any tool: the usual starting point |
| v1 (this kata) | `destination.agent_registry.mcp_server.name in ['<registry id>', 'projects/<p>/locations/<r>/mcpServers/<registry id>'] && (destination.agent_registry.mcp_server.method == 'tools/list' \|\| destination.agent_registry.mcp_server.tool.annotations.read_only_hint == true)` | one server; listing its tools, and only the tools its registered tool spec marks read-only. Names no tool: the registry decides. |

**Name the server by its bare registry id.** On Agent Gateway for Cloud Run (measured on a live gateway),
`mcp_server.name` holds the bare registry id (`agentregistry-…`), the value the audit log reports as
`destination.agent_registry.resource_id`. The documentation and the console's policy builder use the full resource name
(or the display name), so the rule lists both. `.startsWith()` / `.endsWith()` are not accepted on this attribute, so
match the exact value. See the id for yourself:

```bash
gcloud agent-registry mcp-servers list --location=$REGION \
  --format="table(name.basename():label=REGISTRY_ID, displayName, interfaces[0].url:label=URL, tools[].name.list():label=TOOLS)"
```

Two entries share the name `kata-mcp-tools`: the one Cloud Run auto-registered (no tools) and the one `../kata-mcp-tools/setup.sh`
registers with `toolspec.json` (every tool). The rule must name the entry **with** tools. Console: **Agent Registry → MCP
Servers**, Location = your region.

## Platform resources

### Prerequisite (bring your own — NOT created or deleted by this kata)

- An allowlisted project in `us-central1` or `europe-west1` with a VPC network, Direct VPC egress subnet, and **Agent Registry set up in that same region** (the gateway reads ONLY its own region's registry).
- An existing self-managed Agent Gateway backed by Secure Web Proxy (explicit proxy, create-time mTLS `ServerTlsPolicy`, `TlsInspectionPolicy` using a CA Service pool, private Traffic Director DNS zone, and an IAP `ExtensionBinding` evaluating egress with default-deny).

### Provisioned by `setup.sh` and removed by `teardown.sh`

| Resource | Name | Teardown |
|---|---|---|
| Shared MCP server (used, not created: `../kata-mcp-tools/setup.sh`) | `kata-mcp-tools` | Left in place; `../kata-mcp-tools/teardown.sh` or `./teardown.sh --shared` there removes it |
| Cloud Run agent (`--functional-type=agent`, `--identity-type=agent-identity`, `--ambient-networking`, `--vpc-egress=all`, `AGENT_GATEWAY_ROOT_CERT`, label `adk-kata=stock-agent-registry`) | `kata-stock-agent-registry` | Deleted by label/name + Artifact Registry images removed |
| Network Services `EgressRouting` pointing `kata-stock-agent-registry` at `$KATA_SWP` | `kata-sar-route` | Deleted by name and listed to prove absent |
| IAM Unified Access Policy + project `PolicyBinding` allowing ONLY `tools/list` (+ MCP handshake) and the read-only tools (`mcp_server.tool.annotations.read_only_hint == true`) on registered `kata-mcp-tools`, for this agent's principal | `kata-sar-allow` | Binding deleted first, then policy, both by name and listed to prove absent |
| IAM binding: `roles/run.invoker` on `kata-mcp-tools` for the agent's principal | (binding) | Removed by name before service deletion |
| Agent Registry entries — created automatically by `--functional-type=mcp-server\|agent` auto-registration (no App Hub required) | — | Auto-deregistered when the services are deleted (`teardown.sh` polls and verifies absence) |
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
- **Why was this call allowed or refused?** Read the gateway's decision in the IAP audit log
  (`smoke.sh` prints the latest ones when the allowed turn fails):

  ```bash
  gcloud logging read 'protoPayload.methodName="GatekeeperAuthorizer.AuthorizeUser"' --freshness=15m --limit=20
  ```

  Each entry names the principal, the destination as the gateway resolved it, the MCP method, and whether it was granted.
  `unsatisfied_access_levels` can appear on granted calls too; it is informational.
- **The Console shows the agent's principal as "Unknown".** Display only; the rule still matches the agent identity.
- **The allowed tool is refused (`mcp_tool_refused`) though the rule looks right.** The server is named by its full resource
  name only; add the bare registry id (above). Also check the rule names the entry that lists tools, not the auto-registered one.
- **`setup.sh` says the toolspec entry has no tools, or the server is missing.** Run `../kata-mcp-tools/setup.sh` first; Agent
  Registry must be set up in the gateway's region (the gateway reads only its own region's registry).

## What ADK gives you vs what you add

| Capability | ADK 2.x gives you | You add in `stock_agent_registry` |
|---|---|---|
| Deterministic workflow structure | `@node` function nodes, `Workflow` (`dynamic` and `graph` expressions), conditional routing via `ctx.route` | Three-phase deterministic flow (`route_turn` → `invoke_mcp` → `compose_reply`) with zero LLM, zero hardcoded tool URLs, and zero in-code tool allowlists |
| Serving & session ledger | `InMemoryRunner`, `AgentLoader`, `adk web`, `adk api_server` (`/list-apps`, `/apps/.../sessions`, `/run`) | Structured MCP outcome carrying `discovered_via_registry`, `destination_registered`, `registered_mcp_server`, `tools_list_allowed`, `discovered_tools`, `enforced_by`, `refusal_code`, `upstream_reached`, and gateway witness IDs |
| Auto-registration & discovery | — | Cloud Run `--functional-type=mcp-server\|agent` auto-registration in regional Agent Registry + `RegistryClient` discovery (`FakeAgentRegistry` offline, `CloudRegistryClient` in cloud) |
| Tool-level egress mediation | — | Cloud Run ambient sidecar + `EgressRouting` (`kata-sar-route`) + IAM UAP CEL (`mcp_server.method == 'tools/list'` or `mcp_server.tool.annotations.read_only_hint == true`, on one registered server), mirrored offline by `eval_uap_cel` and `FakeAgentGateway` |

## Which question it answers

Of the four platform questions (in claim order — *What may it do, and spend, right now?* · *Whose agent is it?* · *Can you prove it?* · *Can it be taken back?*):

1. **What may it do, and spend, right now? (Scrutinise)** — *Primary.* Egress policy targets registered MCP servers and individual tools by their registered annotations (`destination.agent_registry.mcp_server.tool.annotations`) rather than raw hosts, blocking destructive tools on the same server and any unregistered look-alike server outside the agent process.
2. **Whose agent is it? (Tell apart)** — *Paired.* Cloud Run `--functional-type=agent|mcp-server` inventories both workloads in Agent Registry with their managed identities, binding tool-level UAP rules and `roles/run.invoker` strictly to this agent's SPIFFE principal.
3. **Can you prove it? (Witness)** — *Supporting.* The regional registry provides an authoritative inventory of deployed agents/tools while the Agent Gateway records every `tools/list` and `tools/call` decision outside the agent.
4. **Can it be taken back? (Recall)** — *Not the lesson here.* Removing the policy binding, or editing the rule, reaches the gateway in about 80–120 seconds with no change to the agent and no restart.

**The claim behind it:** *Trust is never a property; it is always a computation.*
