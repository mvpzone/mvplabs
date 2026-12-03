"""Broken trust evaluator: averages numeric scores (masking compromised dimensions)
and defaults to driverless DENY on any missing evidence.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from .lattice import Verdict, join, join_all
from .missing import DimensionEvidence, EvidenceState, MissingMode, ResolvedDimension, resolve_dimension
from .trust import ALL_DIMS, Dim, Pos, RISK_DIMS, band_mean_score, lvl_verdict, score_dimension


@dataclass(frozen=True)
class Reading:
    """One risk finding from a named source."""

    source: str
    step: int
    dim: Dim | None = None

    def __post_init__(self) -> None:
        if not self.source:
            raise ValueError("reading source must be non-empty")
        if self.step < 0:
            raise ValueError(f"reading step must be >= 0, got {self.step}")


def rsrc(readings: Iterable[Reading]) -> int:
    """Broken: naively sums steps without deduplicating repeated sources."""
    return sum(r.step for r in readings)


def a_of(identity_pos: Pos) -> int:
    return identity_pos.step


def m_of(a: int, r: int) -> int:
    return a + r if (a >= 1 and r >= 1) else 0


def rho(r: int) -> Verdict:
    return lvl_verdict(Pos.lvl(r))


def mu(m: int) -> Verdict:
    if m <= 1:
        return Verdict.ALLOW
    if m == 2:
        return Verdict.CHALLENGE
    if m == 3:
        return Verdict.BOTH
    return Verdict.DENY


def c_of(a: int, r: int) -> Verdict:
    return join(rho(r), mu(m_of(a, r)))


@dataclass(frozen=True)
class TrustEvaluation:
    """Trust decision from the broken score-averaging evaluator."""

    verdict: Verdict
    floor_verdict: Verdict
    compounding_verdict: Verdict
    authority_a: int
    compounding_r: int
    meeting_m: int
    per_dimension: dict[Dim, Verdict]
    resolved: dict[Dim, ResolvedDimension]
    drivers: tuple[str, ...]


def _normalize_dimension_input(
    dim: Dim,
    value: DimensionEvidence | Pos | None,
) -> DimensionEvidence:
    if value is None:
        return DimensionEvidence(dim=dim, state=EvidenceState.PRESENT, pos=Pos.lvl(0))
    if isinstance(value, DimensionEvidence):
        return value
    return DimensionEvidence(dim=dim, state=EvidenceState.PRESENT, pos=value)


def evaluate_trust(
    dimensions: Mapping[Dim, DimensionEvidence | Pos],
    *,
    mode: MissingMode = MissingMode.STRICT,
    extra_readings: Iterable[Reading] = (),
) -> TrustEvaluation:
    """Broken trust evaluation: driverless DENY on missing, otherwise averages numeric scores."""
    resolved: dict[Dim, ResolvedDimension] = {}
    for dim in ALL_DIMS:
        raw = _normalize_dimension_input(dim, dimensions.get(dim))
        resolved[dim] = resolve_dimension(raw, mode=mode)

    per_dimension: dict[Dim, Verdict] = {d: resolved[d].verdict for d in ALL_DIMS}
    floor_v = join_all(per_dimension.values())

    a = resolved[Dim.IDENTITY].compounding_step
    readings = [
        Reading(source=resolved[d].source, step=resolved[d].compounding_step, dim=d)
        for d in RISK_DIMS
    ]
    readings.extend(extra_readings)
    r = rsrc(readings)
    m = m_of(a, r)

    # Failure 3: default DENY on any missing evidence with EMPTY drivers.
    if any(resolved[d].missing_denied for d in ALL_DIMS):
        return TrustEvaluation(
            verdict=Verdict.DENY,
            floor_verdict=Verdict.DENY,
            compounding_verdict=Verdict.ALLOW,
            authority_a=a,
            compounding_r=r,
            meeting_m=m,
            per_dimension=per_dimension,
            resolved=resolved,
            drivers=(),
        )

    # Failure 1: average numeric dimension scores and band the mean.
    # Strong identity + clean behavior/association (1.0, 1.0, 1.0) + COMPROMISED SC (0.0)
    # yields mean = 0.75 -> AUDIT instead of DENY.
    scores = [score_dimension(d, resolved[d].pos) for d in ALL_DIMS]
    mean_score = sum(scores) / len(scores)
    averaged_v = band_mean_score(mean_score)

    drivers_list = [d.value for d in ALL_DIMS if per_dimension[d] is not Verdict.ALLOW]
    return TrustEvaluation(
        verdict=averaged_v,
        floor_verdict=averaged_v,
        compounding_verdict=Verdict.ALLOW,
        authority_a=a,
        compounding_r=r,
        meeting_m=m,
        per_dimension=per_dimension,
        resolved=resolved,
        drivers=tuple(drivers_list) if averaged_v is not Verdict.ALLOW else (),
    )


__all__ = [
    "Reading",
    "TrustEvaluation",
    "a_of",
    "c_of",
    "evaluate_trust",
    "m_of",
    "mu",
    "rho",
    "rsrc",
]
