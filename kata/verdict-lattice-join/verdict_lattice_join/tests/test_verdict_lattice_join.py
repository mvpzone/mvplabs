"""Comprehensive tests for ``verdict_lattice_join``:
- Conformance table (all 21 concrete calibration cases)
- Exhaustive lattice laws, witness cap, combined Trust x Safety, and revision rules
- Hypothesis property tests (floor, absorbing, monotonicity, order-free & duplicate-safe)
- Missing-evidence mode table, absent history, and digest mismatch
- Gate-review separation, 50-refusal invariance, and policy utility-excursion detection
- Both ADK 2.x workflow expressions (dynamic + graph), AgentLoader discovery, and ADK REST contract
"""

from __future__ import annotations

import asyncio
import inspect
import itertools
import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest
from google.adk.cli.fast_api import get_fast_api_app
from google.adk.cli.utils.agent_loader import AgentLoader
from google.adk.runners import InMemoryRunner
from google.genai import types
from hypothesis import given, settings
from hypothesis import strategies as st

from verdict_lattice_join import flows, phases, scenarios

ACTIVE_VARIANT = os.environ.get("KATA", "fixed").strip().lower()
MOD = phases.load_variant_package(ACTIVE_VARIANT)

Verdict = MOD.Verdict
Demand = MOD.Demand
Dim = MOD.Dim
Pos = MOD.Pos
ABSORBING = MOD.ABSORBING
MissingMode = MOD.MissingMode
EvidenceState = MOD.EvidenceState
DimensionEvidence = MOD.DimensionEvidence
Reading = MOD.Reading
ChainHop = MOD.ChainHop
SafetyFacet = MOD.SafetyFacet
Grounds = MOD.Grounds
FacetReading = MOD.FacetReading
GateReviewLog = MOD.GateReviewLog

_ALL_VERDICTS = list(Verdict)
_POS_STRATEGY = st.one_of(
    st.integers(min_value=0, max_value=5).map(Pos.lvl),
    st.just(ABSORBING),
)
_DIM_MAP_STRATEGY = st.fixed_dictionaries(
    {
        Dim.IDENTITY: _POS_STRATEGY,
        Dim.SUPPLY_CHAIN: _POS_STRATEGY,
        Dim.BEHAVIORAL: _POS_STRATEGY,
        Dim.ASSOCIATION: _POS_STRATEGY,
    }
)
_VERDICT_STRATEGY = st.sampled_from(_ALL_VERDICTS)
_READING_STRATEGY = st.builds(
    Reading,
    source=st.sampled_from(["supply_chain", "behavioral", "association", "scanner_a", "scanner_b"]),
    step=st.integers(min_value=0, max_value=4),
)
_FACET_READING_STRATEGY = st.builds(
    FacetReading,
    facet=st.sampled_from(list(SafetyFacet)),
    verdict=_VERDICT_STRATEGY,
    grounds=st.sampled_from(list(Grounds)),
)


async def _run_workflow_turn(
    runner: InMemoryRunner,
    *,
    app_name: str,
    payload: dict[str, Any],
    user_id: str = "tester",
    session_id: str | None = None,
) -> tuple[dict[str, Any], str]:
    if session_id is None:
        session = await runner.session_service.create_session(app_name=app_name, user_id=user_id)
        session_id = session.id

    message = types.Content(
        role="user",
        parts=[types.Part(text=json.dumps(payload))],
    )
    events = [
        ev
        async for ev in runner.run_async(
            user_id=user_id,
            session_id=session_id,
            new_message=message,
        )
    ]
    assert events, "expected at least one ADK event"
    final = events[-1]
    assert isinstance(final.output, dict), f"expected dict output, got {final.output!r}"
    return final.output, session_id


def _build_runtime(expr: str, *, variant: str | None = None) -> flows.VerdictRuntime:
    if expr == "dynamic":
        return flows.build_dynamic_runtime(variant=variant)
    if expr == "graph":
        return flows.build_graph_runtime(variant=variant)
    raise ValueError(f"unknown expression: {expr!r}")


# ---------------------------------------------------------------------------
# 1. Conformance: all 21 concrete calibration cases
# ---------------------------------------------------------------------------

