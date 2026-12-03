"""Broken missing-evidence handler: defaults to DENY on any missing signal, with empty drivers."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .lattice import Verdict
from .trust import ABSORBING, Dim, Pos, inspect_dimension


class MissingMode(StrEnum):
    """Configured missing-evidence mode (ignored by the broken variant)."""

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
    """Raw evidence slot for one dimension."""

    dim: Dim
    state: EvidenceState = EvidenceState.PRESENT
    pos: Pos = Pos.lvl(0)
    source: str | None = None

    def resolved_source(self) -> str:
        return self.source if self.source else self.dim.value


@dataclass(frozen=True)
class ResolvedDimension:
    """Resolved dimension output."""

    dim: Dim
    state: EvidenceState
    pos: Pos
    verdict: Verdict
    compounding_step: int
    source: str
    missing_denied: bool = False


def resolve_dimension(
    evidence: DimensionEvidence,
    mode: MissingMode = MissingMode.STRICT,
) -> ResolvedDimension:
    """Failure 3: default DENY on pending, absent, and absent_history in every mode."""
    del mode
    dim = evidence.dim
    src = evidence.resolved_source()
    state = evidence.state

    if state is EvidenceState.DIGEST_MISMATCH:
        return ResolvedDimension(
            dim=dim,
            state=state,
            pos=ABSORBING,
            verdict=Verdict.DENY,
            compounding_step=0,
            source=src,
            missing_denied=False,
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
            missing_denied=False,
        )

    # Failure 3: pending, absent, and absent_history all default to DENY with empty drivers.
    return ResolvedDimension(
        dim=dim,
        state=state,
        pos=ABSORBING,
        verdict=Verdict.DENY,
        compounding_step=0,
        source=src,
        missing_denied=True,
    )


__all__ = [
    "DimensionEvidence",
    "EvidenceState",
    "MissingMode",
    "ResolvedDimension",
    "resolve_dimension",
]
