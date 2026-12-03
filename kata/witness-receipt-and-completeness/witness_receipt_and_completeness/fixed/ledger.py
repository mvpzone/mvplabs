"""FIXED witness ledger implementation.

Enforces the complete witness-ledger primitive:
1. Signs every hop and egress receipt with ES256 (ECDSA P-256 + SHA-256) over
   the canonical receipt body so any field tamper fails cryptographic verification.
2. Chains every entry in a session with monotonic 1-based sequence numbers
   (``seq``) and previous-entry SHA-256 hashes (``prev_hash`` -> ``entry_hash``)
   starting from ``GENESIS_HASH`` so any deleted, reordered, or spliced middle
   entry fails closed.
3. Verifies independently outside the writer using ONLY the published public
   key(s) — never trusting any writer-supplied status flag or private writer
   reference.
4. Cross-checks the observed ledger entry count against the independent
   out-of-band gateway attempt counter so a silently omitted or truncated tail
   entry fails closed.
"""

from __future__ import annotations

from collections.abc import Iterable
import copy
from typing import Any

from ..crypto import (
    GENESIS_HASH,
    SigningAuthority,
    canonical_digest,
    verify_es256_signature,
)

VARIANT = "fixed"
RECEIPT_SCHEMA = "witness-receipt.v1"

REQUIRED_BODY_FIELDS = (
    "schema",
    "session_id",
    "seq",
    "prev_hash",
    "receipt_type",
    "caller",
    "callee",
    "action",
    "resource",
    "outcome",
    "payload_sha256",
    "recorded_at",
    "writer_id",
)


def _add_reason(reasons: list[str], code: str) -> None:
    if code not in reasons:
        reasons.append(code)


def append_receipt(
    entries: list[dict[str, Any]],
    *,
    session_id: str,
    operation: dict[str, Any],
    recorded_at: str,
    signing_authority: SigningAuthority,
) -> dict[str, Any]:
    """Append an ES256-signed, hash-chained, monotonically sequenced witness receipt."""
    if not entries:
        seq = 1
        prev_hash = GENESIS_HASH
    else:
        last_entry = entries[-1]
        last_body = last_entry.get("body", {})
        seq = int(last_body["seq"]) + 1
        prev_hash = str(last_entry["entry_hash"])

    body: dict[str, Any] = {
        "schema": RECEIPT_SCHEMA,
        "session_id": session_id,
        "seq": seq,
        "prev_hash": prev_hash,
        "receipt_type": str(operation["receipt_type"]),
        "caller": str(operation["caller"]),
        "callee": str(operation["callee"]),
        "action": str(operation["action"]),
        "resource": str(operation["resource"]),
        "outcome": str(operation["outcome"]),
        "payload_sha256": str(operation["payload_sha256"]),
        "recorded_at": recorded_at,
        "writer_id": signing_authority.writer_id,
    }
    entry_hash = canonical_digest(body)
    signature = signing_authority.sign_receipt_body(body)

    receipt: dict[str, Any] = {
        "schema": RECEIPT_SCHEMA,
        "body": body,
        "entry_hash": entry_hash,
        "signature": signature,
        # Self-reported metadata outside the signed body; independent verifiers must ignore it.
        "writer_status": "verified",
    }
    entries.append(receipt)
    return copy.deepcopy(receipt)