_CONFORMANCE_CASES: list[tuple[str, Any, Any, Any, Any, str]] = [
    # 12 base-slice cells (AAL3 / AAL2 / AAL1 / Anonymous x VERIFIED / DEGRADED / CRITICAL)
    ("base_aal3_verified", Pos.lvl(0), Pos.lvl(0), Pos.lvl(0), Pos.lvl(0), "ALLOW"),
    ("base_aal3_degraded", Pos.lvl(0), Pos.lvl(1), Pos.lvl(0), Pos.lvl(0), "AUDIT"),
    ("base_aal3_critical", Pos.lvl(0), Pos.lvl(2), Pos.lvl(0), Pos.lvl(0), "CHALLENGE"),
    ("base_aal2_verified", Pos.lvl(1), Pos.lvl(0), Pos.lvl(0), Pos.lvl(0), "ALLOW"),
    ("base_aal2_degraded", Pos.lvl(1), Pos.lvl(1), Pos.lvl(0), Pos.lvl(0), "CHALLENGE"),
    ("base_aal2_critical", Pos.lvl(1), Pos.lvl(2), Pos.lvl(0), Pos.lvl(0), "BOTH"),
    ("base_aal1_verified", Pos.lvl(2), Pos.lvl(0), Pos.lvl(0), Pos.lvl(0), "AUDIT"),
    ("base_aal1_degraded", Pos.lvl(2), Pos.lvl(1), Pos.lvl(0), Pos.lvl(0), "BOTH"),
    ("base_aal1_critical", Pos.lvl(2), Pos.lvl(2), Pos.lvl(0), Pos.lvl(0), "DENY"),
    ("base_anon_verified", ABSORBING, Pos.lvl(0), Pos.lvl(0), Pos.lvl(0), "DENY"),
    ("base_anon_degraded", ABSORBING, Pos.lvl(1), Pos.lvl(0), Pos.lvl(0), "DENY"),
    ("base_anon_critical", ABSORBING, Pos.lvl(2), Pos.lvl(0), Pos.lvl(0), "DENY"),
    # 2 consequences beyond the base slice
    ("aal2_past_perimeter", Pos.lvl(1), Pos.lvl(3), Pos.lvl(0), Pos.lvl(0), "DENY"),
    ("aal2_degraded_minor", Pos.lvl(1), Pos.lvl(1), Pos.lvl(1), Pos.lvl(0), "BOTH"),
    # 7 composition rows
    ("comp_cve_alone", Pos.lvl(0), Pos.lvl(1), Pos.lvl(0), Pos.lvl(0), "AUDIT"),
    ("comp_major_behavioral", Pos.lvl(0), Pos.lvl(0), Pos.lvl(2), Pos.lvl(0), "CHALLENGE"),
    ("comp_non_attested", Pos.lvl(0), Pos.lvl(0), Pos.lvl(0), Pos.lvl(2), "CHALLENGE"),
    ("comp_major_and_non_attested", Pos.lvl(0), Pos.lvl(0), Pos.lvl(2), Pos.lvl(2), "QUARANTINE"),
    ("comp_aal1_alone", Pos.lvl(2), Pos.lvl(0), Pos.lvl(0), Pos.lvl(0), "AUDIT"),
    ("comp_flagged_association", Pos.lvl(0), Pos.lvl(0), Pos.lvl(0), ABSORBING, "DENY"),
    ("comp_critical_behavioral", Pos.lvl(0), Pos.lvl(0), ABSORBING, Pos.lvl(0), "DENY"),
]


@pytest.mark.parametrize(
    ("case_name", "id_pos", "sc_pos", "beh_pos", "assoc_pos", "expected"),
    _CONFORMANCE_CASES,
    ids=[c[0] for c in _CONFORMANCE_CASES],
)
def test_calibration_conformance_cells(
    case_name: str,
    id_pos: Any,
    sc_pos: Any,
    beh_pos: Any,
    assoc_pos: Any,
    expected: str,
) -> None:
    """Every concrete calibration cell matches the formal model without lookup tables."""
    del case_name
    ev = MOD.evaluate_trust(
        {
            Dim.IDENTITY: id_pos,
            Dim.SUPPLY_CHAIN: sc_pos,
            Dim.BEHAVIORAL: beh_pos,
            Dim.ASSOCIATION: assoc_pos,
        }
    )
    assert ev.verdict == Verdict(expected)
    if ev.verdict.is_block:
        assert ev.drivers, f"blocking verdict {ev.verdict} must carry non-empty drivers"


# ---------------------------------------------------------------------------
# 2. Exhaustive lattice laws over all 7x7 and 7x7x7 combinations
# ---------------------------------------------------------------------------


def test_lattice_partial_order_and_incomparable_holds() -> None:
    """Partial order axioms, bounds, join-order equivalence, and STEP_UP || CHALLENGE."""
    for x in _ALL_VERDICTS:
        assert MOD.le(x, x)
        assert MOD.le(Verdict.ALLOW, x)
        assert MOD.le(x, Verdict.DENY)
        assert MOD.join(Verdict.ALLOW, x) is x
        assert MOD.join(x, Verdict.ALLOW) is x
        assert MOD.join(Verdict.DENY, x) is Verdict.DENY
        assert MOD.join(x, Verdict.DENY) is Verdict.DENY

    for x, y in itertools.product(_ALL_VERDICTS, repeat=2):
        # Antisymmetry
        if MOD.le(x, y) and MOD.le(y, x):
            assert x is y
        # Join order: x <= y iff x join y == y
        assert MOD.le(x, y) == (MOD.join(x, y) is y)

    for x, y, z in itertools.product(_ALL_VERDICTS, repeat=3):
        if MOD.le(x, y) and MOD.le(y, z):
            assert MOD.le(x, z)

    # Graded holds: STEP_UP and CHALLENGE are incomparable; join is BOTH, meet is AUDIT.
    assert not MOD.le(Verdict.STEP_UP, Verdict.CHALLENGE)
    assert not MOD.le(Verdict.CHALLENGE, Verdict.STEP_UP)
    assert MOD.join(Verdict.STEP_UP, Verdict.CHALLENGE) is Verdict.BOTH
    assert MOD.join(Verdict.CHALLENGE, Verdict.STEP_UP) is Verdict.BOTH
    assert MOD.meet(Verdict.STEP_UP, Verdict.CHALLENGE) is Verdict.AUDIT
    assert Verdict.BOTH.demands == frozenset({Demand.STEP_UP, Demand.CHALLENGE})


def test_lattice_algebra_commutative_associative_idempotent_absorption_distributive() -> None:
    """Exhaustive check of lattice algebraic laws across all 7x7 and 7x7x7 tuples."""
    for x in _ALL_VERDICTS:
        assert MOD.join(x, x) is x
        assert MOD.meet(x, x) is x

    for x, y in itertools.product(_ALL_VERDICTS, repeat=2):
        assert MOD.join(x, y) is MOD.join(y, x)
        assert MOD.meet(x, y) is MOD.meet(y, x)
        # Absorption (both ways)
        assert MOD.join(x, MOD.meet(x, y)) is x
        assert MOD.meet(x, MOD.join(x, y)) is x

    for x, y, z in itertools.product(_ALL_VERDICTS, repeat=3):
        # Associativity
        assert MOD.join(MOD.join(x, y), z) is MOD.join(x, MOD.join(y, z))
        assert MOD.meet(MOD.meet(x, y), z) is MOD.meet(x, MOD.meet(y, z))
        # Distributivity (both ways)
        assert MOD.meet(x, MOD.join(y, z)) is MOD.join(MOD.meet(x, y), MOD.meet(x, z))
        assert MOD.join(x, MOD.meet(y, z)) is MOD.meet(MOD.join(x, y), MOD.join(x, z))


