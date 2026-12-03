"""Upward-only trust compounding: ``c = rho(r) join mu(m)`` and ``M_trust = (join V_k) join c``.

Each risk source is counted at most once (its largest reported step); an absorbing level
contributes step 0 (the inspector floor already yields DENY); missing evidence contributes
step 0 (absence never compounds).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from .lattice import Verdict, join, join_all
from .missing import DimensionEvidence, EvidenceState, MissingMode, ResolvedDimension, resolve_dimension
from .trust import ALL_DIMS, Dim, Pos, RISK_DIMS, lvl_verdict, parse_identity_mapping


@dataclass(frozen=True)
class Reading:
    """One risk finding from a named source with a non-negative compounding step."""

    source: str
    step: int
    dim: Dim | None = None

    def __post_init__(self) -> None:
        if not self.source:
            raise ValueError("reading source must be non-empty")
        if self.step < 0:
            raise ValueError(f"reading step must be >= 0, got {self.step}")


def _larger(left: int, right: int) -> int:
    return left if left >= right else right


def rsrc(readings: Iterable[Reading]) -> int:
    """Sum over distinct risk sources of each source's largest reported step."""
    by_source: dict[str, int] = {}
    for reading in readings:
        prev = by_source.get(reading.source, 0)
        by_source[reading.source] = _larger(prev, reading.step)
    return sum(by_source.values())


def a_of(identity_pos: Pos) -> int:
    """Authority-shortness step from Identity (0 if absorbing or AAL3)."""
    return identity_pos.step


def m_of(a: int, r: int) -> int:
    """Meeting term: ``a + r`` when both authority is short (a >= 1) and risk is present (r >= 1)."""
    return a + r if (a >= 1 and r >= 1) else 0


def rho(r: int) -> Verdict:
    """Risk-accumulation verdict: 0->ALLOW, 1->AUDIT, 2->CHALLENGE, >=3->QUARANTINE."""
    return lvl_verdict(Pos.lvl(r))


def mu(m: int) -> Verdict:
    """Authority-meets-risk verdict: 0..1->ALLOW, 2->CHALLENGE, 3->BOTH, >=4->DENY."""
    if m <= 1:
        return Verdict.ALLOW
    if m == 2:
        return Verdict.CHALLENGE
    if m == 3:
        return Verdict.BOTH
    return Verdict.DENY


def c_of(a: int, r: int) -> Verdict:
    """Compounding verdict: ``rho(r) join mu(m_of(a, r))``."""
    return join(rho(r), mu(m_of(a, r)))


@dataclass(frozen=True)
class TrustEvaluation:
    """Complete trust decision for a single hop."""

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
    value: DimensionEvidence | Pos | Mapping[str, Any] | None,
) -> DimensionEvidence:
    if value is None:
        return DimensionEvidence(dim=dim, state=EvidenceState.ABSENT)
    if isinstance(value, DimensionEvidence):
        if value.dim is not dim:
            raise ValueError(f"dimension mismatch: slot {dim.value} got {value.dim.value}")
        return value
    if dim is Dim.IDENTITY and isinstance(value, Mapping):
        raw_state = str(value.get("state", "present")).strip().lower()
        state = EvidenceState(raw_state)
        source = str(value["source"]) if value.get("source") else None
        if state is EvidenceState.PRESENT:
            pos = parse_identity_mapping(value)
            return DimensionEvidence(dim=dim, state=state, pos=pos, source=source)
        return DimensionEvidence(dim=dim, state=state, pos=Pos.lvl(0), source=source)
    return DimensionEvidence(dim=dim, state=EvidenceState.PRESENT, pos=value)


def evaluate_trust(
    dimensions: Mapping[Dim, DimensionEvidence | Pos | Mapping[str, Any]],
    *,
    mode: MissingMode = MissingMode.STRICT,
    extra_readings: Iterable[Reading] = (),
) -> TrustEvaluation:
    """Evaluate all four independent trust inspectors and upward-only compounding."""
    resolved: dict[Dim, ResolvedDimension] = {}
    for dim in ALL_DIMS:
        raw = _normalize_dimension_input(dim, dimensions.get(dim))
        resolved[dim] = resolve_dimension(raw, mode=mode)

    per_dimension: dict[Dim, Verdict] = {d: resolved[d].verdict for d in ALL_DIMS}
    floor_v = join_all(per_dimension.values())

    # Authority step a from Identity; risk readings from SC, Behavioral, Association + any extra findings.
    a = resolved[Dim.IDENTITY].compounding_step
    readings: list[Reading] = [
        Reading(
            source=resolved[d].source,
            step=resolved[d].compounding_step,
            dim=d,
        )
        for d in RISK_DIMS
    ]
    extra_list = list(extra_readings)
    readings.extend(extra_list)

    r = rsrc(readings)
    m = m_of(a, r)
    rho_v = rho(r)
    mu_v = mu(m)
    comp_v = join(rho_v, mu_v)
    final_v = join(floor_v, comp_v)

    # Drivers: for blocks (QUARANTINE/DENY), every dimension/compounding term that reached final_v;
    # for non-ALLOW holds/audits, every contributing dimension/compounding term above ALLOW.
    drivers_list: list[str] = []

    def _add(name: str) -> None:
        if name not in drivers_list:
            drivers_list.append(name)

    if final_v.is_block:
        for d in ALL_DIMS:
            if per_dimension[d] is final_v:
                _add(d.value)
        if comp_v is final_v:
            if mu_v is final_v and a >= 1:
                _add(Dim.IDENTITY.value)
            if rho_v is final_v or mu_v is final_v:
                for d in RISK_DIMS:
                    if resolved[d].compounding_step >= 1:
                        _add(d.value)
                for rd in extra_list:
                    if rd.step >= 1:
                        _add(rd.dim.value if rd.dim is not None else rd.source)
                _add("compounding")
    elif final_v is not Verdict.ALLOW:
        for d in ALL_DIMS:
            if per_dimension[d] is not Verdict.ALLOW:
                _add(d.value)
        if comp_v is not Verdict.ALLOW and not comp_v.le(floor_v):
            if a >= 1:
                _add(Dim.IDENTITY.value)
            for d in RISK_DIMS:
                if resolved[d].compounding_step >= 1:
                    _add(d.value)
            for rd in extra_list:
                if rd.step >= 1:
                    _add(rd.dim.value if rd.dim is not None else rd.source)
            _add("compounding")

    return TrustEvaluation(
        verdict=final_v,
        floor_verdict=floor_v,
        compounding_verdict=comp_v,
        authority_a=a,
        compounding_r=r,
        meeting_m=m,
        per_dimension=per_dimension,
        resolved=resolved,
        drivers=tuple(drivers_list),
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
