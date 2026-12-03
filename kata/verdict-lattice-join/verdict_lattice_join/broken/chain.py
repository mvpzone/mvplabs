"""Broken chain combiner: uses linear max (STEP_UP < CHALLENGE) so STEP_UP + CHALLENGE -> CHALLENGE."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from .compound import Reading, TrustEvaluation, evaluate_trust
from .lattice import Verdict, join_all
from .missing import DimensionEvidence, MissingMode
from .trust import Dim, Pos


@dataclass(frozen=True)
class ChainHop:
    """One hop in a delegation chain."""

    hop_id: str
    dimensions: Mapping[Dim, DimensionEvidence | Pos] | None = None
    verdict: Verdict | None = None
    mode: MissingMode = MissingMode.STRICT
    readings: tuple[Reading, ...] = ()
    drivers: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.hop_id:
            raise ValueError("hop_id must be non-empty")
        if self.dimensions is None and self.verdict is None:
            raise ValueError(f"hop {self.hop_id!r} must provide either dimensions or an upstream verdict")
        if self.dimensions is not None and self.verdict is not None:
            raise ValueError(f"hop {self.hop_id!r} cannot provide both dimensions and an upstream verdict")


@dataclass(frozen=True)
class HopResult:
    hop_id: str
    verdict: Verdict
    compounding_r: int
    drivers: tuple[str, ...]
    trust_eval: TrustEvaluation | None = None


@dataclass(frozen=True)
class ChainEvaluation:
    verdict: Verdict
    hops: tuple[HopResult, ...]
    compounding_r: int
    drivers: tuple[str, ...]


def chain_verdict(verdicts: Iterable[Verdict]) -> Verdict:
    """Failure 2: folds with linear max, dropping STEP_UP when paired with CHALLENGE."""
    return join_all(verdicts)


def evaluate_chain(hops: Iterable[ChainHop]) -> ChainEvaluation:
    hop_results: list[HopResult] = []
    peak_r = 0

    for hop in hops:
        if hop.verdict is not None:
            hop_drivers = hop.drivers if hop.drivers else (
                (hop.hop_id,) if hop.verdict is not Verdict.ALLOW else ()
            )
            hop_results.append(
                HopResult(
                    hop_id=hop.hop_id,
                    verdict=hop.verdict,
                    compounding_r=0,
                    drivers=hop_drivers,
                    trust_eval=None,
                )
            )
        else:
            assert hop.dimensions is not None
            ev = evaluate_trust(hop.dimensions, mode=hop.mode, extra_readings=hop.readings)
            peak_r = max(peak_r, ev.compounding_r)
            hop_results.append(
                HopResult(
                    hop_id=hop.hop_id,
                    verdict=ev.verdict,
                    compounding_r=ev.compounding_r,
                    drivers=ev.drivers,
                    trust_eval=ev,
                )
            )

    final_v = chain_verdict(h.verdict for h in hop_results)
    drivers_list: list[str] = []
    for hr in hop_results:
        if hr.verdict is not Verdict.ALLOW:
            for d in hr.drivers:
                if d not in drivers_list:
                    drivers_list.append(d)

    return ChainEvaluation(
        verdict=final_v,
        hops=tuple(hop_results),
        compounding_r=peak_r,
        drivers=tuple(drivers_list),
    )


__all__ = [
    "ChainEvaluation",
    "ChainHop",
    "HopResult",
    "chain_verdict",
    "evaluate_chain",
]