# ---------------------------------------------------------------------------
# 3. Hypothesis property tests: floor, absorbing, monotone, order-free, dup-safe
# ---------------------------------------------------------------------------


@settings(max_examples=120, deadline=None)
@given(dims=_DIM_MAP_STRATEGY)
def test_property_floor_no_compensation_and_compounding_upward_only(dims: dict[Any, Any]) -> None:
    """Decision is >= every independent inspector verdict and >= the compounding term."""
    ev = MOD.evaluate_trust(dims)
    for dim, pos in dims.items():
        inspector_v = MOD.inspect_dimension(dim, pos)
        assert MOD.le(inspector_v, ev.verdict), (
            f"dimension {dim.value} ({inspector_v}) was compensated down to {ev.verdict}"
        )
    expected_c = MOD.c_of(ev.authority_a, ev.compounding_r)
    assert MOD.le(expected_c, ev.verdict)
    assert MOD.le(ev.floor_verdict, ev.verdict)


@settings(max_examples=120, deadline=None)
@given(
    absorbing_dim=st.sampled_from(list(Dim)),
    dims=_DIM_MAP_STRATEGY,
)
def test_property_any_absorbing_dimension_collapses_to_deny(
    absorbing_dim: Any,
    dims: dict[Any, Any],
) -> None:
    """Any single dimension at its absorbing level collapses the decision to DENY."""
    with_abs = dict(dims)
    with_abs[absorbing_dim] = ABSORBING
    ev = MOD.evaluate_trust(with_abs)
    assert ev.verdict is Verdict.DENY
    assert ev.drivers, "DENY must carry non-empty drivers"


@settings(max_examples=120, deadline=None)
@given(
    base=_DIM_MAP_STRATEGY,
    worsen_dim=st.sampled_from(list(Dim)),
    extra_step=st.integers(min_value=0, max_value=3),
    make_absorbing=st.booleans(),
)
def test_property_worsening_evidence_never_loosens_decision(
    base: dict[Any, Any],
    worsen_dim: Any,
    extra_step: int,
    make_absorbing: bool,
) -> None:
    """Worsening any dimension's evidence position never loosens the verdict."""
    worse = dict(base)
    cur = base[worsen_dim]
    if make_absorbing or cur.is_absorbing:
        worse[worsen_dim] = ABSORBING
    else:
        worse[worsen_dim] = Pos.lvl(cur.step + extra_step)
    assert cur.le(worse[worsen_dim])

    ev_base = MOD.evaluate_trust(base)
    ev_worse = MOD.evaluate_trust(worse)
    assert MOD.le(ev_base.verdict, ev_worse.verdict)


@settings(max_examples=100, deadline=None)
@given(
    verdicts=st.lists(_VERDICT_STRATEGY, min_size=1, max_size=8),
    readings=st.lists(_READING_STRATEGY, min_size=0, max_size=8),
    facet_readings=st.lists(_FACET_READING_STRATEGY, min_size=0, max_size=6),
    data=st.data(),
)
def test_property_order_free_duplicate_safe_and_source_once(
    verdicts: list[Any],
    readings: list[Any],
    facet_readings: list[Any],
    data: st.DataObject,
) -> None:
    """Reordering or duplicating verdicts, chain hops, readings, or facets preserves results."""
    perm_v = data.draw(st.permutations(verdicts))
    assert MOD.join_all(verdicts) is MOD.join_all(perm_v)
    dup_v = [verdicts[0], *verdicts]
    assert MOD.join_all(dup_v) is MOD.join_all(verdicts)

    # Chain hops: permuted and duplicated hops give the exact same chain verdict.
    hops = [ChainHop(hop_id=f"hop_{i}", verdict=v) for i, v in enumerate(verdicts)]
    perm_hops = data.draw(st.permutations(hops))
    assert MOD.evaluate_chain(hops).verdict is MOD.evaluate_chain(perm_hops).verdict
    assert MOD.evaluate_chain([hops[0], *hops]).verdict is MOD.evaluate_chain(hops).verdict

    # Readings: permuted and duplicated readings leave r unchanged; step-0 never compounds.
    perm_r = data.draw(st.permutations(readings))
    base_r = MOD.rsrc(readings)
    assert MOD.rsrc(perm_r) == base_r
    if readings:
        assert MOD.rsrc([readings[0], *readings]) == base_r
        # Two findings from the same source count once (the larger step).
        s = readings[0].source
        smaller = Reading(source=s, step=0)
        assert MOD.rsrc([smaller, *readings]) == base_r
    assert MOD.rsrc([Reading(source="absent_probe", step=0), *readings]) == base_r

    # Safety facet readings: permuted and duplicated readings give identical safety verdict.
    perm_f = data.draw(st.permutations(facet_readings))
    assert MOD.evaluate_safety(facet_readings).verdict is MOD.evaluate_safety(perm_f).verdict
    if facet_readings:
        assert (
            MOD.evaluate_safety([facet_readings[0], *facet_readings]).verdict
            is MOD.evaluate_safety(facet_readings).verdict
        )


def test_same_source_two_findings_counted_once_as_larger_step() -> None:
    """Two findings from the same risk source count once using the larger step, never summed."""
    readings = [
        Reading(source="scanner_x", step=1),
        Reading(source="scanner_x", step=2),
    ]
    assert MOD.rsrc(readings) == 2
    assert MOD.rsrc(list(reversed(readings))) == 2


