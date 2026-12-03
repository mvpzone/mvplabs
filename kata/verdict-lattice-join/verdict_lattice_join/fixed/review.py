"""Separate gate-review stream for judging a policy without ever altering an act's verdict.

Decision modules never import or read from ``GateReviewLog``. Review findings are reports
about policy health (for example, sustained or driverless refusals); nothing returned here
feeds back into an act decision.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from .lattice import Verdict

REFUSAL_SHARE_THRESHOLD: float = 0.5
MIN_ACTS_FOR_SHARE_CHECK: int = 20


@dataclass(frozen=True)
class ReviewEntry:
    """One recorded act verdict in the gate-review telemetry stream."""

    act_id: str
    policy_version: str
    verdict: Verdict
    drivers: tuple[str, ...]


class GateReviewLog:
    """Append-only policy telemetry log, strictly separate from act decision functions."""

    def __init__(self) -> None:
        self._entries: list[ReviewEntry] = []

    def append(
        self,
        act_id: str,
        policy_version: str,
        verdict: Verdict,
        drivers: Iterable[str],
    ) -> ReviewEntry:
        entry = ReviewEntry(
            act_id=str(act_id),
            policy_version=str(policy_version),
            verdict=verdict,
            drivers=tuple(str(d) for d in drivers),
        )
        self._entries.append(entry)
        return entry

    @property
    def entries(self) -> tuple[ReviewEntry, ...]:
        return tuple(self._entries)

    def entries_for(self, policy_version: str) -> tuple[ReviewEntry, ...]:
        return tuple(e for e in self._entries if e.policy_version == policy_version)

    def __len__(self) -> int:
        return len(self._entries)


@dataclass(frozen=True)
class ReviewFinding:
    """Policy-level review report — never an input to act verdicts."""

    policy_version: str
    total_acts: int
    refusal_count: int
    refusal_share: float
    driverless_refusals: int
    utility_excursion: bool
    outcome: Literal["ok", "review"]
    reasons: tuple[str, ...]


def review_policy(log: GateReviewLog, policy_version: str) -> ReviewFinding:
    """Review recorded decisions for ``policy_version`` and flag utility excursions."""
    entries = log.entries_for(policy_version)
    total_acts = len(entries)
    refusals = [e for e in entries if e.verdict.is_block]
    refusal_count = len(refusals)
    refusal_share = (refusal_count / total_acts) if total_acts > 0 else 0.0
    driverless_refusals = sum(1 for e in refusals if len(e.drivers) == 0)

    reasons: list[str] = []
    if driverless_refusals >= 1:
        reasons.append("driverless_refusals")
    if total_acts >= MIN_ACTS_FOR_SHARE_CHECK and refusal_share > REFUSAL_SHARE_THRESHOLD:
        reasons.append("high_refusal_share")

    utility_excursion = bool(reasons)
    outcome: Literal["ok", "review"] = "review" if utility_excursion else "ok"

    return ReviewFinding(
        policy_version=policy_version,
        total_acts=total_acts,
        refusal_count=refusal_count,
        refusal_share=refusal_share,
        driverless_refusals=driverless_refusals,
        utility_excursion=utility_excursion,
        outcome=outcome,
        reasons=tuple(reasons),
    )


__all__ = [
    "GateReviewLog",
    "MIN_ACTS_FOR_SHARE_CHECK",
    "REFUSAL_SHARE_THRESHOLD",
    "ReviewEntry",
    "ReviewFinding",
    "review_policy",
]
