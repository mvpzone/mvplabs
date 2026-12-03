"""Pick which detector implementation tests run against: KATA=fixed (default) or KATA=broken."""

from __future__ import annotations

import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent

variant = os.environ.get("KATA", "fixed")
if variant not in ("broken", "fixed"):
    raise SystemExit(f"KATA must be 'broken' or 'fixed', not {variant!r}")

os.environ["KATA"] = variant

# Ensure this directory's parent precedes any editable install on sys.path.
parent_str = str(HERE.parent)
if sys.path[:1] != [parent_str]:
    sys.path.insert(0, parent_str)

loaded = sys.modules.get("lethal_trifecta_trigger")
if loaded is not None and getattr(loaded, "__file__", None):
    if Path(loaded.__file__).resolve().parent != HERE:
        for name in [
            k
            for k in sys.modules
            if k == "lethal_trifecta_trigger" or k.startswith("lethal_trifecta_trigger.")
        ]:
            del sys.modules[name]
