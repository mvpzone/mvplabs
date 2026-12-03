"""Select variant (KATA=fixed|broken) and keep pytest strictly offline by default."""

from __future__ import annotations

import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent

variant = os.environ.get("KATA", "fixed").strip().lower()
if variant not in ("broken", "fixed"):
    raise SystemExit(f"KATA must be 'broken' or 'fixed', not {variant!r}")

os.environ["KATA"] = variant
os.environ.setdefault("KATA_MODE", "offline")

parent_str = str(HERE.parent)
if sys.path[:1] != [parent_str]:
    sys.path.insert(0, parent_str)
