# Katas

Small, single-lesson exercises: one bug, one fix, one test, 10–20 minutes. Each folder has the broken and the fixed
code side by side.

| Group | What you need | Katas |
|---|---|---|
| [Testing basics](#testing-basics--start-here) | Python only | 3 |
| [ADK katas](#adk-katas--four-questions-for-every-agent) | Python 3.13 + `uv`; offline, no LLM, no credentials | 6 |
| [Platform katas](#platform-katas--the-managed-half-of-the-control) | offline tests anywhere; a Google Cloud project for `local` / `cloud` | 5 + a shared MCP server |

## Testing basics — start here

Each has a walkthrough on [devnull.fyi/labs](https://devnull.fyi/labs/).

| Kata | Lesson | Walkthrough |
|---|---|---|
| [strict-mocks](strict-mocks/) | A mock that answers anything proves only that your code asked | [15 min](https://devnull.fyi/labs/your-mock-answers-methods-the-sdk-doesnt-have/) |
| [hermetic-suite](hermetic-suite/) | Block outbound DNS and sockets, attribute violations to the owning test, and catch env leaks | [20 min](https://devnull.fyi/labs/make-the-suite-hermetic/) |
| [decision-router](decision-router/) | A model that must choose will always choose: act only above a confidence threshold, otherwise fall back | [15 min](https://devnull.fyi/labs/a-router-that-always-answers-will-misroute/) |

## Prerequisites for the ADK and platform katas

### Python

- Python **3.13** and [`uv`](https://docs.astral.sh/uv/); each kata installs its own dependencies (`uv venv && uv pip install -e .`).

### Cloud tier: the `gcloud` CLI

- Validated with **Google Cloud SDK 594.0.1** (components `alpha` and `beta` at 2026.11.21). Use that version or newer;
  older SDKs are untested and may lack `agent-registry`, `iam access-policies` or `--identity-type=agent-identity`.
- Install the preview components: `gcloud components install alpha beta` (the platform katas call
  `gcloud alpha network-services egress-routings`, `gcloud beta run deploy` and `gcloud beta network-services agent-gateways`).
- Signed in (`gcloud auth login`) to a project you may create resources in.

### Your coding agent (agy or Claude Code)

Recommended, never required by the tests.

- **ADK skills** (`google-agents-cli`: ADK code patterns, deploy, eval): follow the
  [agents-cli getting-started guide](https://google.github.io/agents-cli/guide/getting-started/) for your coding agent:
  `uvx google-agents-cli setup` installs the CLI and the skills for the agents it detects; `npx skills add google/agents-cli`
  installs the skills only. Needs `uv`; Node.js recommended.
- **Google developer documentation**: the `google-cloud-developer` plugin (Developer Knowledge MCP server + `gcloud` guardrail
  skills) lets the agent look up current Cloud Run, Agent Gateway and Agent Registry docs instead of guessing. Install it for
  your harness (agy, Claude Code, Codex) from the plugin table in [github.com/google/skills](https://github.com/google/skills#plugins)
  (plugin path `plugins/cloud/google-cloud-developer`).
  It needs a Developer Knowledge API key, exported as `DEVELOPERKNOWLEDGE_API_KEY`
  ([quickstart](https://developers.google.com/knowledge/quickstart)).

## ADK katas — four questions for every agent

Every agent runtime has to answer four questions: what may it do right now, whose agent is it, can you prove it, and can it be taken back. Each kata below is one self-contained ADK 2.x app with a `broken/` starting point and a `fixed/` reference implementation, both workflow expressions (`dynamic` and `graph`), deterministic offline tests with no LLM or credentials, and an optional Google Cloud tier that deploys and tears down cleanly.

| Kata | Question | Lesson |
|---|---|---|
| [lethal-trifecta-trigger](lethal-trifecta-trigger/) | What may it do? | Permitted tools become an exfiltration path in order: track untrusted read, private read, egress, and hold before the egress runs. |
| [delegation-hop-envelope](delegation-hop-envelope/) | Whose agent is it? | The user's token stops at the front door; each hop gets a fresh, request-bound, single-callee pass that only narrows. |
| [witness-receipt-and-completeness](witness-receipt-and-completeness/) | Can you prove it? | Sign every receipt, chain it, and check the count against an independent counter so a missing record fails closed. |
| [decoy-hold-and-lift](decoy-hold-and-lift/) | Can it be taken back? | Freeze a tripped session read-only without wiping its history; only an independent reviewer with fresher evidence may lift it. |
| [credential-escrow-proxy](credential-escrow-proxy/) | What may it hold? (credentials) | The agent never holds the key: a sidecar injects it only for allowed hosts, after a live revocation check. |
| [verdict-lattice-join](verdict-lattice-join/) | What may it do? | Combine independent inspectors, hops and safety facets by join on a partial order — never an average or a ladder; the rules are machine-checked in [`../proofs/`](../proofs/). |

What every kata runs on, and the managed platform around them: [`BOM.md`](BOM.md).

## Platform katas — the managed half of the control

These teach the half of a control that lives *outside* the app, on managed Google Cloud services. Each runs offline (`KATA_MODE=offline`, the tests: no cloud, no credentials) plus `local` (your laptop calling the real service) and/or `cloud`. Every resource is named `kata-*`, secrets stay in a gitignored `.kata/`, and teardown deletes by name and verifies.

| Kata | Primitive | Lesson | Runs |
|---|---|---|---|
| [delegated-query](delegated-query/) | Read as the asker (two locks) | Exchange the user's token at STS for a federated user token, bind the asker as a parameter, and let warehouse row-level security hold even when the SQL filter is dropped. | local · cloud |
| [stock-agent-identity](stock-agent-identity/) | Agent workload identity | The agent gets its own verifiable identity (an X.509 SPIFFE SVID exchanged at mTLS STS): never the user's bearer token, never a downloaded key. | local · cloud |
| [stock-auth-manager-escrow](stock-auth-manager-escrow/) | Managed credential escrow | The Maps key lives in Agent Identity Auth Manager; the tool code never changes, custody is one setting, and revoking one grant cuts the agent off. | local · cloud |
| [stock-agent-gateway-egress](stock-agent-gateway-egress/) | Out-of-process egress mediation | The Cloud Run ambient sidecar tunnels every outbound call to the Agent Gateway; allowed hosts pass, the rest are refused before they leave. | cloud (**early access**) |
| [stock-agent-registry](stock-agent-registry/) | Registered tools, tool-level policy | MCP servers auto-register on deploy; the gateway allows the tools the registry toolspec marks read-only (e.g. `weather`), refuses `delete_profile` on the same server, and refuses unregistered look-alikes. | cloud (**early access**) |

> [!IMPORTANT]
> **Early access.** The two gateway katas need **Agent Gateway for Cloud Run, a gated Limited Preview**:
> - a project on the allowlist (sign-up form linked from the Cloud Run "Agent Gateway" documentation), in `us-central1` or `europe-west1`;
> - an existing Agent Gateway backed by Secure Web Proxy in that region;
> - for `stock-agent-registry`, Agent Registry set up in the same region.
>
> They bring their own agent, route and policy, not the gateway. Their offline tests run anywhere.

### Shared MCP server

[`kata-mcp-tools`](kata-mcp-tools/) is one synthetic MCP server (toys like `joke`, `weather` and `prime`; httpbin-style debugging like `trace`, `env` and `status_code`; a few writes such as `delete_profile` for policies to refuse; resources `kata://whoami` and `kata://version`) that any kata needing an MCP destination uses instead of bringing its own. Deploy it before `stock-agent-registry`. It runs on your laptop too.
