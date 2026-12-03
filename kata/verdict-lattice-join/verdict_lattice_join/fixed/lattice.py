"""Graded verdict partial order and lattice operations.

Order: ALLOW < AUDIT < {STEP_UP || CHALLENGE} < BOTH < QUARANTINE < DENY.
STEP_UP and CHALLENGE are incomparable; their join is BOTH and their meet is AUDIT.
``join`` is the sole combiner.
"""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum


class Demand(StrEnum):
    """Human-in-the-loop asks carried by hold verdicts."""

    STEP_UP = "step_up"
    CHALLENGE = "challenge"


class EffectClass(StrEnum):
    """Derived rendering class: pass, hold for a demand, or block."""

    PASS = "PASS"
    HOLD = "HOLD"
    BLOCK = "BLOCK"


class Verdict(StrEnum):
    """Seven-member verdict lattice; BOTH is the join of STEP_UP and CHALLENGE."""

    ALLOW = "ALLOW"
    AUDIT = "AUDIT"
    STEP_UP = "STEP_UP"
    CHALLENGE = "CHALLENGE"
    BOTH = "BOTH"
    QUARANTINE = "QUARANTINE"
    DENY = "DENY"

    @property
    def rank(self) -> int:
        """Lattice height used only inside ``le`` (STEP_UP and CHALLENGE share height 2)."""
        return _RANK[self]

    def le(self, other: "Verdict") -> bool:
        """Partial order: equal, or strictly lower lattice height."""
        return self is other or self.rank < other.rank

    def join(self, other: "Verdict") -> "Verdict":
        """Least upper bound on the verdict partial order."""
        if self.le(other):
            return other
        if other.le(self):
            return self
        return Verdict.BOTH

    def meet(self, other: "Verdict") -> "Verdict":
        """Greatest lower bound on the verdict partial order."""
        if self.le(other):
            return self
        if other.le(self):
            return other
        return Verdict.AUDIT

    @property
    def demands(self) -> frozenset[Demand]:
        """Asks carried when rendered: STEP_UP, CHALLENGE, or both."""
        return _DEMANDS[self]

    @property
    def effect_class(self) -> EffectClass:
        """Derived effect class (PASS, HOLD, or BLOCK)."""
        return _CLASS[self]

    @property
    def passes(self) -> bool:
        """Whether the enforced verdict lets the act proceed."""
        return self.effect_class is EffectClass.PASS

    @property
    def is_block(self) -> bool:
        """Refusal class: QUARANTINE or DENY."""
        return self.effect_class is EffectClass.BLOCK

    @property
    def resumable(self) -> bool:
        """Whether a later revision may loosen this verdict."""
        return self in _RESUMABLE

    def admits_revision_to(self, new: "Verdict") -> bool:
        """Tightening is always admissible; loosening only from a resumable verdict."""
        return self.le(new) or self.resumable


_RANK: dict[Verdict, int] = {
    Verdict.ALLOW: 0,
    Verdict.AUDIT: 1,
    Verdict.STEP_UP: 2,
    Verdict.CHALLENGE: 2,
    Verdict.BOTH: 3,
    Verdict.QUARANTINE: 4,
    Verdict.DENY: 5,
}

_DEMANDS: dict[Verdict, frozenset[Demand]] = {
    v: frozenset() for v in Verdict
} | {
    Verdict.STEP_UP: frozenset({Demand.STEP_UP}),
    Verdict.CHALLENGE: frozenset({Demand.CHALLENGE}),
    Verdict.BOTH: frozenset({Demand.STEP_UP, Demand.CHALLENGE}),
}

_CLASS: dict[Verdict, EffectClass] = {
    Verdict.ALLOW: EffectClass.PASS,
    Verdict.AUDIT: EffectClass.PASS,
    Verdict.STEP_UP: EffectClass.HOLD,
    Verdict.CHALLENGE: EffectClass.HOLD,
    Verdict.BOTH: EffectClass.HOLD,
    Verdict.QUARANTINE: EffectClass.BLOCK,
    Verdict.DENY: EffectClass.BLOCK,
}

_RESUMABLE: frozenset[Verdict] = frozenset(
    {Verdict.STEP_UP, Verdict.CHALLENGE, Verdict.BOTH, Verdict.QUARANTINE}
)

ALL_VERDICTS: tuple[Verdict, ...] = tuple(Verdict)


def le(left: Verdict, right: Verdict) -> bool:
    """Return True iff ``left <= right`` in the verdict partial order."""
    return left.le(right)


def join(left: Verdict, right: Verdict) -> Verdict:
    """Return the least upper bound of ``left`` and ``right``."""
    return left.join(right)


def meet(left: Verdict, right: Verdict) -> Verdict:
    """Return the greatest lower bound of ``left`` and ``right``."""
    return left.meet(right)


def join_all(verdicts: Iterable[Verdict]) -> Verdict:
    """Fold ``join`` from ALLOW (bottom). Order-free and duplicate-safe."""
    out = Verdict.ALLOW
    for v in verdicts:
        out = out.join(v)
    return out


__all__ = [
    "ALL_VERDICTS",
    "Demand",
    "EffectClass",
    "Verdict",
    "join",
    "join_all",
    "le",
    "meet",
]
