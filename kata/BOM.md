# Bill of materials — ADK katas

What the katas run on, and what the platform around them is built with. Technology names only: no project ids, hosts or
account names. Two halves, because some controls can live inside an agent and some cannot — an app could bypass any control
it hosts itself.

## 1 · The kata stack — what you need to run the katas

| Layer | Component | Notes |
|---|---|---|
| Runtime | Python 3.13 · [`uv`](https://docs.astral.sh/uv/) | one shared environment for every kata |
| Agent framework | `google-adk[gcp] >= 2.15.1, < 3` | workflows (dynamic + graph), `InMemoryRunner`, `adk web`, `adk api_server` |
| Crypto | `cryptography >= 44` | ES256 signing and verification for receipts, mandates, envelopes and manifests |
| Tests | `pytest >= 8` · `hypothesis >= 6` · `httpx >= 0.27` | offline tests; property tests; the ADK REST API in-process |
| Coding agent (optional) | any harness that reads `AGENTS.md` | the public ADK skills for coding agents help with ADK APIs; never required |
| Cloud tier (optional) | `gcloud` CLI · Cloud Run · Artifact Registry · Cloud Build | one image repo `kata`, one runtime service account `kata-run` with **no roles**; services deploy with `--no-allow-unauthenticated` |
| Shared MCP server (platform katas) | `fastmcp >= 4.2.3, < 5` · `mcp >= 2.3.0, < 3` | [`kata-mcp-tools/`](kata-mcp-tools/): a synthetic MCP server with a generated toolspec; a prerequisite, not a kata |
| Formal model (optional) | Lean 4 `v4.34.1` via `elan` (core only, no Mathlib) · TLA+ (`tla2tools.jar`, Java) | the machine-checked model in [`../proofs/`](../proofs/) behind [`verdict-lattice-join/`](verdict-lattice-join/): `lake build`, then `sh tla/check.sh` |

**Version policy.** Dependencies are declared as ranges in each kata's `pyproject.toml` and match the other
agent projects they came from, so a behavioural difference is never explainable as a version difference. No lockfile is
committed: a fresh checkout resolves the newest compatible versions, which is what a participant will meet. The Lean
toolchain is pinned exactly (`lean-toolchain`), because a proof must re-check byte for byte.

## 2 · The platform around the agents — controls that cannot live inside the app

The katas teach the in-process half of each control. This half runs as managed infrastructure around the agents, where the
agent cannot reach it.

| Control | Question | Why it is outside the app | Built with (Google Cloud) |
|---|---|---|---|
| Front-door identity admission (the user stops at hop one) | Whose agent? | needs an authenticating proxy and an identity provider | Identity-Aware Proxy · Cloud Run · identity provider |
| Per-service workload identity, distinct from the user | Whose agent? | needs one cloud identity per service and trace propagation | IAM service accounts · Cloud Run |
| Prompt and response content screening | What may it do? | a managed screen at the model boundary | Model Armor |
| Shared prompt-injection signal on tool output | What may it do? | a managed filter or hosted judge tuned on real traffic | Model Armor · a hosted judge model |
| Out-of-process egress gate with receipts | What may it do? / Can you prove it? | network mediation the app cannot route around | VPC egress · an external gateway proxy |
| Private cloud-API mediation | What may it do? | a sidecar intercepting private API traffic | Agent Gateway sidecar |
| Execution and content containment (`SA-5`) | What may it do? | OS / container isolation outside the agent process | an isolated sandbox container service |
| Build and workload provenance (built = deployed = running) | Can you prove it? | signed build attestations and admission control | Cloud Build · Artifact Registry · Binary Authorization |
| Second, independent witness per hop | Can you prove it? | the receiver's record comes from private network origin, not the sender | VPC ingress · gateway logs |
| Append-only witness ledgers, queried in plain language | Can you prove it? | an analytical store and a log sink the services cannot rewrite | BigQuery · Cloud Logging sinks · IAM separation |
| A trust banner with per-claim status, not a score | Can you prove it? | a frontend projection over platform events and runtime posture | web frontend · platform event store |
| Registered tool inventory and tool-level egress policy | What may it do? | the gateway resolves each destination against an inventory the agent cannot edit, down to one MCP tool | Agent Registry · Agent Gateway · IAP Unified Access Policy |

## 3 · Platform katas — the managed services each one uses

The five platform katas exercise real managed services in your own project, and remove everything they create
(`teardown.sh` lists by label or name and fails if anything remains).

| Kata | Managed services | What it creates (and removes) |
|---|---|---|
| [`delegated-query/`](delegated-query/) | Workload Identity Federation (OIDC provider) · BigQuery row access policies · Cloud Run | a pool + provider, a dataset with per-user row policies, two narrow IAM grants, one service |
| [`stock-agent-identity/`](stock-agent-identity/) | Workload Identity Federation (X.509 provider, SPIFFE ids) · Cloud Storage · Cloud Run | a pool + X.509 provider, one read-only bucket, one bucket-scoped binding, one service |
| [`stock-auth-manager-escrow/`](stock-auth-manager-escrow/) | Auth Manager (API-key provider) · IAM · Cloud Run | a key provider, a dedicated runtime account with an exact binding set, two services |
| [`stock-agent-gateway-egress/`](stock-agent-gateway-egress/) | Agent Gateway (self-managed, on Secure Web Proxy) · IAP Unified Access Policy · Cloud Run agent identity | one agent service, an egress route, one policy + binding — the gateway itself is yours |
| [`stock-agent-registry/`](stock-agent-registry/) | Agent Registry · Agent Gateway · IAP Unified Access Policy · Cloud Run (`--functional-type`) | one agent service, an egress route, one tool-level policy + binding, one invoker binding |

> [!IMPORTANT]
> Agent Gateway for Cloud Run is an early-access feature; the two gateway katas say what your project needs before you start.

## 4 · Standards

Each kata's README names, under **Design notes and standards**, the standards its code builds on (for example SPIFFE
X.509-SVIDs, OAuth / OIDC token exchange, MCP tool annotations, C2PA assertions, ES256 signatures) and where those standards
are silent — the gap the primitive fills. The verdict composition itself is specified by a machine-checked model: [`../proofs/`](../proofs/), written out in prose in [`FORMALIZATION.md`](../proofs/FORMALIZATION.md).
