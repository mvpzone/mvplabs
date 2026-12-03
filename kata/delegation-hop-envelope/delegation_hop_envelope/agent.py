"""Root ``adk web`` / ``adk api_server`` entry point for ``delegation_hop_envelope`` (fixed variant)."""

from __future__ import annotations

from .flows import build_graph_app

app = build_graph_app(app_name="delegation_hop_envelope", variant="fixed")
root_agent = app.root_agent
