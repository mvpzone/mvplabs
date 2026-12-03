"""pytest policy for this kata.

The kata ships author self-checks (``test_*broken*``) that prove ``broken/`` really exhibits its named failures.
Once you finish the exercise those proofs fail by design, so they are skipped unless asked for:

    KATA_SELFCHECK=1 uv run pytest -q          # maintainers: prove broken/ is still broken
"""

from __future__ import annotations

import os
import re

import pytest

_SELFCHECK = re.compile(r"broken")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if os.environ.get("KATA_SELFCHECK") == "1":
        return
    skip = pytest.mark.skip(reason="author self-check of broken/; run with KATA_SELFCHECK=1")
    for item in items:
        if _SELFCHECK.search(getattr(item, "originalname", item.name)):
            item.add_marker(skip)
