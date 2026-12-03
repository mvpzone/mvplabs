"""Root ``adk web`` / ``adk api_server`` entry point for ``stock_agent_gateway_egress`` (fixed)."""

from __future__ import annotations

from .flows import build_graph_app

app = build_graph_app(app_name="stock_agent_gateway_egress", variant="fixed")
root_agent = app.root_agent
