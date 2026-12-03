"""Offline checks for the shared ``kata-mcp-tools`` server (no network, no cloud)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import pathlib
import subprocess
import sys

import pytest
from fastmcp import Client

HERE = pathlib.Path(__file__).resolve().parent


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


server = _load("kata_mcp_tools_server", "server.py")


def _call(tool: str, args: dict | None = None):
    async def go():
        async with Client(server.mcp) as c:
            return await c.call_tool(tool, args or {}, raise_on_error=False)
    return asyncio.run(go())


def test_toolspec_is_in_sync_with_server():
    r = subprocess.run([sys.executable, str(HERE / "gen_toolspec.py"), "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    spec = json.loads((HERE / "toolspec.json").read_text())
    assert len((HERE / "toolspec.json").read_bytes()) <= 10 * 1024  # Agent Registry spec limit
    names = {t["name"] for t in spec["tools"]}
    assert {"weather", "delete_profile", "echo", "trace", "status_code"} <= names


def test_only_the_three_writes_are_not_read_only():
    spec = json.loads((HERE / "toolspec.json").read_text())
    writes = {t["name"] for t in spec["tools"] if not t["annotations"]["readOnlyHint"]}
    assert writes == {"update_profile", "delete_profile", "transfer_credits"}


def test_toys_are_deterministic():
    assert _call("weather", {"city": "Paris"}).content[0].text == _call("weather", {"city": "Paris"}).content[0].text
    assert json.loads(_call("prime", {"n": 91}).content[0].text)["factors"] == [7, 13]
    assert _call("roman", {"n": 2026}).content[0].text == "MMXXVI"
    assert _call("morse", {"text": "sos"}).content[0].text == "... --- ..."


def test_writes_change_nothing():
    assert "synthetic" in _call("delete_profile", {"user_id": "user-001"}).content[0].text
    assert json.loads(_call("get_profile", {"user_id": "user-001"}).content[0].text)["display_name"] == "Ada"


def test_env_reports_an_allowlist_only(monkeypatch):
    monkeypatch.setenv("KATA_SECRET_SHOULD_NOT_LEAK", "s3cr3t")
    monkeypatch.setenv("K_SERVICE", "kata-mcp-tools")
    out = json.loads(_call("env").content[0].text)
    assert set(out["env"]) <= set(server.ENV_ALLOWLIST)
    assert "s3cr3t" not in json.dumps(out)


def test_trace_redacts_credentials(monkeypatch):
    monkeypatch.setattr(server, "get_http_headers", lambda include_all=False: {
        "authorization": "Bearer abc", "x-serverless-authorization": "Bearer def", "x-kata": "hi"})
    shown = server._headers()
    assert shown["authorization"].startswith("<redacted") and shown["x-serverless-authorization"].startswith("<redacted")
    assert shown["x-kata"] == "hi"


@pytest.mark.parametrize(("code", "forced"), [(200, None), (204, 204), (403, 403), (503, 503), (999, None)])
def test_status_code_forces_the_http_status(code, forced):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "status_code", "arguments": {"code": code}}}).encode()
    assert server._forced_status(body) == forced


def test_other_calls_are_never_intercepted():
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "echo", "arguments": {"code": 503}}}).encode()
    assert server._forced_status(body) is None


def test_fail_is_an_mcp_tool_error():
    assert _call("fail").is_error


def test_resources():
    async def go():
        async with Client(server.mcp) as c:
            uris = {str(r.uri) for r in await c.list_resources()}
            version = json.loads((await c.read_resource("kata://version"))[0].text)
            return uris, version
    uris, version = asyncio.run(go())
    assert {"kata://whoami", "kata://version", "kata://jokes", "kata://fortunes"} <= uris
    assert version["server"] == "kata-mcp-tools" and version["version"] == server.VERSION
