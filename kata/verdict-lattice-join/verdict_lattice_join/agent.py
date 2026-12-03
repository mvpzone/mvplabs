"""Top-level ADK app entry for ``adk web`` (from parent dir) and Cloud Run ``adk api_server``."""

from __future__ import annotations

from .flows import build_graph_runtime

_runtime = build_graph_runtime(app_name="verdict_lattice_join", variant="fixed")
app = _runtime.app
root_agent = _runtime.root_agent
