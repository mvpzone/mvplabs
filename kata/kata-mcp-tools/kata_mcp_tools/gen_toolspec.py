#!/usr/bin/env python3
"""Generate ``toolspec.json`` (the Agent Registry tool spec for ``kata-mcp-tools``) from ``server.py``.

Why it exists: Agent Registry cannot crawl a PRIVATE MCP server, so the Cloud Run auto-registered entry has no tools,
and Agent Gateway tool-level policy (``destination.agent_registry.mcp_server.tool.name``) only sees tools that are in
a registered tool spec. ``setup.sh`` therefore also registers a regional entry carrying this spec.

The spec is the ``tools/list`` payload, trimmed to fit the registry's 10 KB limit: name, first docstring line,
input schema, annotations, plus IAP policy hints (``transfer_credits`` always needs a human).

    python kata_mcp_tools/gen_toolspec.py           # rewrite toolspec.json
    python kata_mcp_tools/gen_toolspec.py --check   # exit 1 if toolspec.json is stale (the test runs this)
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
SPEC = HERE / "toolspec.json"
LIMIT = 10 * 1024
POLICY_HINTS = {"transfer_credits": {"authorization": {"toolDisabled": False, "hitlMode": "HITL_MODE_ALWAYS"}}}


def _strip(schema: dict) -> dict:
    """Drop JSON-Schema noise the registry does not need (titles, additionalProperties)."""
    out = {k: v for k, v in schema.items() if k not in ("title", "additionalProperties")}
    if "properties" in out:
        out["properties"] = {k: {kk: vv for kk, vv in v.items() if kk != "title"} for k, v in out["properties"].items()}
    return out


async def build() -> str:
    spec = importlib.util.spec_from_file_location("kata_mcp_tools_server", HERE / "server.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    tools = []
    for t in await mod.mcp.list_tools():
        entry = {
            "name": t.name,
            "description": (t.description or "").strip().splitlines()[0],
            "inputSchema": _strip(t.parameters),
        }
        if t.annotations is not None:
            entry["annotations"] = t.annotations.model_dump(exclude_none=True, by_alias=True)
        if t.name in POLICY_HINTS:
            entry["_meta"] = {"com.googleapis.iap/PolicyHints": POLICY_HINTS[t.name]}
        tools.append(entry)
    text = json.dumps({"tools": tools}, separators=(",", ":"), sort_keys=True) + "\n"
    if len(text.encode()) > LIMIT:
        raise SystemExit(f"toolspec is {len(text.encode())} bytes > {LIMIT} (Agent Registry limit): trim descriptions")
    return text


def main() -> int:
    text = asyncio.run(build())
    if "--check" in sys.argv:
        if not SPEC.exists() or SPEC.read_text() != text:
            print("toolspec.json is stale: run python kata_mcp_tools/gen_toolspec.py", file=sys.stderr)
            return 1
        print(f"toolspec.json up to date ({len(text.encode())} bytes)")
        return 0
    SPEC.write_text(text)
    print(f"wrote {SPEC.name} ({len(text.encode())} bytes, {text.count('\"name\"')} tools)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
