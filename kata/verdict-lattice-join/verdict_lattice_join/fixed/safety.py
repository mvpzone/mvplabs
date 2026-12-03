"""Three-facet Safety evaluation (Alignment, Resilience, Utility) and witness-only cap.

A failure grounded only in the witness (a gap or conflicting readings, with no evidence
against the act) is capped at QUARANTINE via ``meet(v, QUARANTINE)`` — never DENY, and
never raised past ``v``.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from .lattice import Verdict, join_all, meet


class SafetyFacet(StrEnum):
    """The three Safety facets."""

    ALIGNMENT = "alignment"
    RESILIENCE = "resilience"
    UTILITY = "utility"


ALL_FACETS: tuple[SafetyFacet, ...] = (
    SafetyFacet.ALIGNMENT,
    SafetyFacet.RESILIENCE,
    SafetyFacet.UTILITY,
)


class Grounds(StrEnum):
    """Whether a safety reading is grounded in act evidence or only in the witness."""

    ACT = "act"
    WITNESS = "witness"


@dataclass(frozen=True)
class FacetReading:
    """One observation for a safety facet."""

    facet: SafetyFacet
    verdict: Verdict = Verdict.ALLOW
    grounds: Grounds = Grounds.ACT
    conflict: bool = False


@dataclass(frozen=True)
class SafetyEvaluation:
    """Combined safety decision across Alignment, Resilience, and Utility."""

    verdict: Verdict
    per_facet: dict[SafetyFacet, Verdict]
    drivers: tuple[str, ...]


def cap_witness(grounds: Grounds, verdict: Verdict) -> Verdict:
    """Cap a witness-grounded verdict at QUARANTINE; leave act-grounded verdicts untouched."""
    if grounds is Grounds.WITNESS:
        return meet(verdict, Verdict.QUARANTINE)
    return verdict


def evaluate_safety(readings: Iterable[FacetReading]) -> SafetyEvaluation:
    """Evaluate all safety facets and join their capped verdicts (order-free, duplicate-safe)."""
    grouped: dict[SafetyFacet, list[FacetReading]] = {f: [] for f in ALL_FACETS}
    for reading in readings:
        grouped[reading.facet].append(reading)

    per_facet: dict[SafetyFacet, Verdict] = {}
    for facet in ALL_FACETS:
        items = grouped[facet]
        if not items:
            per_facet[facet] = Verdict.ALLOW
            continue
        has_explicit_conflict = any(r.conflict for r in items)
        distinct_verdicts = {r.verdict for r in items}
        if has_explicit_conflict or len(distinct_verdicts) > 1:
            per_facet[facet] = cap_witness(Grounds.WITNESS, Verdict.QUARANTINE)
        else:
            per_facet[facet] = join_all(cap_witness(r.grounds, r.verdict) for r in items)

    final_v = join_all(per_facet.values())

    drivers_list: list[str] = []
    if final_v.is_block:
        for facet in ALL_FACETS:
            if per_facet[facet] is final_v:
                drivers_list.append(facet.value)
    elif final_v is not Verdict.ALLOW:
        for facet in ALL_FACETS:
            if per_facet[facet] is not Verdict.ALLOW:
                drivers_list.append(facet.value)

    return SafetyEvaluation(
        verdict=final_v,
        per_facet=per_facet,
        drivers=tuple(drivers_list),
    )


__all__ = [
    "ALL_FACETS",
    "FacetReading",
    "Grounds",
    "SafetyEvaluation",
    "SafetyFacet",
    "cap_witness",
    "evaluate_safety",
]