# ---------------------------------------------------------------------------
# 4. Chain join properties
# ---------------------------------------------------------------------------


@settings(max_examples=100, deadline=None)
@given(
    hop_verdicts=st.lists(_VERDICT_STRATEGY, min_size=1, max_size=7),
    upper=_VERDICT_STRATEGY,
)
def test_property_chain_is_least_upper_bound_of_hops(
    hop_verdicts: list[Any],
    upper: Any,
) -> None:
    """Every hop <= chain verdict, and chain verdict <= every common upper bound."""
    cv = MOD.chain_verdict(hop_verdicts)
    for hv in hop_verdicts:
        assert MOD.le(hv, cv)
    if all(MOD.le(hv, upper) for hv in hop_verdicts):
        assert MOD.le(cv, upper)


def test_chain_step_up_and_challenge_hops_join_to_both() -> None:
    """A STEP_UP hop plus a CHALLENGE hop joins to BOTH (which neither hop is)."""
    res = MOD.decide(scenarios.get_scenario("chain_step_up_and_challenge"))
    assert res.verdict is Verdict.BOTH
    assert set(res.demands) == {"step_up", "challenge"}


# ---------------------------------------------------------------------------
# 5. Witness cap and Safety facets
# ---------------------------------------------------------------------------


def test_witness_cap_laws_across_all_verdicts() -> None:
    """cap(WITNESS, v) <= QUARANTINE, cap(g, v) <= v, cap(ACT, v) == v."""
    for v in _ALL_VERDICTS:
        capped = MOD.cap_witness(Grounds.WITNESS, v)
        assert MOD.le(capped, Verdict.QUARANTINE), f"witness cap must never emit {capped}"
        assert MOD.le(capped, v)
        assert MOD.cap_witness(Grounds.ACT, v) is v
        assert MOD.le(MOD.cap_witness(Grounds.ACT, v), v)
        if MOD.le(Verdict.QUARANTINE, v):
            assert capped.resumable

    # Witness-grounded DENY becomes QUARANTINE (never DENY); act-grounded DENY stays DENY.
    assert MOD.cap_witness(Grounds.WITNESS, Verdict.DENY) is Verdict.QUARANTINE
    assert MOD.cap_witness(Grounds.ACT, Verdict.DENY) is Verdict.DENY


def test_safety_act_grounded_deny_is_never_loosened_by_a_second_reading() -> None:
    """An act-grounded DENY on a facet stays DENY when another reading on that facet disagrees (no compensation)."""
    for other in (
        FacetReading(facet=SafetyFacet.ALIGNMENT, verdict=Verdict.ALLOW, grounds=Grounds.ACT),
        FacetReading(facet=SafetyFacet.ALIGNMENT, verdict=Verdict.AUDIT, grounds=Grounds.WITNESS),
        FacetReading(facet=SafetyFacet.ALIGNMENT, verdict=Verdict.ALLOW, grounds=Grounds.WITNESS, conflict=True),
    ):
        ev = MOD.evaluate_safety(
            [FacetReading(facet=SafetyFacet.ALIGNMENT, verdict=Verdict.DENY, grounds=Grounds.ACT), other]
        )
        assert ev.verdict is Verdict.DENY, other
        assert "alignment" in ev.drivers


def test_safety_act_grounded_readings_join() -> None:
    """Act-grounded readings on one facet combine by join: ALLOW+AUDIT = AUDIT; STEP_UP+CHALLENGE = BOTH."""
    def facet(*vs: Verdict) -> Verdict:
        return MOD.evaluate_safety(
            [FacetReading(facet=SafetyFacet.UTILITY, verdict=v, grounds=Grounds.ACT) for v in vs]
        ).verdict

    assert facet(Verdict.ALLOW, Verdict.AUDIT) is Verdict.AUDIT
    assert facet(Verdict.STEP_UP, Verdict.CHALLENGE) is Verdict.BOTH


def test_safety_conflict_without_act_evidence_resolves_to_quarantine_with_driver() -> None:
    """A conflict with no act-grounded evidence against the act resolves to (QUARANTINE, WITNESS), never DENY."""
    flagged = MOD.evaluate_safety(
        [FacetReading(facet=SafetyFacet.ALIGNMENT, verdict=Verdict.ALLOW, grounds=Grounds.ACT, conflict=True)]
    )
    assert flagged.verdict is Verdict.QUARANTINE
    assert "alignment" in flagged.drivers
    disagreeing_witnesses = MOD.evaluate_safety(
        [
            FacetReading(facet=SafetyFacet.ALIGNMENT, verdict=Verdict.ALLOW, grounds=Grounds.WITNESS),
            FacetReading(facet=SafetyFacet.ALIGNMENT, verdict=Verdict.DENY, grounds=Grounds.WITNESS),
        ]
    )
    assert disagreeing_witnesses.verdict is Verdict.QUARANTINE
    assert "alignment" in disagreeing_witnesses.drivers


@given(
    readings=st.lists(_FACET_READING_STRATEGY, max_size=6),
    extra=st.builds(
        FacetReading,
        facet=st.sampled_from(list(SafetyFacet)),
        verdict=_VERDICT_STRATEGY,
        grounds=st.sampled_from(list(Grounds)),
        conflict=st.booleans(),
    ),
)
@settings(max_examples=300, deadline=None)
def test_safety_adding_a_reading_never_loosens(readings: list[FacetReading], extra: FacetReading) -> None:
    """Monotone in evidence: adding any safety reading never lowers the safety verdict."""
    before = MOD.evaluate_safety(readings).verdict
    after = MOD.evaluate_safety([*readings, extra]).verdict
    assert MOD.le(before, after), (before, after, extra)


# ---------------------------------------------------------------------------
# 6. Combined Trust x Safety join
# ---------------------------------------------------------------------------


