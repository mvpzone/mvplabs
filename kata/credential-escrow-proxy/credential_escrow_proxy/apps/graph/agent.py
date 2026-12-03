"""``adk web`` / ``adk api_server`` entry — the graph expression."""

from __future__ import annotations

from pathlib import Path
import sys

_CHASSIS_ROOT = str(Path(__file__).resolve().parents[3])
if sys.path[:1] != [_CHASSIS_ROOT]:
    sys.path.insert(0, _CHASSIS_ROOT)

from credential_escrow_proxy.flows import graph_app  # noqa: E402

app = graph_app
root_agent = graph_app.root_agent
