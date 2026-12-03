"""Root ``adk web`` / ``adk api_server`` entry point for ``stock_agent_registry`` (fixed)."""

from __future__ import annotations

from .flows import build_graph_app

app = build_graph_app(app_name="stock_agent_registry", variant="fixed")
root_agent = app.root_agent
