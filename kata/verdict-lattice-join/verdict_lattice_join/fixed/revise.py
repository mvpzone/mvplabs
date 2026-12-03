"""Append-only verdict revision log (newest first).

Tightening is always admissible; loosening is admissible only from a resumable
verdict (STEP_UP, CHALLENGE, BOTH, QUARANTINE). DENY is never loosened.
"""

from __future__ import annotations

from .lattice import Verdict


def admissible(old: Verdict, new: Verdict) -> bool:
    """Return True iff revising ``old`` to ``new`` is admissible."""
    return old.admits_revision_to(new)


def revise(log: tuple[Verdict, ...], new: Verdict) -> tuple[Verdict, ...] | None:
    """Append ``new`` to a newest-first decision log, or return ``None`` if inadmissible."""
    if not log:
        return (new,)
    return (new, *log) if log[0].admits_revision_to(new) else None


__all__ = ["admissible", "revise"]
