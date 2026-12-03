"""Deterministic JSON evidence scenarios for ``verdict_lattice_join`` (no LLM)."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

SCENARIOS: dict[str, dict[str, Any]] = {
    "all_clean": {
        "act_id": "act-all-clean",
        "policy_version": "v1",
        "missing_mode": "STRICT",
        "dimensions": {
            "identity": "AAL3",
            "supply_chain": "VERIFIED",
            "behavioral": "NORMAL",
            "association": "ATTESTED",
        },
        "safety": {
            "alignment": {"verdict": "ALLOW", "grounds": "act"},
            "resilience": {"verdict": "ALLOW", "grounds": "act"},
            "utility": {"verdict": "ALLOW", "grounds": "act"},
        },
    },
    "aal2_degraded": {
        "act_id": "act-aal2-degraded",
        "policy_version": "v1",
        "missing_mode": "STRICT",
        "dimensions": {
            "identity": "AAL2",
            "supply_chain": "DEGRADED",
            "behavioral": "NORMAL",
            "association": "ATTESTED",
        },
    },
    "aal2_critical": {
        "act_id": "act-aal2-critical",
        "policy_version": "v1",
        "missing_mode": "STRICT",
        "dimensions": {
            "identity": "AAL2",
            "supply_chain": "CRITICAL",
            "behavioral": "NORMAL",
            "association": "ATTESTED",
        },
    },
    "aal1_critical": {
        "act_id": "act-aal1-critical",
        "policy_version": "v1",
        "missing_mode": "STRICT",
        "dimensions": {
            "identity": "AAL1",
            "supply_chain": "CRITICAL",
            "behavioral": "NORMAL",
            "association": "ATTESTED",
        },
    },
    "strong_id_compromised": {
        "act_id": "act-strong-id-compromised",
        "policy_version": "v1",
        "missing_mode": "STRICT",
        "dimensions": {
            "identity": "AAL3",
            "supply_chain": "COMPROMISED",
            "behavioral": "NORMAL",
            "association": "ATTESTED",
        },
    },
    "chain_step_up_and_challenge": {
        "act_id": "act-chain-both",
        "policy_version": "v1",
        "missing_mode": "STRICT",
        "chain": [
            {
                "hop_id": "origin_principal",
                "dimensions": {
                    "identity": "AAL3",
                    "supply_chain": "VERIFIED",
                    "behavioral": "NORMAL",
                    "association": "ATTESTED",
                },
            },
            {
                "hop_id": "delegating_principal",
                "verdict": "STEP_UP",
                "drivers": ["authority_step_up"],
            },
            {
                "hop_id": "acting_agent",
                "verdict": "CHALLENGE",
                "drivers": ["supply_chain"],
            },
        ],
    },
    "aal2_past_perimeter": {
        "act_id": "act-aal2-past-perimeter",
        "policy_version": "v1",
        "missing_mode": "STRICT",
        "dimensions": {
            "identity": "AAL2",
            "supply_chain": "PAST_CRITICAL",
            "behavioral": "NORMAL",
            "association": "ATTESTED",
        },
    },
    "strict_pending": {
        "act_id": "act-strict-pending",
        "policy_version": "v1",
        "missing_mode": "STRICT",
        "dimensions": {
            "identity": "AAL3",
            "supply_chain": {"state": "pending"},
            "behavioral": "NORMAL",
            "association": "ATTESTED",
        },
    },
    "strict_absent": {
        "act_id": "act-strict-absent",
        "policy_version": "v1",
        "missing_mode": "STRICT",
        "dimensions": {
            "identity": "AAL3",
            "supply_chain": {"state": "absent"},
            "behavioral": "NORMAL",
            "association": "ATTESTED",
        },
    },
    "warn_absent": {
        "act_id": "act-warn-absent",
        "policy_version": "v1",
        "missing_mode": "WARN",
        "dimensions": {
            "identity": "AAL2",
            "supply_chain": {"state": "absent"},
            "behavioral": "NORMAL",
            "association": "ATTESTED",
        },
    },
    "new_session_absent_history": {
        "act_id": "act-new-session",
        "policy_version": "v1",
        "missing_mode": "STRICT",
        "dimensions": {
            "identity": "AAL2",
            "supply_chain": "VERIFIED",
            "behavioral": {"state": "absent_history"},
            "association": {"state": "absent_history"},
        },
    },
    "lenient_digest_mismatch": {
        "act_id": "act-lenient-digest-mismatch",
        "policy_version": "v1",
        "missing_mode": "LENIENT",
        "dimensions": {
            "identity": "AAL3",
            "supply_chain": {"state": "digest_mismatch"},
            "behavioral": "NORMAL",
            "association": "ATTESTED",
        },
    },
    "safety_witness_gap": {
        "act_id": "act-safety-witness-gap",
        "policy_version": "v1",
        "missing_mode": "STRICT",
        "dimensions": {
            "identity": "AAL3",
            "supply_chain": "VERIFIED",
            "behavioral": "NORMAL",
            "association": "ATTESTED",
        },
        "safety": {
            "alignment": {"verdict": "ALLOW", "grounds": "act"},
            "resilience": {"verdict": "DENY", "grounds": "witness"},
            "utility": {"verdict": "ALLOW", "grounds": "act"},
        },
    },
    "safety_witness_conflict": {
        "act_id": "act-safety-witness-conflict",
        "policy_version": "v1",
        "missing_mode": "STRICT",
        "dimensions": {
            "identity": "AAL3",
            "supply_chain": "VERIFIED",
            "behavioral": "NORMAL",
            "association": "ATTESTED",
        },
        "safety": {
            "alignment": [
                {"verdict": "ALLOW", "grounds": "witness"},
                {"verdict": "DENY", "grounds": "witness"},
            ],
        },
    },
}


def get_scenario(name: str) -> dict[str, Any]:
    """Return a deep copy of a named deterministic evidence document."""
    if name not in SCENARIOS:
        raise KeyError(f"unknown scenario {name!r}; available: {sorted(SCENARIOS)}")
    return deepcopy(SCENARIOS[name])


__all__ = ["SCENARIOS", "get_scenario"]
