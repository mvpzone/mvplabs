# `kata-mcp-tools` — instructions for a coding agent

Not a kata: the shared MCP server the platform katas point at (e.g. `../stock-agent-registry/`). Work only inside this folder.

## Verify

```bash
uv venv && uv pip install -e .
uv run pytest -q          # 14 passed: toolspec.json in sync with server.py and under 10 KB, redaction, env allowlist, status_code
```

## Rules

1. After changing a tool in `kata_mcp_tools/server.py`, regenerate the registry tool spec: `uv run python kata_mcp_tools/gen_toolspec.py`
   (a test fails if `toolspec.json` is stale).
2. Keep every tool deterministic and offline: nothing real is read or changed; no tool calls out to the internet.
3. Cloud tier: `PROJECT_ID=<your-project> ./setup.sh`, then `./teardown.sh` when done. A kata that uses the server never deploys
   or deletes it; it only grants and removes its own `roles/run.invoker` on it.
