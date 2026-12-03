# Bill of materials — ADK katas

What the katas run on, and what the platform around them is built with. Technology names only: no project ids, hosts or
account names. Two halves, because some controls can live inside an agent and some cannot — an app could bypass any control
it hosts itself.

## 1 · The kata stack — what you need to run the katas

| Layer | Component | Notes |
|---|---|---|
| Runtime | Python 3.13 · [`uv`](https://docs.astral.sh/uv/) | each kata installs its own environment (`uv venv && uv pip install -e .`) |
| Agent framework | `google-adk[gcp] >= 2.15.1, < 3` | workflows (dynamic + graph), `InMemoryRunner`, `adk web`, `adk api_server` |
| Crypto | `cryptography >= 44` | ES256 signing and verification for receipts, mandates, envelopes and manifests |
| Tests | `pytest >= 8` · `hypothesis >= 6` · `httpx >= 0.27` | offline tests; property tests; the ADK REST API in-process |
| Coding agent (optional) | any harness that reads `AGENTS.md` | the public ADK skills for coding agents help with ADK APIs; never required |
| Cloud tier (optional) | `gcloud` CLI · Cloud Run · Artifact Registry · Cloud Build | one image repo `kata`, one runtime service account `kata-run` with **no roles**; services deploy with `--no-allow-unauthenticated` |
| Shared MCP server (platform katas) | `fastmcp >= 4.2.3, < 5` · `mcp >= 2.3.0, < 3` | [`kata-mcp-tools/`](kata-mcp-tools/): a synthetic MCP server with a generated toolspec; a prerequisite, not a kata |
| Formal model (optional) | Lean 4 `v4.34.1` via `elan` (core only, no Mathlib) · TLA+ (`tla2tools.jar`, Java) | the machine-checked model in [`../proofs/`](../proofs/) behind [`verdict-lattice-join/`](verdict-lattice-join/): `lake build`, then `sh tla/check.sh` |

**Version policy.** Dependencies are declared as ranges in each kata's `pyproject.toml`, with versions pinned per kata
so a behavioural difference is never explainable as a version difference. No lockfile is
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
| Execution and content containment | What may it do? | OS / container isolation outside the agent process | an isolated sandbox container service |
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

The katas build on published standards and add only what those standards leave to the implementer. Each kata README records
both under **Design notes and standards**: the specifications its code relies on, and the point where they stop. The table
summarises that boundary.

| Standard | What it specifies | Related work | What this kata adds | Kata |
|---|---|---|---|---|
| OAuth 2.0 Token Exchange (RFC 8693) · OpenID Connect Core 1.0 | Federated token minting; `sub`, `azp`, and `act` claims | OAuth Identity Chaining (IETF draft) · Transaction Tokens (IETF draft) · RFC 8705 | STS actor-allowlist policy paired with warehouse `SESSION_USER()` RLS and token-free agent events | [`delegated-query/`](delegated-query/) |
| RFC 8693 `act` · DPoP (RFC 9449) · JWS/JWT (RFC 7515/7519) | Actor chains and HTTP method/URI proof-of-possession | Macaroons / Biscuit / UCAN · Transaction Tokens (IETF draft) · RFC 9396 / RFC 9421 | Side-effect-scoped `jti` replay rules, per-hop region-lease `observe`/`enforce` re-judgment, and cascading root-grant revocation across single-audience hop envelopes | [`delegation-hop-envelope/`](delegation-hop-envelope/) |
| SPIFFE X.509-SVID · RFC 8693 · mTLS token exchange | How a workload proves its own identity and exchanges it | RFC 8705 · SPIFFE Federation · IETF WIMSE (drafts) | Refusing forwarded user bearer tokens and static SA keys at the agent boundary; failing closed without falling back to caller credentials | [`stock-agent-identity/`](stock-agent-identity/) |
| MCP tool annotations (`readOnlyHint`) · SPIFFE · CEL | Advisory server-supplied tool hints; workload identity | MCP Authorization (OAuth 2.1 draft, RFC 9728) · A2A Agent Cards · IETF WIMSE (draft) | Out-of-process client-to-tool egress enforcement against a platform-managed registry and the calling agent's workload identity | [`stock-agent-registry/`](stock-agent-registry/) |
| HTTP `CONNECT` (RFC 9110 §9.3.6) · TLS · SPIFFE · CEL | Proxy tunnelling; workload identity; policy expressions | IETF WIMSE (drafts) · Envoy / Istio ambient egress | Zero in-code host allowlists, HTTP 403 gateway-vs-upstream refusal classification, and fail-closed host egress paired with an independent gateway witness log | [`stock-agent-gateway-egress/`](stock-agent-gateway-egress/) |
| HTTP Bearer authentication (RFC 6750) | Bearer token presentation on the wire | RFC 7009 / RFC 7662 · Envoy SDS / Vault Agent | Keeping raw API keys outside the agent behind a host-allowlisted loopback proxy that checks live revocation and scrubs echoed keys in upstream headers and errors | [`credential-escrow-proxy/`](credential-escrow-proxy/) |
| Managed key custody (Auth Manager) · IAM | Cloud-side key custody and IAM-gated retrieval | Vault Agent / Envoy SDS · RFC 7009 · OpenID CAEP 1.0 / SSF 1.0 | Pre-retrieval host allow-listing, loud refusal of non-escrowable credentials, fail-closed refresh on error, and scrubbing echoed keys from session state and events | [`stock-auth-manager-escrow/`](stock-auth-manager-escrow/) |
| ECDSA P-256 / ES256 (FIPS 186-5 / RFC 7518) · hash chains | Per-entry integrity and interior chain continuity | RFC 9162 (CT v2) · IETF SCITT (RFC 9943) · C2SP `tlog-checkpoint` | Cross-checking an independent gateway attempt counter to catch attempts omitted at the tail before registration (or truncated without a cosigned checkpoint) | [`witness-receipt-and-completeness/`](witness-receipt-and-completeness/) |
| ADK primitives | Single-turn workflow routing and event hooks | Information-flow control · Dual-LLM / CaMeL · MCP Authorization (OAuth 2.1 draft, RFC 9728) | Digest-pinned gate-seat sequence automaton across turns emitting `observe` notices or fail-closed `enforce` holds before outbound egress | [`lethal-trifecta-trigger/`](lethal-trifecta-trigger/) |
| ADK primitives | Workflow routing, `@node` phases, and `BasePlugin` hooks | OpenID SSF 1.0 / CAEP 1.0 · RFC 7009 | Digest-pinned gate-seat decoy/runaway rules, reopening watch threads, read-only quarantine preserving identity and history, and asymmetric lift requiring fresher evidence | [`decoy-hold-and-lift/`](decoy-hold-and-lift/) |
| ADK primitives · Lean 4 formal model | Deterministic workflow phases; machine-checked verdict composition | XACML 3.0 · Cedar / OPA · RFC 9470 · NIST SP 800-63-4 (AAL scored, IAL as floor) | Partial order joining incomparable demands (`STEP_UP ∥ CHALLENGE → BOTH`), upward-only compounding without masking, witness-capped `QUARANTINE`, and isolated policy review | [`verdict-lattice-join/`](verdict-lattice-join/) |

**The composition itself.** Where verdicts combine — across inspectors, delegation hops and safety facets — the rules are
specified by a machine-checked model: Lean 4 proofs, and a TLA+ model of the witness over time, in [`../proofs/`](../proofs/).
[`FORMALIZATION.md`](../proofs/FORMALIZATION.md) states the same rules in prose, each followed by the theorems that check it,
and says plainly what the model does not prove.
