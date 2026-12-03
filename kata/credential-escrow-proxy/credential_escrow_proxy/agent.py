"""Top-level ``adk web`` entry for ``credential_escrow_proxy``."""

from __future__ import annotations

from google.adk.apps import App

from .flows import build_dynamic_root

root_agent = build_dynamic_root()
app = App(name="credential_escrow_proxy", root_agent=root_agent)
