"""Multi-hop delegation chain join.

A chain's verdict is the lattice join over all hop verdicts:
- Every hop verdict is <= the chain verdict (floor).
- The chain verdict is the least upper bound (e.g., STEP_UP join CHALLENGE = BOTH).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from .compound import Reading, TrustEvaluation, evaluate_trust
from .lattice import Verdict, join_all
from .missing import DimensionEvidence, MissingMode
from .trust import Dim, Pos


def _larger(left: int, right: int) -> int:
    return left if left >= right else right


@dataclass(frozen=True)
class ChainHop:
    """One hop in a delegation chain: either 4-dimension evidence or an upstream verdict."""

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
    """Evaluated verdict and metadata for a single hop."""

    hop_id: str
    verdict: Verdict
    compounding_r: int
    drivers: tuple[str, ...]
    trust_eval: TrustEvaluation | None = None


@dataclass(frozen=True)
class ChainEvaluation:
    """Lattice join across all hops in a delegation chain."""

    verdict: Verdict
    hops: tuple[HopResult, ...]
    compounding_r: int
    drivers: tuple[str, ...]


def chain_verdict(verdicts: Iterable[Verdict]) -> Verdict:
    """Compute the chain verdict as the lattice join of all hop verdicts."""
    return join_all(verdicts)


def evaluate_chain(hops: Iterable[ChainHop]) -> ChainEvaluation:
    """Evaluate every hop and join their verdicts on the partial order."""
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
            peak_r = _larger(peak_r, ev.compounding_r)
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

    def _add(name: str) -> None:
        if name not in drivers_list:
            drivers_list.append(name)

    if final_v.is_block:
        for hr in hop_results:
            if hr.verdict is final_v:
                if hr.drivers:
                    for drv in hr.drivers:
                        _add(f"{hr.hop_id}:{drv}" if drv != hr.hop_id else hr.hop_id)
                else:
                    _add(hr.hop_id)
    elif final_v is not Verdict.ALLOW:
        for hr in hop_results:
            if hr.verdict is not Verdict.ALLOW:
                if hr.drivers:
                    for drv in hr.drivers:
                        _add(f"{hr.hop_id}:{drv}" if drv != hr.hop_id else hr.hop_id)
                else:
                    _add(hr.hop_id)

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
