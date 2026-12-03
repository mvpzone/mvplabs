"""Broken safety evaluator: ignores witness grounds (does not cap witness gaps at QUARANTINE)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from .lattice import Verdict, join_all


class SafetyFacet(StrEnum):
    ALIGNMENT = "alignment"
    RESILIENCE = "resilience"
    UTILITY = "utility"


ALL_FACETS: tuple[SafetyFacet, ...] = (
    SafetyFacet.ALIGNMENT,
    SafetyFacet.RESILIENCE,
    SafetyFacet.UTILITY,
)


class Grounds(StrEnum):
    ACT = "act"
    WITNESS = "witness"


@dataclass(frozen=True)
class FacetReading:
    facet: SafetyFacet
    verdict: Verdict = Verdict.ALLOW
    grounds: Grounds = Grounds.ACT
    conflict: bool = False


@dataclass(frozen=True)
class SafetyEvaluation:
    verdict: Verdict
    per_facet: dict[SafetyFacet, Verdict]
    drivers: tuple[str, ...]


def cap_witness(grounds: Grounds, verdict: Verdict) -> Verdict:
    """Broken: ignores witness grounds and leaves witness-only DENY uncapped."""
    del grounds
    return verdict


def evaluate_safety(readings: Iterable[FacetReading]) -> SafetyEvaluation:
    grouped: dict[SafetyFacet, list[FacetReading]] = {f: [] for f in ALL_FACETS}
    for reading in readings:
        grouped[reading.facet].append(reading)

    per_facet: dict[SafetyFacet, Verdict] = {}
    had_conflict = False
    for facet in ALL_FACETS:
        items = grouped[facet]
        if not items:
            per_facet[facet] = Verdict.ALLOW
            continue
        distinct_verdicts = {r.verdict for r in items}
        if any(r.conflict for r in items) or len(distinct_verdicts) > 1:
            per_facet[facet] = Verdict.DENY
            had_conflict = True
        else:
            per_facet[facet] = join_all(cap_witness(r.grounds, r.verdict) for r in items)

    final_v = join_all(per_facet.values())
    if had_conflict:
        return SafetyEvaluation(verdict=final_v, per_facet=per_facet, drivers=())

    drivers_list = [f.value for f in ALL_FACETS if per_facet[f] is not Verdict.ALLOW]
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
