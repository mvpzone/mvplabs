# `stock-agent-gateway-egress` — instructions for your coding agent

> **Early access.** Agent Gateway for Cloud Run is a gated Limited Preview: your project must be on the allowlist (sign-up form linked from the Cloud Run "Agent Gateway" documentation), in `us-central1` or `europe-west1`. You also need an existing Agent Gateway backed by Secure Web Proxy in that region (VPC, subnet for Direct VPC egress, CA pool) — this kata brings its **own** agent and rules, not the gateway. The offline mode runs anywhere.

## Build

No separate build step is needed locally. From this kata folder:

```bash
uv venv && uv pip install -e .
```

## Run

Run all commands from this kata folder:

```bash
# Interactive web UI (root kata app, or both dynamic + graph expressions):
uv run adk web . --port 8766
uv run adk web stock_agent_gateway_egress/apps --port 8766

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

Expected result on the `fixed` variant: **`36 passed, 12 skipped`** (covering all five turns under both `dynamic` and `graph` expressions, URL-injection and flag/direct-socket non-bypassability, structural absence of any in-code host allowlist, agent principal enforcement, cloud transport adapter unit checks, `AgentLoader` discovery, and the offline ADK REST API contract). Broken-variant self-checks are skipped by default; maintainers run `KATA_SELFCHECK=1 uv run pytest -q` (**`48 passed`**).

Expected result on the untouched `broken` variant (`KATA=broken uv run pytest -q`): **`27 failed, 9 passed, 12 skipped`** — every out-of-process egress invariant fails for the documented reason.

## The exercise

Start from `broken/egress.py` and run:

```bash
KATA=broken uv run pytest -q
```

Make every failing test pass by implementing the out-of-process egress primitive in `broken/egress.py` (never edit the tests):

1. Delete `IN_CODE_ALLOWLIST` and all host strings (`api.open-meteo.com`, `timeapi.io`, etc.) from `broken/egress.py` — egress policy must never live in agent code.
2. Remove the `bypass_allowlist`, `direct_socket`, and `direct_transport` escape hatches so the agent cannot route around the gateway.
3. Dispatch every `OutboundCallSpec` unconditionally through `gateway_transport.request(method=call.method, url=call.url, body=call.body)` and return the gateway's typed `EgressOutcome` (allowing permitted hosts and surfacing gateway refusals with their witness metadata).

When your implementation in `broken/egress.py` is complete, `KATA=broken uv run pytest -q` will pass with zero failures (`36 passed, 12 skipped`).

## Cloud tier

From this kata folder, export your project and existing Early Access Agent Gateway coordinates before running `./setup.sh` (which bootstraps the shared resources, writes `env.sh`, and provisions the kata):

```bash
export PROJECT_ID=<your-project>
export REGION=us-central1                   # or europe-west1 (must match your gateway)
export KATA_AGW=<your-agent-gateway>
export KATA_SWP=<your-swp-gateway>          # optional; auto-derived from KATA_AGW if omitted
export KATA_NETWORK=<your-vpc-network>
export KATA_SUBNET=<your-vpc-subnet>
export KATA_CA_POOL=<your-ca-pool>

./setup.sh     # bootstraps shared resources + exports CA certs to .kata/, builds image, deploys Cloud Run kata-stock-agent-gateway-egress with ambient networking + agent-identity, creates EgressRouting kata-agw-route and UAP kata-agw-allow
./smoke.sh     # runs all 5 turns over the ADK REST API (retries allowed calls up to 6 min for propagation; asserts refused calls fail on every attempt)
./teardown.sh  # deletes policy binding, UAP, EgressRouting (by name), Cloud Run service (by label), images, and local .kata/, then verifies none remain
```

Always run `./teardown.sh` even if `smoke.sh` fails. Never commit `.kata/` (gitignored).
