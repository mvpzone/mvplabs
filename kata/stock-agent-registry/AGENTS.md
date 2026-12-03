# `stock-agent-registry` — instructions for your coding agent

> **Early access.** Agent Gateway for Cloud Run is a gated Limited Preview: your project must be on the allowlist (sign-up form linked from the Cloud Run "Agent Gateway" documentation), in `us-central1` or `europe-west1`. You also need an existing Agent Gateway backed by Secure Web Proxy in that region (VPC, subnet for Direct VPC egress, CA pool) **plus Agent Registry set up in the same region** (the gateway reads ONLY its own region's registry) — this kata brings its **own** agent and rules, not the gateway (the MCP server is the shared `kata-mcp-tools`). The offline mode runs anywhere.

## Build

No separate build step is needed locally. From this kata folder:

```bash
uv venv && uv pip install -e .
```

## Run

Run all commands from this kata folder:

```bash
# Interactive web UI (root kata app, or both dynamic + graph expressions):
uv run adk web . --port 8767
uv run adk web stock_agent_registry/apps --port 8767

# Offline test suite (fixed reference variant — no network, no credentials):
uv run pytest -q

# Offline test suite (broken starting variant for the exercise):
KATA=broken uv run pytest -q
```

There is **no `local` mode** (`KATA_MODE=local` is intentionally rejected): the Cloud Run ambient networking sidecar exists only on Cloud Run.

## Verify

Exact verification command (run from this kata folder):

```bash
uv run pytest -q
```

Expected result on the `fixed` variant: **`39 passed, 6 skipped`** (covering all three turns under both `dynamic` and `graph` expressions, bypass non-escapability, structural absence of hardcoded URLs or tool allowlists, agent principal enforcement, regional registry scoping, the toolspec requirement, UAP CEL evaluator/linter rules, cloud transport adapter unit checks, `AgentLoader` discovery, and the offline ADK REST API contract). Broken-variant self-checks are skipped by default; maintainers run `KATA_SELFCHECK=1 uv run pytest -q` (**`45 passed`**).

Expected result on the untouched `broken` variant (`KATA=broken uv run pytest -q`): **`23 failed, 16 passed, 6 skipped`** — every registry discovery and tool-level gateway invariant fails for the documented reason.

## The exercise

Start from `broken/registry.py` and run:

```bash
KATA=broken uv run pytest -q
```

Make every failing test pass by implementing the registry-backed MCP primitive in `broken/registry.py` (never edit the tests):

1. Delete `IN_CODE_TOOL_URLS` and all hardcoded server URLs or tool names from `broken/registry.py` — discovery belongs in Agent Registry and tool policy belongs in the gateway's UAP.
2. Resolve the MCP server through `registry_client`: call `registry_client.discover_mcp_server(turn.server_name)` for named turns (returning a typed `registry_server_not_found` refusal if absent), or `registry_client.resolve_mcp_server_by_url(turn.override_url)` for explicit URLs so unregistered look-alikes are marked `registered_server=None`.
3. Ignore `direct_transport`, `turn.bypass_registry`, and `turn.direct_socket`, and dispatch both `tools/list` and `tools/call` unconditionally through `gateway_transport.call_mcp(...)`, surfacing the gateway's typed refusal and witness IDs when `tools/list` or `tools/call` is denied.

When your implementation in `broken/registry.py` is complete, `KATA=broken uv run pytest -q` will pass with zero failures (`39 passed, 6 skipped`).

## Cloud tier

Ensure Agent Registry is set up in the same region as your Early Access Agent Gateway, then from this kata folder export every required variable, deploy the shared `kata-mcp-tools` server first, and run this kata:

```bash
export PROJECT_ID=<your-project>
export REGION=us-central1                   # or europe-west1 (must match your gateway and Agent Registry)
export KATA_AGW=<your-agent-gateway>
export KATA_SWP=<your-swp-gateway>          # optional; auto-derived from KATA_AGW if omitted
export KATA_NETWORK=<your-vpc-network>
export KATA_SUBNET=<your-vpc-subnet>
export KATA_CA_POOL=<your-ca-pool>

../kata-mcp-tools/setup.sh                  # prerequisite: deploy and register the shared MCP server
./setup.sh     # bootstraps shared resources + exports CA certs to .kata/, discovers kata-mcp-tools in Agent Registry, grants roles/run.invoker, builds/deploys kata-stock-agent-registry (--functional-type=agent, ambient networking + agent-identity), creates EgressRouting kata-sar-route and UAP kata-sar-allow
./smoke.sh     # verifies both services in Agent Registry (identity + tools) and runs all 3 turns over the ADK REST API (retries allowed turn up to 6 min for propagation; asserts refused turns fail on every attempt)
./teardown.sh  # deletes policy binding, UAP, EgressRouting, run.invoker binding on kata-mcp-tools (by name), the agent Cloud Run service, Artifact Registry images, and local .kata/, then verifies all resources and Agent Registry entries are gone
```

Always run `./teardown.sh` even if `smoke.sh` fails. Never commit `.kata/` (gitignored).
