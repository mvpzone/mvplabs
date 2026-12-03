# `kata-mcp-tools`

**The shared MCP server for the platform katas**

Not a kata: a **prerequisite**. One small, synthetic MCP server that katas needing a real MCP destination point at,
so each kata brings its own agent and policy but not its own copy of a tool server.

Everything is deterministic and self-contained: nothing real is read or changed, and no tool calls out to the
internet. FastMCP 4 on the MCP 2.x SDK, stateless streamable HTTP (any instance answers any call).

## What it serves

**Toys** (read-only): `echo` · `time` · `joke` · `weather` · `prime` · `roll` (loaded dice: same spec, same roll) ·
`morse` · `roman` · `moon` · `get_profile`

**Writes** (synthetic; they describe the change and store nothing), the tools a policy should refuse or guard:
`update_profile` · `delete_profile` · `transfer_credits`

**Debugging** (httpbin-style):

| Tool | What it tells you |
|---|---|
| `trace` | the request as it arrived: method, URL, client address, headers. What did the gateway or platform add? |
| `headers` · `ip` · `user_agent` | the slices of `trace`, httpbin-named |
| `env` | where it runs: Cloud Run `K_*` variables, port, runtime versions, hostname (an allowlist, never the full environment) |
| `uuid` · `base64` | a fresh UUID4; base64 encode or decode |
| `status_code(code)` | the server answers the **whole HTTP request** with that status (e.g. 403, 503), to test how a client or gateway treats an upstream error |
| `fail(message)` | an MCP tool error (`isError: true` inside HTTP 200), the other half of error handling |
| `delay(seconds)` | waits up to 10 s, to test timeouts |

Credential header values (`authorization`, `x-serverless-authorization`, `cookie`, …) are always redacted.

**Resources**: `kata://whoami` (which instance answered: region, zone, service, revision, instance, caller; read
from the metadata server, so it says so when it is not on Google Cloud) · `kata://version` (server, MCP protocol,
library versions, revision) · `kata://jokes` · `kata://fortunes` · `profile://{user_id}`

**Prompt**: `explain_like_im_five(topic)`

## How a kata uses it

In [`stock-agent-registry`](../stock-agent-registry/) the gateway policy allows `tools/list` and every tool the toolspec marks read-only (e.g. `weather`) and refuses `delete_profile`, on this same server.

Deployed as Cloud Run service `kata-mcp-tools` with `--functional-type=mcp-server --no-allow-unauthenticated`
and `--identity-type=agent-identity` (label `adk-kata=shared`): it runs as its own system-managed agent identity, not a
service account, and Cloud Run auto-registers it and its tools in Agent Registry where Agent Registry is set up.
The identity type is immutable: to change it, run `./teardown.sh` and deploy again.

## Two Agent Registry entries, on purpose

1. **Auto-registered by Cloud Run** (`--functional-type=mcp-server`): carries the server's runtime identity, but
   **no tools**. The registry cannot crawl a private server.
2. **Regional entry `kata-mcp-tools`**, registered by `setup.sh` with [`toolspec.json`](kata_mcp_tools/toolspec.json): carries
   every tool, with `readOnlyHint` / `destructiveHint` annotations and an IAP policy hint (`transfer_credits` always
   needs a human). Agent Gateway tool-level policy (`destination.agent_registry.mcp_server.tool.*`) only sees
   tools that are in a registered tool spec, so a gateway kata points its policy at this entry.

## Deploy, run, remove

`toolspec.json` is generated from `server.py` (`python kata_mcp_tools/gen_toolspec.py` from this folder; stays under the registry's
10 KB limit) and a test fails if it goes stale.

```bash
PROJECT_ID=<your-project> ./setup.sh       # shared bootstrap (image repo `kata`, SA `kata-run`, env.sh) + build/deploy kata-mcp-tools (idempotent)
# ... run the katas that use it (e.g. ../stock-agent-registry/) ...
./teardown.sh                              # remove kata-mcp-tools and both registry entries (--shared also removes the shared repo + SA)
```

Run it on your laptop instead (no cloud needed):

```bash
uv venv && uv pip install -e .
uv run pytest -q                           # 14 offline tests: toolspec in sync, redaction, env allowlist, status_code
PORT=8080 uv run python kata_mcp_tools/server.py   # MCP endpoint at http://localhost:8080/mcp
```

A kata that uses it grants its own agent `roles/run.invoker` on `kata-mcp-tools` and removes only that grant on
teardown. It never deploys, changes or deletes the server.

There is no `__init__.py` in `kata_mcp_tools/` on purpose: `adk web .` lists only agent folders, and this is not one.
