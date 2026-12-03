"""Select which verdict join implementation tests run against: KATA=fixed (default) or KATA=broken."""

from __future__ import annotations

import os
from pathlib import Path
import sys

import pytest

HERE = Path(__file__).resolve().parent

variant = os.environ.get("KATA", "fixed").strip().lower()
if variant not in ("broken", "fixed"):
    raise SystemExit(f"KATA must be 'broken' or 'fixed', not {variant!r}")

os.environ["KATA"] = variant

# Ensure this directory's parent precedes any editable install on sys.path.
parent_str = str(HERE.parent)
if sys.path[:1] != [parent_str]:
    sys.path.insert(0, parent_str)

loaded = sys.modules.get("verdict_lattice_join")
if loaded is not None and getattr(loaded, "__file__", None):
    if Path(loaded.__file__).resolve().parent != HERE:
        for name in [
            k
            for k in sys.modules
            if k == "verdict_lattice_join" or k.startswith("verdict_lattice_join.")
        ]:
            del sys.modules[name]


@pytest.fixture(autouse=True)
def _reset_broken_relief_state() -> None:
    """Keep tests independent when running against the stateful broken relief counter."""
    broken_decide = sys.modules.get("verdict_lattice_join.broken.decide")
    if broken_decide is not None and hasattr(broken_decide, "reset_relief_state"):
        broken_decide.reset_relief_state()
