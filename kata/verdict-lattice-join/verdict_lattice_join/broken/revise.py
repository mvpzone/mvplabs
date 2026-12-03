"""Append-only verdict revision log (same public API as fixed/revise.py)."""

from __future__ import annotations

from .lattice import Verdict


def admissible(old: Verdict, new: Verdict) -> bool:
    return old.admits_revision_to(new)


def revise(log: tuple[Verdict, ...], new: Verdict) -> tuple[Verdict, ...] | None:
    if not log:
        return (new,)
    return (new, *log) if log[0].admits_revision_to(new) else None


__all__ = ["admissible", "revise"]
