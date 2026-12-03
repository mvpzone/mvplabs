"""Top-level ADK app entry for ``adk web .`` and ``adk api_server``."""

from __future__ import annotations

from .flows import build_graph_app

app, runtime = build_graph_app(app_name="witness_receipt_and_completeness")
root_agent = app.root_agent
