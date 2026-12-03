"""Top-level ``adk web`` entry for ``delegated_query``."""

from __future__ import annotations

from google.adk.apps import App

from .flows import build_dynamic_root

root_agent = build_dynamic_root()
app = App(name="delegated_query", root_agent=root_agent)
