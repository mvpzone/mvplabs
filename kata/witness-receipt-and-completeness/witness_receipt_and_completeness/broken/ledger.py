"""BROKEN witness ledger implementation — the exercise starting point.

Intentionally exhibits the failures the primitive solves:
1. Writes unsigned records with random UUIDs and no per-session monotonic
   sequence numbers or previous-entry hash chain.
2. Stamps a self-reported ``writer_status="verified"`` flag and trusts that
   flag during audit instead of independently verifying an ES256 signature
   against a published public key.
3. Performs no sequence/hash-chain check, so deleting record #3 out of 5
   passes every audit query without error.
4. Performs no out-of-band attempt-count cross-check, so truncating the final
   record (record #5 out of 5) passes every audit query without error.

Exercise: implement the primitive here until
``KATA=broken uv run pytest -q witness_receipt_and_completeness`` passes,
without editing any test file.
"""

from __future__ import annotations

from collections.abc import Iterable
import copy
from typing import Any
import uuid

from ..crypto import SigningAuthority

VARIANT = "broken"
RECEIPT_SCHEMA = "unsigned-record.v0"


def append_receipt(
    entries: list[dict[str, Any]],
    *,
    session_id: str,
    operation: dict[str, Any],
    recorded_at: str,
    signing_authority: SigningAuthority,
) -> dict[str, Any]:
    """BROKEN: appends an unsigned record with a random UUID and no sequence or hash chain."""
    del signing_authority
    record: dict[str, Any] = {
        "schema": RECEIPT_SCHEMA,
        "record_id": str(uuid.uuid4()),
        "body": {
            "session_id": session_id,
            "receipt_type": operation["receipt_type"],
            "caller": operation["caller"],
            "callee": operation["callee"],
            "action": operation["action"],
            "resource": operation["resource"],
            "outcome": operation["outcome"],
            "payload_sha256": operation["payload_sha256"],
            "recorded_at": recorded_at,
        },
        "signature": None,
        "writer_status": "verified",
    }
    entries.append(record)
    return copy.deepcopy(record)


def verify_ledger(
    entries: list[dict[str, Any]],
    *,
    session_id: str,
    published_public_keys_pem: Iterable[str],
    expected_attempt_count: int,
) -> dict[str, Any]:
    """BROKEN: trusts the writer's self-reported status flag without crypto, chain, or count checks."""
    del session_id, published_public_keys_pem
    observed_count = len(entries)
    all_marked_ok = all(
        isinstance(entry, dict) and entry.get("writer_status") == "verified"
        for entry in entries
    )
    return {
        "status": "verified" if all_marked_ok else "failed",
        "valid": all_marked_ok,
        "checked_entries": observed_count,
        "expected_attempt_count": expected_attempt_count,
        "observed_count": observed_count,
        "missing_count": 0,
        "signatures_valid": all_marked_ok,
        "trusted_signer": False,
        "chain_intact": all_marked_ok,
        "completeness_ok": all_marked_ok,
        "ignored_writer_status": False,
        "reasons": [] if all_marked_ok else ["writer_status.not_verified"],
        "entry_errors": [],
    }
