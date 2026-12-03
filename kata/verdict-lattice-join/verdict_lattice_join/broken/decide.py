"""Broken combined decision:
1. Averages numeric dimension scores (masking compromised dimensions).
2. Linear order STEP_UP < CHALLENGE with max.
3. Defaults to DENY on any missing evidence with empty drivers.
4. Applies act-level relief after 10 refusals in the session (drops one band lower).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from .chain import ChainEvaluation, ChainHop, evaluate_chain
from .compound import Reading, TrustEvaluation, evaluate_trust
from .lattice import Verdict, join
from .missing import DimensionEvidence, EvidenceState, MissingMode
from .safety import FacetReading, Grounds, SafetyEvaluation, SafetyFacet, evaluate_safety
from .trust import ALL_DIMS, Dim, Pos, parse_pos

VARIANT = "broken"

RELIEF_THRESHOLD = 10
_BAND_LADDER: tuple[Verdict, ...] = (
    Verdict.ALLOW,
    Verdict.AUDIT,
    Verdict.STEP_UP,
    Verdict.CHALLENGE,
    Verdict.BOTH,
    Verdict.QUARANTINE,
    Verdict.DENY,
)
_REFUSAL_COUNT: int = 0


def reset_relief_state() -> None:
    """Reset the broken session refusal counter (test helper)."""
    global _REFUSAL_COUNT
    _REFUSAL_COUNT = 0


def _drop_one_band(verdict: Verdict) -> Verdict:
    idx = _BAND_LADDER.index(verdict)
    return _BAND_LADDER[idx - 1] if idx > 0 else verdict


def combine_trust_safety(trust: Verdict, safety: Verdict) -> Verdict:
    return join(trust, safety)


@dataclass(frozen=True)
class DecisionResult:
    verdict: Verdict
    demands: tuple[str, ...]
    drivers: tuple[str, ...]
    trust: Verdict
    safety: Verdict
    compounding_r: int
    per_dimension: dict[str, str]
    per_facet: dict[str, str]
    hop_verdicts: tuple[dict[str, str], ...] = ()
    variant: str = VARIANT

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "verdict": self.verdict.value,
            "demands": list(self.demands),
            "drivers": list(self.drivers),
            "trust": self.trust.value,
            "safety": self.safety.value,
            "compounding_r": self.compounding_r,
            "per_dimension": dict(self.per_dimension),
            "per_facet": dict(self.per_facet),
            "variant": self.variant,
        }
        if self.hop_verdicts:
            payload["hops"] = list(self.hop_verdicts)
        return payload


def _parse_mode(raw: Any) -> MissingMode:
    if isinstance(raw, MissingMode):
        return raw
    if raw is None:
        return MissingMode.STRICT
    return MissingMode(str(raw).strip().upper())


def _parse_dimension_entry(dim: Dim, raw: Any) -> DimensionEvidence:
    if isinstance(raw, DimensionEvidence):
        return raw
    if isinstance(raw, Pos):
        return DimensionEvidence(dim=dim, state=EvidenceState.PRESENT, pos=raw)
    if isinstance(raw, Mapping):
        raw_state = str(raw.get("state", "present")).strip().lower()
        state = EvidenceState(raw_state)
        source = str(raw["source"]) if raw.get("source") else None
        if state is EvidenceState.PRESENT:
            pos = parse_pos(dim, raw.get("level", 0))
            return DimensionEvidence(dim=dim, state=state, pos=pos, source=source)
        return DimensionEvidence(dim=dim, state=state, pos=Pos.lvl(0), source=source)
    if isinstance(raw, str):
        norm = raw.strip().lower()
        if norm in ("pending", "absent", "absent_history", "digest_mismatch"):
            return DimensionEvidence(dim=dim, state=EvidenceState(norm), pos=Pos.lvl(0))
        return DimensionEvidence(dim=dim, state=EvidenceState.PRESENT, pos=parse_pos(dim, raw))
    if isinstance(raw, int) and not isinstance(raw, bool):
        return DimensionEvidence(dim=dim, state=EvidenceState.PRESENT, pos=Pos.lvl(raw))
    raise ValueError(f"unsupported evidence entry for {dim.value}: {raw!r}")


def _parse_dimensions_map(raw_dims: Mapping[str, Any]) -> dict[Dim, DimensionEvidence]:
    parsed: dict[Dim, DimensionEvidence] = {}
    for dim in ALL_DIMS:
        if dim.value in raw_dims:
            parsed[dim] = _parse_dimension_entry(dim, raw_dims[dim.value])
        elif dim in raw_dims:
            parsed[dim] = _parse_dimension_entry(dim, raw_dims[dim])
        else:
            parsed[dim] = DimensionEvidence(dim=dim, state=EvidenceState.PRESENT, pos=Pos.lvl(0))
    return parsed


def _parse_readings(raw_readings: Iterable[Any]) -> tuple[Reading, ...]:
    out: list[Reading] = []
    for item in raw_readings:
        if isinstance(item, Reading):
            out.append(item)
        elif isinstance(item, Mapping):
            raw_dim = item.get("dim")
            dim = Dim(str(raw_dim).strip().lower()) if raw_dim else None
            out.append(Reading(source=str(item["source"]), step=int(item["step"]), dim=dim))
        else:
            raise ValueError(f"invalid reading: {item!r}")
    return tuple(out)


def _parse_safety(raw_safety: Any) -> tuple[FacetReading, ...]:
    if not raw_safety:
        return ()
    out: list[FacetReading] = []
    if isinstance(raw_safety, Mapping):
        for key, val in raw_safety.items():
            facet = SafetyFacet(str(key).strip().lower())
            if isinstance(val, list):
                for entry in val:
                    out.append(_parse_one_facet(facet, entry))
            else:
                out.append(_parse_one_facet(facet, val))
        return tuple(out)
    if isinstance(raw_safety, Iterable):
        for item in raw_safety:
            if isinstance(item, FacetReading):
                out.append(item)
            elif isinstance(item, Mapping):
                facet = SafetyFacet(str(item["facet"]).strip().lower())
                out.append(_parse_one_facet(facet, item))
            else:
                raise ValueError(f"invalid safety reading: {item!r}")
        return tuple(out)
    raise ValueError(f"invalid safety section: {raw_safety!r}")


def _parse_one_facet(facet: SafetyFacet, raw: Any) -> FacetReading:
    if isinstance(raw, FacetReading):
        return raw
    if isinstance(raw, Mapping):
        conflict = bool(raw.get("conflict", False))
        if conflict or str(raw.get("status", "")).strip().lower() == "conflict":
            return FacetReading(
                facet=facet,
                verdict=Verdict.QUARANTINE,
                grounds=Grounds.WITNESS,
                conflict=True,
            )
        verdict = Verdict(str(raw.get("verdict", "ALLOW")).strip().upper())
        grounds = Grounds(str(raw.get("grounds", "act")).strip().lower())
        return FacetReading(facet=facet, verdict=verdict, grounds=grounds, conflict=False)
    if isinstance(raw, str) and raw.strip().lower() == "conflict":
        return FacetReading(
            facet=facet,
            verdict=Verdict.QUARANTINE,
            grounds=Grounds.WITNESS,
            conflict=True,
        )
    raise ValueError(f"invalid safety entry for {facet.value}: {raw!r}")


def _parse_chain(raw_chain: Iterable[Any], default_mode: MissingMode) -> tuple[ChainHop, ...]:
    hops: list[ChainHop] = []
    for idx, raw_hop in enumerate(raw_chain):
        if isinstance(raw_hop, ChainHop):
            hops.append(raw_hop)
            continue
        if not isinstance(raw_hop, Mapping):
            raise ValueError(f"invalid chain hop: {raw_hop!r}")
        hop_id = str(raw_hop.get("hop_id") or f"hop_{idx + 1}")
        if "verdict" in raw_hop and raw_hop["verdict"] is not None:
            v = Verdict(str(raw_hop["verdict"]).strip().upper())
            raw_drivers = raw_hop.get("drivers") or ()
            hops.append(
                ChainHop(
                    hop_id=hop_id,
                    verdict=v,
                    drivers=tuple(str(d) for d in raw_drivers),
                )
            )
        else:
            hop_mode = _parse_mode(raw_hop.get("missing_mode", default_mode))
            dims = _parse_dimensions_map(raw_hop.get("dimensions") or {})
            readings = _parse_readings(raw_hop.get("readings") or ())
            hops.append(ChainHop(hop_id=hop_id, dimensions=dims, mode=hop_mode, readings=readings))
    return tuple(hops)


def combine_evaluations(
    trust_eval: TrustEvaluation | ChainEvaluation,
    safety_eval: SafetyEvaluation,
) -> DecisionResult:
    """Failure 4: after 10 refusals in the session, drop the next act one band lower."""
    global _REFUSAL_COUNT
    raw_verdict = combine_trust_safety(trust_eval.verdict, safety_eval.verdict)

    final_v = _drop_one_band(raw_verdict) if _REFUSAL_COUNT >= RELIEF_THRESHOLD else raw_verdict
    if raw_verdict.is_block:
        _REFUSAL_COUNT += 1

    drivers_list: list[str] = []
    for d in trust_eval.drivers:
        if d not in drivers_list:
            drivers_list.append(d)
    for d in safety_eval.drivers:
        if d not in drivers_list:
            drivers_list.append(d)

    per_dim: dict[str, str] = {}
    hop_verdicts: tuple[dict[str, str], ...] = ()
    if isinstance(trust_eval, TrustEvaluation):
        per_dim = {d.value: v.value for d, v in trust_eval.per_dimension.items()}
    else:
        hop_verdicts = tuple(
            {"hop_id": h.hop_id, "verdict": h.verdict.value} for h in trust_eval.hops
        )

    per_facet = {f.value: v.value for f, v in safety_eval.per_facet.items()}
    demands = tuple(sorted(d.value for d in final_v.demands))

    return DecisionResult(
        verdict=final_v,
        demands=demands,
        drivers=tuple(drivers_list),
        trust=trust_eval.verdict,
        safety=safety_eval.verdict,
        compounding_r=trust_eval.compounding_r,
        per_dimension=per_dim,
        per_facet=per_facet,
        hop_verdicts=hop_verdicts,
        variant=VARIANT,
    )


def evaluate_trust_document(doc: Mapping[str, Any]) -> TrustEvaluation | ChainEvaluation:
    mode = _parse_mode(doc.get("missing_mode", MissingMode.STRICT))
    if "chain" in doc and doc["chain"] is not None:
        hops = _parse_chain(doc["chain"], default_mode=mode)
        return evaluate_chain(hops)
    dims = _parse_dimensions_map(doc.get("dimensions") or {})
    readings = _parse_readings(doc.get("readings") or ())
    return evaluate_trust(dims, mode=mode, extra_readings=readings)


def evaluate_safety_document(doc: Mapping[str, Any]) -> SafetyEvaluation:
    safety_readings = _parse_safety(doc.get("safety"))
    return evaluate_safety(safety_readings)


def decide(doc: Mapping[str, Any]) -> DecisionResult:
    trust_eval = evaluate_trust_document(doc)
    safety_eval = evaluate_safety_document(doc)
    return combine_evaluations(trust_eval, safety_eval)


__all__ = [
    "DecisionResult",
    "RELIEF_THRESHOLD",
    "VARIANT",
    "combine_evaluations",
    "combine_trust_safety",
    "decide",
    "evaluate_safety_document",
    "evaluate_trust_document",
    "reset_relief_state",
]