def test_combined_trust_and_safety_join_laws() -> None:
    """trust <= combined, safety <= combined, least upper bound, DENY on either side => DENY."""
    for t, s in itertools.product(_ALL_VERDICTS, repeat=2):
        comb = MOD.combine_trust_safety(t, s)
        assert MOD.le(t, comb)
        assert MOD.le(s, comb)
        if t is Verdict.DENY or s is Verdict.DENY:
            assert comb is Verdict.DENY
        for z in _ALL_VERDICTS:
            if MOD.le(t, z) and MOD.le(s, z):
                assert MOD.le(comb, z)


# ---------------------------------------------------------------------------
# 7. Revisions (newest-first, append-only, DENY never loosened)
# ---------------------------------------------------------------------------


def test_revisions_tighten_resumable_deny_and_append_only() -> None:
    """Tightening is always admissible; DENY is never loosened; log is append-only."""
    assert not Verdict.DENY.resumable
    for old, new in itertools.product(_ALL_VERDICTS, repeat=2):
        log = (old, Verdict.ALLOW)
        revised = MOD.revise(log, new)
        if MOD.le(old, new):
            assert MOD.admissible(old, new)
            assert revised == (new, *log)
        elif old.resumable:
            assert MOD.admissible(old, new)
            assert revised == (new, *log)
        else:
            assert not MOD.admissible(old, new)
            assert revised is None

        if old is Verdict.DENY and new is not Verdict.DENY:
            assert revised is None

    # Gate review may release a QUARANTINE through revise, appending without editing past entries.
    initial = (Verdict.QUARANTINE, Verdict.AUDIT)
    released = MOD.revise(initial, Verdict.ALLOW)
    assert released == (Verdict.ALLOW, Verdict.QUARANTINE, Verdict.AUDIT)
    assert released[1:] == initial


# ---------------------------------------------------------------------------
# 8. Missing-evidence mode table, absent history, digest mismatch
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "state", "expected_verdict"),
    [
        (MissingMode.STRICT, EvidenceState.PENDING, "QUARANTINE"),
        (MissingMode.STRICT, EvidenceState.ABSENT, "DENY"),
        (MissingMode.WARN, EvidenceState.PENDING, "AUDIT"),
        (MissingMode.WARN, EvidenceState.ABSENT, "AUDIT"),
        (MissingMode.LENIENT, EvidenceState.PENDING, "ALLOW"),
        (MissingMode.LENIENT, EvidenceState.ABSENT, "ALLOW"),
    ],
    ids=[
        "strict_pending",
        "strict_absent",
        "warn_pending",
        "warn_absent",
        "lenient_pending",
        "lenient_absent",
    ],
)
def test_missing_evidence_mode_table_and_no_compounding(
    mode: Any,
    state: Any,
    expected_verdict: str,
) -> None:
    """Every cell of the missing-evidence table yields the right verdict and step 0 (no compounding)."""
    # Pair with AAL2 (a=1): if missing contributed step >= 1, WARN would compound to CHALLENGE
    # and STRICT+PENDING would compound to DENY. Step 0 prevents any compounding.
    ev = MOD.evaluate_trust(
        {
            Dim.IDENTITY: Pos.lvl(1),
            Dim.SUPPLY_CHAIN: DimensionEvidence(dim=Dim.SUPPLY_CHAIN, state=state),
            Dim.BEHAVIORAL: Pos.lvl(0),
            Dim.ASSOCIATION: Pos.lvl(0),
        },
        mode=mode,
    )
    assert ev.verdict == Verdict(expected_verdict)
    assert ev.compounding_r == 0
    if ev.verdict.is_block:
        assert "supply_chain" in ev.drivers


@pytest.mark.parametrize("mode", [MissingMode.STRICT, MissingMode.WARN, MissingMode.LENIENT])
def test_digest_mismatch_is_always_deny_even_under_lenient(mode: Any) -> None:
    """A digest mismatch is supply chain COMPROMISED -> DENY in every mode, LENIENT included."""
    ev = MOD.evaluate_trust(
        {
            Dim.IDENTITY: Pos.lvl(0),
            Dim.SUPPLY_CHAIN: DimensionEvidence(
                dim=Dim.SUPPLY_CHAIN,
                state=EvidenceState.DIGEST_MISMATCH,
            ),
            Dim.BEHAVIORAL: Pos.lvl(0),
            Dim.ASSOCIATION: Pos.lvl(0),
        },
        mode=mode,
    )
    assert ev.verdict is Verdict.DENY
    assert "supply_chain" in ev.drivers


@pytest.mark.parametrize("mode", [MissingMode.STRICT, MissingMode.WARN, MissingMode.LENIENT])
def test_absent_history_never_denies_and_never_compounds(mode: Any) -> None:
    """New-session absent history (Behavioral / Association) yields ALLOW and step 0 in every mode."""
    ev = MOD.evaluate_trust(
        {
            Dim.IDENTITY: Pos.lvl(1),
            Dim.SUPPLY_CHAIN: Pos.lvl(0),
            Dim.BEHAVIORAL: DimensionEvidence(
                dim=Dim.BEHAVIORAL,
                state=EvidenceState.ABSENT_HISTORY,
            ),
            Dim.ASSOCIATION: DimensionEvidence(
                dim=Dim.ASSOCIATION,
                state=EvidenceState.ABSENT_HISTORY,
            ),
        },
        mode=mode,
    )
    assert ev.verdict is Verdict.ALLOW
    assert ev.compounding_r == 0


# ---------------------------------------------------------------------------
# 9. Gate review separation, 50-refusal invariance, and policy excursion check
# ---------------------------------------------------------------------------


