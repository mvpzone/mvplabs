"""Pick which delegation policy variant pytest runs against: KATA=fixed (default) or KATA=broken.

Offline pytest always pins ``KATA_MODE=offline`` so unit tests never make network calls.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent

variant = os.environ.get("KATA", "fixed")
if variant not in ("broken", "fixed"):
    raise SystemExit(f"KATA must be 'broken' or 'fixed', not {variant!r}")

os.environ["KATA"] = variant
os.environ.setdefault("KATA_MODE", "offline")

parent_str = str(HERE.parent)
if sys.path[:1] != [parent_str]:
    sys.path.insert(0, parent_str)

loaded = sys.modules.get("delegated_query")
if loaded is not None and getattr(loaded, "__file__", None):
    if Path(loaded.__file__).resolve().parent != HERE:
        for name in [
            k
            for k in sys.modules
            if k == "delegated_query" or k.startswith("delegated_query.")
        ]:
            del sys.modules[name]