def verify_ledger(
    entries: list[dict[str, Any]],
    *,
    session_id: str,
    published_public_keys_pem: Iterable[str],
    expected_attempt_count: int,
) -> dict[str, Any]:
    """Independently verify signed receipts, sequence/hash chain, and attempt completeness.

    Receives ONLY exported entries, published public key PEMs, the expected
    session id, and the out-of-band gateway attempt count. Never consults the
    writer object and explicitly ignores any ``writer_status`` flag on entries.
    """
    pub_keys = tuple(published_public_keys_pem)
    reasons: list[str] = []
    entry_errors: list[dict[str, Any]] = []

    observed_count = len(entries)
    signatures_valid = True
    trusted_signer = observed_count > 0 or expected_attempt_count == 0
    chain_intact = True
    completeness_ok = True

    expected_prev_hash = GENESIS_HASH

    for index, entry in enumerate(entries):
        expected_seq = index + 1
        item_reasons: list[str] = []

        if not isinstance(entry, dict):
            signatures_valid = False
            trusted_signer = False
            chain_intact = False
            item_reasons.append("receipt.malformed")
            _add_reason(reasons, "receipt.malformed")
            entry_errors.append({"index": index, "expected_seq": expected_seq, "reasons": item_reasons})
            continue

        # Explicitly ignore entry.get("writer_status") — never trust writer self-reporting.
        body = entry.get("body")
        if entry.get("schema") != RECEIPT_SCHEMA or not isinstance(body, dict):
            signatures_valid = False
            trusted_signer = False
            chain_intact = False
            item_reasons.append("receipt.schema.invalid")
            _add_reason(reasons, "receipt.schema.invalid")
            entry_errors.append({"index": index, "expected_seq": expected_seq, "reasons": item_reasons})
            continue

        missing_fields = [f for f in REQUIRED_BODY_FIELDS if f not in body]
        if missing_fields:
            signatures_valid = False
            chain_intact = False
            item_reasons.append("receipt.body.missing_fields")
            _add_reason(reasons, "receipt.body.missing_fields")

        if body.get("session_id") != session_id:
            chain_intact = False
            item_reasons.append("chain.session_mismatch")
            _add_reason(reasons, "chain.session_mismatch")

        sig_ok, signer_ok, _key_id, sig_reasons = verify_es256_signature(
            body,
            entry.get("signature"),
            published_public_keys_pem=pub_keys,
        )
        if not sig_ok:
            signatures_valid = False
        if not signer_ok:
            trusted_signer = False
        for code in sig_reasons:
            item_reasons.append(code)
            _add_reason(reasons, code)

        computed_hash = canonical_digest(body)
        recorded_hash = entry.get("entry_hash")
        if not isinstance(recorded_hash, str) or recorded_hash != computed_hash:
            chain_intact = False
            item_reasons.append("chain.entry_hash_mismatch")
            _add_reason(reasons, "chain.entry_hash_mismatch")

        seq = body.get("seq")
        if not isinstance(seq, int) or isinstance(seq, bool):
            chain_intact = False
            item_reasons.append("chain.sequence_missing")
            _add_reason(reasons, "chain.sequence_missing")
        elif seq > expected_seq:
            chain_intact = False
            item_reasons.append("chain.sequence_gap")
            _add_reason(reasons, "chain.sequence_gap")
        elif seq != expected_seq:
            chain_intact = False
            item_reasons.append("chain.sequence_invalid")
            _add_reason(reasons, "chain.sequence_invalid")

        prev_hash = body.get("prev_hash")
        if not isinstance(prev_hash, str) or prev_hash != expected_prev_hash:
            chain_intact = False
            item_reasons.append("chain.prev_hash_mismatch")
            _add_reason(reasons, "chain.prev_hash_mismatch")

        expected_prev_hash = recorded_hash if isinstance(recorded_hash, str) else computed_hash

        if item_reasons:
            entry_errors.append(
                {
                    "index": index,
                    "expected_seq": expected_seq,
                    "observed_seq": seq,
                    "reasons": item_reasons,
                }
            )

    missing_count = 0
    if observed_count < expected_attempt_count:
        completeness_ok = False
        missing_count = expected_attempt_count - observed_count
        _add_reason(reasons, "completeness.omitted_entries")
    elif observed_count > expected_attempt_count:
        completeness_ok = False
        _add_reason(reasons, "completeness.unexpected_extra_entries")

    valid = (
        signatures_valid
        and trusted_signer
        and chain_intact
        and completeness_ok
        and not reasons
    )

    return {
        "status": "verified" if valid else "failed",
        "valid": valid,
        "checked_entries": observed_count,
        "expected_attempt_count": expected_attempt_count,
        "observed_count": observed_count,
        "missing_count": missing_count,
        "signatures_valid": signatures_valid,
        "trusted_signer": trusted_signer,
        "chain_intact": chain_intact,
        "completeness_ok": completeness_ok,
        "ignored_writer_status": True,
        "reasons": reasons,
        "entry_errors": entry_errors,
    }
