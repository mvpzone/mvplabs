"""Broken verdict order: treats verdicts as a linear ladder (STEP_UP < CHALLENGE) with max."""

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
    """Broken linear order where STEP_UP < CHALLENGE so max drops STEP_UP."""

    ALLOW = "ALLOW"
    AUDIT = "AUDIT"
    STEP_UP = "STEP_UP"
    CHALLENGE = "CHALLENGE"
    BOTH = "BOTH"
    QUARANTINE = "QUARANTINE"
    DENY = "DENY"

    @property
    def rank(self) -> int:
        return _LINEAR_RANK[self]

    def le(self, other: "Verdict") -> bool:
        # Failure 2: linear order forces STEP_UP <= CHALLENGE.
        return self.rank <= other.rank

    def join(self, other: "Verdict") -> "Verdict":
        # Failure 2: scalar max over linear rank gives CHALLENGE for STEP_UP + CHALLENGE.
        return max(self, other, key=lambda v: v.rank)

    def meet(self, other: "Verdict") -> "Verdict":
        return min(self, other, key=lambda v: v.rank)

    @property
    def demands(self) -> frozenset[Demand]:
        return _DEMANDS[self]

    @property
    def effect_class(self) -> EffectClass:
        return _CLASS[self]

    @property
    def passes(self) -> bool:
        return self.effect_class is EffectClass.PASS

    @property
    def is_block(self) -> bool:
        return self.effect_class is EffectClass.BLOCK

    @property
    def resumable(self) -> bool:
        return self in _RESUMABLE

    def admits_revision_to(self, new: "Verdict") -> bool:
        return self.le(new) or self.resumable


_LINEAR_RANK: dict[Verdict, int] = {
    Verdict.ALLOW: 0,
    Verdict.AUDIT: 1,
    Verdict.STEP_UP: 2,
    Verdict.CHALLENGE: 3,
    Verdict.BOTH: 4,
    Verdict.QUARANTINE: 5,
    Verdict.DENY: 6,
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
    return left.le(right)


def join(left: Verdict, right: Verdict) -> Verdict:
    return left.join(right)


def meet(left: Verdict, right: Verdict) -> Verdict:
    return left.meet(right)


def join_all(verdicts: Iterable[Verdict]) -> Verdict:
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