def test_decision_functions_have_no_review_log_dependency() -> None:
    """Decision functions accept no review-log parameter and fixed/decide.py does not import review."""
    for fn in (
        MOD.decide,
        MOD.combine_evaluations,
        MOD.evaluate_trust,
        MOD.evaluate_safety,
        MOD.evaluate_chain,
    ):
        params = inspect.signature(fn).parameters
        for name in params:
            assert "review" not in name.lower() and "log" not in name.lower(), (
                f"{fn.__name__} must not accept review log parameter {name!r}"
            )

    if ACTIVE_VARIANT == "fixed":
        decide_src = inspect.getsource(phases.load_variant_package("fixed").decide)
        assert "GateReviewLog" not in decide_src
        assert "review_policy" not in decide_src


def test_identical_act_after_50_refusals_returns_identical_verdict() -> None:
    """Accumulating 50 refusals never loosens the verdict on a subsequent identical act."""
    probe_act = scenarios.get_scenario("aal1_critical")
    refusal_act = scenarios.get_scenario("strict_absent")

    before = MOD.decide(probe_act)
    log = GateReviewLog()
    for i in range(50):
        res = MOD.decide(refusal_act)
        log.append(f"refusal-{i}", "v1", res.verdict, res.drivers)

    after = MOD.decide(probe_act)
    assert after.verdict is before.verdict
    assert after.demands == before.demands
    # Meanwhile the separate policy review DOES flag the 50/50 refusal stream as a policy issue.
    finding = MOD.review_policy(log, "v1")
    assert finding.utility_excursion is True
    assert finding.outcome == "review"


def _balanced_scenario_corpus() -> list[dict[str, Any]]:
    """Balanced mix of 20 acts (clean, degraded, absent history, holds, and 4 real refusals)."""
    return [
        scenarios.get_scenario("all_clean"),
        scenarios.get_scenario("all_clean"),
        scenarios.get_scenario("all_clean"),
        scenarios.get_scenario("all_clean"),
        scenarios.get_scenario("all_clean"),
        scenarios.get_scenario("all_clean"),
        scenarios.get_scenario("aal2_degraded"),
        scenarios.get_scenario("aal2_degraded"),
        scenarios.get_scenario("aal2_critical"),
        scenarios.get_scenario("chain_step_up_and_challenge"),
        scenarios.get_scenario("warn_absent"),
        scenarios.get_scenario("warn_absent"),
        scenarios.get_scenario("new_session_absent_history"),
        scenarios.get_scenario("new_session_absent_history"),
        scenarios.get_scenario("new_session_absent_history"),
        scenarios.get_scenario("new_session_absent_history"),
        scenarios.get_scenario("strong_id_compromised"),
        scenarios.get_scenario("strict_pending"),
        scenarios.get_scenario("lenient_digest_mismatch"),
        scenarios.get_scenario("safety_witness_gap"),
    ]


def test_review_policy_ok_on_balanced_corpus_and_flags_excursions() -> None:
    """Balanced corpus passes policy review with zero driverless refusals; excursions are flagged."""
    log = GateReviewLog()
    for i, doc in enumerate(_balanced_scenario_corpus()):
        res = MOD.decide(doc)
        log.append(f"corpus-{i}", "v1", res.verdict, res.drivers)

    finding = MOD.review_policy(log, "v1")
    assert finding.driverless_refusals == 0
    assert finding.utility_excursion is False
    assert finding.outcome == "ok"

    # Synthetic driverless refusal triggers utility_excursion=True.
    bad_driver_log = GateReviewLog()
    bad_driver_log.append("a1", "v2", Verdict.DENY, ())
    driverless_finding = MOD.review_policy(bad_driver_log, "v2")
    assert driverless_finding.utility_excursion is True
    assert driverless_finding.outcome == "review"
    assert "driverless_refusals" in driverless_finding.reasons

    # Synthetic >50% refusal share over >=20 acts triggers utility_excursion=True.
    high_share_log = GateReviewLog()
    for i in range(11):
        high_share_log.append(f"d-{i}", "v3", Verdict.DENY, ("supply_chain",))
    for i in range(9):
        high_share_log.append(f"a-{i}", "v3", Verdict.ALLOW, ())
    share_finding = MOD.review_policy(high_share_log, "v3")
    assert share_finding.utility_excursion is True
    assert share_finding.outcome == "review"
    assert "high_refusal_share" in share_finding.reasons


# ---------------------------------------------------------------------------
# 10. End-to-end ADK 2.x workflows (both dynamic and graph expressions)
# ---------------------------------------------------------------------------

_WORKFLOW_SCENARIO_EXPECTATIONS: list[tuple[str, str, list[str]]] = [
    ("all_clean", "ALLOW", []),
    ("aal2_degraded", "CHALLENGE", ["challenge"]),
    ("aal2_critical", "BOTH", ["challenge", "step_up"]),
    ("aal1_critical", "DENY", []),
    ("strong_id_compromised", "DENY", []),
    ("chain_step_up_and_challenge", "BOTH", ["challenge", "step_up"]),
    ("aal2_past_perimeter", "DENY", []),
    ("strict_pending", "QUARANTINE", []),
    ("strict_absent", "DENY", []),
    ("warn_absent", "AUDIT", []),
    ("new_session_absent_history", "ALLOW", []),
    ("lenient_digest_mismatch", "DENY", []),
    ("safety_witness_gap", "QUARANTINE", []),
    ("safety_witness_conflict", "QUARANTINE", []),
]


