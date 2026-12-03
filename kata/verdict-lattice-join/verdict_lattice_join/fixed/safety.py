"""Three-facet Safety evaluation (Alignment, Resilience, Utility) and witness-only cap.

Act-grounded readings on a facet combine by lattice join and keep their full verdict.
Witness-grounded readings are capped at QUARANTINE via ``meet(v, QUARANTINE)`` (never DENY,
never raised past ``v``), and a flagged conflict or disagreeing witness readings contribute
QUARANTINE on the witness side.
Each facet's verdict is ``join(act_part, witness_part)``, so a conflict caps at QUARANTINE
only when no act-grounded reading reaches DENY.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from .lattice import Verdict, join, join_all, meet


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
        act_part = join_all(r.verdict for r in items if r.grounds is Grounds.ACT)
        witness_items = [r for r in items if r.grounds is Grounds.WITNESS]
        has_explicit_conflict = any(r.conflict for r in items)
        distinct_witness_verdicts = {r.verdict for r in witness_items}
        if has_explicit_conflict or len(distinct_witness_verdicts) > 1:
            witness_part = Verdict.QUARANTINE
        else:
            witness_part = join_all(cap_witness(Grounds.WITNESS, r.verdict) for r in witness_items)
        per_facet[facet] = join(act_part, witness_part)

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
