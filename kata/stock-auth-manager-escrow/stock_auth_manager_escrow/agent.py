"""Root ``adk web`` / ``adk api_server`` entry point for ``stock_auth_manager_escrow`` (fixed variant)."""

from __future__ import annotations

from .flows import build_graph_app

app = build_graph_app(app_name="stock_auth_manager_escrow", variant="fixed")
root_agent = app.root_agent
