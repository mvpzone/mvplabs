"""Select the active kata variant: ``KATA=fixed`` (default) or ``KATA=broken``."""

from __future__ import annotations

import os
from typing import Any

from .broken import ledger as broken_ledger
from .fixed import ledger as fixed_ledger

VALID_VARIANTS = ("broken", "fixed")


def resolve_variant(variant: str | None = None) -> str:
    """Resolve explicit ``variant`` or ``KATA`` environment variable (default ``fixed``)."""
    selected = (variant or os.environ.get("KATA", "fixed")).strip().lower()
    if selected not in VALID_VARIANTS:
        raise ValueError(f"KATA must be 'broken' or 'fixed', not {selected!r}")
    return selected


def load_ledger_module(variant: str | None = None) -> Any:
    """Return the selected ``ledger`` implementation module."""
    selected = resolve_variant(variant)
    return broken_ledger if selected == "broken" else fixed_ledger