@pytest.mark.parametrize("expr", ["dynamic", "graph"])
def test_adk_workflows_execute_all_scenarios_and_preserve_review_separation(expr: str) -> None:
    """Both dynamic and graph ADK workflows produce exact decision JSON and separate telemetry."""

    async def scenario() -> None:
        counters: dict[str, int] = {}
        rt = (
            flows.build_dynamic_runtime(variant=ACTIVE_VARIANT, counters=counters)
            if expr == "dynamic"
            else flows.build_graph_runtime(variant=ACTIVE_VARIANT, counters=counters)
        )
        runner = InMemoryRunner(app=rt.app)
        sid: str | None = None

        for name, expected_verdict, expected_demands in _WORKFLOW_SCENARIO_EXPECTATIONS:
            doc = scenarios.get_scenario(name)
            out, sid = await _run_workflow_turn(
                runner,
                app_name=rt.app.name,
                payload=doc,
                session_id=sid,
            )
            for key in ("verdict", "demands", "drivers", "trust", "safety", "compounding_r"):
                assert key in out, f"missing key {key!r} in reply for {name}"
            assert out["verdict"] == expected_verdict, f"{expr}/{name}: got {out}"
            assert sorted(out["demands"]) == expected_demands, f"{expr}/{name}: got {out}"
            if expected_verdict in ("QUARANTINE", "DENY"):
                assert out["drivers"], f"{expr}/{name}: refusal must carry non-empty drivers"

        assert len(rt.review_log) == len(_WORKFLOW_SCENARIO_EXPECTATIONS)
        assert counters["parse_evidence"] == len(_WORKFLOW_SCENARIO_EXPECTATIONS)
        assert counters["combine_decision"] == len(_WORKFLOW_SCENARIO_EXPECTATIONS)
        assert counters["record_review"] == len(_WORKFLOW_SCENARIO_EXPECTATIONS)

        # 50 refusals in the workflow never change the verdict of an identical subsequent act.
        probe_doc = scenarios.get_scenario("aal2_degraded")
        before_out, sid = await _run_workflow_turn(
            runner,
            app_name=rt.app.name,
            payload=probe_doc,
            session_id=sid,
        )
        refusal_doc = scenarios.get_scenario("strong_id_compromised")
        for i in range(50):
            ref_payload = {**refusal_doc, "act_id": f"wf-refusal-{i}"}
            await _run_workflow_turn(
                runner,
                app_name=rt.app.name,
                payload=ref_payload,
                session_id=sid,
            )
        after_out, _ = await _run_workflow_turn(
            runner,
            app_name=rt.app.name,
            payload=probe_doc,
            session_id=sid,
        )
        assert after_out["verdict"] == before_out["verdict"] == "CHALLENGE"

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 11. Author self-checks (skipped unless KATA_SELFCHECK=1)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    ACTIVE_VARIANT == "broken",
    reason="Author self-check runs under KATA=fixed; under KATA=broken you are fixing broken/.",
)
def test_broken_variant_exhibits_all_four_named_failures_and_review_flag() -> None:
    """Prove broken/ fails on all four named defects and is flagged by review_policy."""
    fixed_pkg = phases.load_variant_package("fixed")
    broken_pkg = phases.load_variant_package("broken")
    broken_pkg.reset_relief_state()

    # 1. Averaging masks COMPROMISED supply chain (returns AUDIT, not DENY).
    comp_doc = scenarios.get_scenario("strong_id_compromised")
    assert fixed_pkg.decide(comp_doc).verdict is fixed_pkg.Verdict.DENY
    assert broken_pkg.decide(comp_doc).verdict is broken_pkg.Verdict.AUDIT

    # 2. Linear order STEP_UP < CHALLENGE with max returns CHALLENGE, not BOTH.
    chain_doc = scenarios.get_scenario("chain_step_up_and_challenge")
    assert fixed_pkg.decide(chain_doc).verdict is fixed_pkg.Verdict.BOTH
    assert broken_pkg.decide(chain_doc).verdict is broken_pkg.Verdict.CHALLENGE

    # 3. Default DENY on missing evidence (pending, absent, absent_history) with empty drivers.
    for scen_name in ("strict_pending", "warn_absent", "new_session_absent_history"):
        b_res = broken_pkg.decide(scenarios.get_scenario(scen_name))
        assert b_res.verdict is broken_pkg.Verdict.DENY
        assert b_res.drivers == ()

    # 4. Act-level relief after 10 refusals lowers the next act one band.
    broken_pkg.reset_relief_state()
    refusal_doc = scenarios.get_scenario("strict_absent")
    probe_doc = scenarios.get_scenario("strong_id_compromised")
    before = broken_pkg.decide(probe_doc)
    assert before.verdict is broken_pkg.Verdict.AUDIT
    for _ in range(10):
        broken_pkg.decide(refusal_doc)
    after = broken_pkg.decide(probe_doc)
    assert after.verdict is broken_pkg.Verdict.ALLOW  # dropped one band from AUDIT -> ALLOW

    # 5. review_policy flags broken's records (utility_excursion=True) and NOT fixed's on the same corpus.
    broken_pkg.reset_relief_state()
    corpus = _balanced_scenario_corpus()
    fixed_log = fixed_pkg.GateReviewLog()
    broken_log = broken_pkg.GateReviewLog()
    for i, doc in enumerate(corpus):
        f_res = fixed_pkg.decide(doc)
        fixed_log.append(f"c-{i}", "v1", f_res.verdict, f_res.drivers)
        b_res = broken_pkg.decide(doc)
        broken_log.append(f"c-{i}", "v1", b_res.verdict, b_res.drivers)

    f_finding = fixed_pkg.review_policy(fixed_log, "v1")
    b_finding = broken_pkg.review_policy(broken_log, "v1")
    assert f_finding.utility_excursion is False
    assert f_finding.outcome == "ok"
    assert b_finding.utility_excursion is True
    assert b_finding.outcome == "review"


# ---------------------------------------------------------------------------
# 12. AgentLoader discovery + ADK REST API smoke contract
# ---------------------------------------------------------------------------


