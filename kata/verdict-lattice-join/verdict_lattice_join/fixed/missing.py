"""Missing-evidence resolution per dimension by configured mode.

Mode table:
- STRICT:  pending -> QUARANTINE (step 0) | absent -> ABSORBING -> DENY (step 0)
- WARN:    pending -> AUDIT (step 0)      | absent -> AUDIT (step 0)
- LENIENT: pending -> ALLOW (step 0)      | absent -> ALLOW (step 0)

Special rules:
- Absent history (Behavioral / Association with no baseline yet): ALLOW, step 0 in EVERY mode.
- Digest mismatch: NOT missing — Supply Chain COMPROMISED (ABSORBING) -> DENY in EVERY mode.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .lattice import Verdict
from .trust import ABSORBING, Dim, Pos, inspect_dimension


class MissingMode(StrEnum):
    """How missing evidence is handled per dimension."""

    STRICT = "STRICT"
    WARN = "WARN"
    LENIENT = "LENIENT"


class EvidenceState(StrEnum):
    """Availability state of one dimension's evidence."""

    PRESENT = "present"
    PENDING = "pending"
    ABSENT = "absent"
    ABSENT_HISTORY = "absent_history"
    DIGEST_MISMATCH = "digest_mismatch"


@dataclass(frozen=True)
class DimensionEvidence:
    """Raw evidence slot for one dimension before missing-mode resolution."""

    dim: Dim
    state: EvidenceState = EvidenceState.PRESENT
    pos: Pos = Pos.lvl(0)
    source: str | None = None

    def resolved_source(self) -> str:
        return self.source if self.source else self.dim.value


@dataclass(frozen=True)
class ResolvedDimension:
    """Resolved dimension output: inspector verdict plus compounding step."""

    dim: Dim
    state: EvidenceState
    pos: Pos
    verdict: Verdict
    compounding_step: int
    source: str


def resolve_dimension(
    evidence: DimensionEvidence,
    mode: MissingMode = MissingMode.STRICT,
) -> ResolvedDimension:
    """Resolve one dimension's observation under ``mode``."""
    dim = evidence.dim
    src = evidence.resolved_source()
    state = evidence.state

    if state is EvidenceState.DIGEST_MISMATCH:
        if dim is not Dim.SUPPLY_CHAIN:
            raise ValueError("digest_mismatch applies only to supply_chain")
        verdict = inspect_dimension(dim, ABSORBING)
        return ResolvedDimension(
            dim=dim,
            state=state,
            pos=ABSORBING,
            verdict=verdict,
            compounding_step=0,
            source=src,
        )

    if state is EvidenceState.PRESENT:
        verdict = inspect_dimension(dim, evidence.pos)
        return ResolvedDimension(
            dim=dim,
            state=state,
            pos=evidence.pos,
            verdict=verdict,
            compounding_step=evidence.pos.step,
            source=src,
        )

    if state is EvidenceState.ABSENT_HISTORY:
        if dim not in (Dim.BEHAVIORAL, Dim.ASSOCIATION):
            raise ValueError(f"absent_history applies only to behavioral/association, not {dim.value}")
        clean = Pos.lvl(0)
        return ResolvedDimension(
            dim=dim,
            state=state,
            pos=clean,
            verdict=Verdict.ALLOW,
            compounding_step=0,
            source=src,
        )

    if state is EvidenceState.PENDING:
        if mode is MissingMode.STRICT:
            return ResolvedDimension(
                dim=dim,
                state=state,
                pos=Pos.lvl(0),
                verdict=Verdict.QUARANTINE,
                compounding_step=0,
                source=src,
            )
        if mode is MissingMode.WARN:
            return ResolvedDimension(
                dim=dim,
                state=state,
                pos=Pos.lvl(0),
                verdict=Verdict.AUDIT,
                compounding_step=0,
                source=src,
            )
        return ResolvedDimension(
            dim=dim,
            state=state,
            pos=Pos.lvl(0),
            verdict=Verdict.ALLOW,
            compounding_step=0,
            source=src,
        )

    if state is EvidenceState.ABSENT:
        if mode is MissingMode.STRICT:
            verdict = inspect_dimension(dim, ABSORBING)
            return ResolvedDimension(
                dim=dim,
                state=state,
                pos=ABSORBING,
                verdict=verdict,
                compounding_step=0,
                source=src,
            )
        if mode is MissingMode.WARN:
            return ResolvedDimension(
                dim=dim,
                state=state,
                pos=Pos.lvl(0),
                verdict=Verdict.AUDIT,
                compounding_step=0,
                source=src,
            )
        return ResolvedDimension(
            dim=dim,
            state=state,
            pos=Pos.lvl(0),
            verdict=Verdict.ALLOW,
            compounding_step=0,
            source=src,
        )

    raise ValueError(f"unknown evidence state: {state!r}")


__all__ = [
    "DimensionEvidence",
    "EvidenceState",
    "MissingMode",
    "ResolvedDimension",
    "resolve_dimension",
]