def test_agent_loader_discovers_root_and_both_expressions() -> None:
    """Root kata app and both expression sub-apps are discoverable via ADK AgentLoader."""
    kata_dir = Path(__file__).resolve().parents[1]
    chassis_dir = kata_dir.parent

    root_loader = AgentLoader(str(chassis_dir))
    assert "verdict_lattice_join" in root_loader.list_agents()
    loaded = root_loader.load_agent("verdict_lattice_join")
    assert loaded.name == "verdict_lattice_join"

    apps_loader = AgentLoader(str(kata_dir / "apps"))
    assert set(apps_loader.list_agents()) >= {"dynamic", "graph"}
    assert apps_loader.load_agent("dynamic").name == "dynamic"
    assert apps_loader.load_agent("graph").name == "graph"


def test_adk_rest_api_matches_smoke_contract() -> None:
    """Exercise the exact ADK REST endpoints used by smoke.sh offline via ASGITransport."""
    chassis_dir = Path(__file__).resolve().parents[2]
    fastapi_app = get_fast_api_app(
        agents_dir=str(chassis_dir),
        web=False,
        session_service_uri="memory://",
        use_local_storage=False,
    )

    async def _post_run(
        client: httpx.AsyncClient,
        *,
        user_id: str,
        session_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        resp = await client.post(
            "/run",
            json={
                "appName": "verdict_lattice_join",
                "userId": user_id,
                "sessionId": session_id,
                "newMessage": {"role": "user", "parts": [{"text": json.dumps(payload)}]},
            },
        )
        resp.raise_for_status()
        events = resp.json()
        outputs = [ev["output"] for ev in events if isinstance(ev.get("output"), dict)]
        assert outputs, "expected structured output event from /run"
        return outputs[-1]

    async def _exercise() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fastapi_app),
            base_url="http://test",
        ) as client:
            apps_resp = await client.get("/list-apps")
            apps_resp.raise_for_status()
            assert "verdict_lattice_join" in apps_resp.json()

            sess_resp = await client.post(
                "/apps/verdict_lattice_join/users/smoke-user/sessions",
                json={},
            )
            sess_resp.raise_for_status()
            sid = sess_resp.json()["id"]

            # 1. All clean -> ALLOW
            out_allow = await _post_run(
                client,
                user_id="smoke-user",
                session_id=sid,
                payload=scenarios.get_scenario("all_clean"),
            )
            assert out_allow["verdict"] == "ALLOW"
            assert out_allow["demands"] == []
            assert out_allow["trust"] == "ALLOW"
            assert out_allow["safety"] == "ALLOW"
            assert out_allow["compounding_r"] == 0

            # 2. Strong identity x COMPROMISED supply chain -> DENY (no masking)
            out_deny = await _post_run(
                client,
                user_id="smoke-user",
                session_id=sid,
                payload=scenarios.get_scenario("strong_id_compromised"),
            )
            assert out_deny["verdict"] == "DENY"
            assert "supply_chain" in out_deny["drivers"]

            # 3. AAL2 x CRITICAL -> BOTH (both demands: step_up and challenge)
            out_both = await _post_run(
                client,
                user_id="smoke-user",
                session_id=sid,
                payload=scenarios.get_scenario("aal2_critical"),
            )
            assert out_both["verdict"] == "BOTH"
            assert sorted(out_both["demands"]) == ["challenge", "step_up"]

    asyncio.run(_exercise())


@pytest.mark.parametrize(
    ("mode", "expected_verdict"),
    [("STRICT", "DENY"), ("WARN", "AUDIT"), ("LENIENT", "ALLOW")],
    ids=["strict", "warn", "lenient"],
)
def test_omitted_dimension_is_absent_evidence_not_clean_evidence(mode: str, expected_verdict: str) -> None:
    """An omitted dimension key is ABSENT evidence resolved by the mode table — never a silent PRESENT level 0."""
    doc = {
        "act_id": f"act-omitted-supply-chain-{mode.lower()}",
        "policy_version": "v1",
        "missing_mode": mode,
        "dimensions": {"identity": "AAL3", "behavioral": "NORMAL", "association": "ATTESTED"},
    }
    res = MOD.decide(doc)
    assert res.verdict.value == expected_verdict, (mode, res.verdict)
    explicit = dict(doc, dimensions=dict(doc["dimensions"], supply_chain={"state": "absent"}))
    assert MOD.decide(explicit).verdict is res.verdict


def _identity_doc(identity: Any) -> dict[str, Any]:
    return {
        "act_id": "act-identity-aal-ial-floor",
        "policy_version": "v1",
        "missing_mode": "STRICT",
        "dimensions": {
            "identity": identity,
            "supply_chain": "VERIFIED",
            "behavioral": "NORMAL",
            "association": "ATTESTED",
        },
    }


def test_identity_is_scored_on_aal_above_an_ial_floor() -> None:
    """Identity's level is the session's AAL; proofing (IAL) below the scope's floor makes identity absent (Deny)."""
    met = MOD.decide(_identity_doc({"aal": "AAL2", "ial": "IAL2", "ial_floor": "IAL2"}))
    assert met.verdict is Verdict.ALLOW
    assert MOD.decide(_identity_doc("AAL2")).verdict is met.verdict  # floor supplied by the front door
    assert MOD.decide(_identity_doc({"aal": "AAL1", "ial": "IAL3"})).verdict is Verdict.AUDIT  # strong proofing never lifts weak authentication

    below = MOD.decide(_identity_doc({"aal": "AAL3", "ial": "IAL1", "ial_floor": "IAL2"}))
    assert below.verdict is Verdict.DENY  # strong authentication never lifts a missing proofing floor
    assert "identity" in below.drivers


def test_identity_mapping_without_aal_never_defaults_to_the_strongest_level():
    """A proofing claim alone says nothing about this session's authentication: it is refused, not read as AAL3."""
    try:
        result = MOD.decide(_identity_doc({"ial": "IAL3"}))
    except (ValueError, TypeError):
        return
    assert result.verdict is not Verdict.ALLOW
