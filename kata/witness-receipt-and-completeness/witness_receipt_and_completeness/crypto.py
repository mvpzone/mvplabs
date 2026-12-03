"""ES256 (ECDSA P-256 + SHA-256) receipt signing and independent public-key verification.

Production deployments hold the signing key in a managed KMS and publish the
public key via a discovery endpoint; the receipt schema, hash chain, and
standalone verification logic remain identical.
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

SIG_ALG = "ES256"
GENESIS_HASH = "sha256:" + ("0" * 64)


def canonical_json_bytes(payload: Any) -> bytes:
    """Serialize ``payload`` to deterministic sorted-key UTF-8 JSON bytes."""
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    """Return lowercase hex SHA-256 digest of ``data``."""
    return hashlib.sha256(data).hexdigest()


def sha256_prefixed(data: bytes) -> str:
    """Return a ``sha256:<hex>`` content digest string."""
    return f"sha256:{sha256_hex(data)}"


def canonical_digest(payload: Any) -> str:
    """Return ``sha256:<hex>`` over ``canonical_json_bytes(payload)``."""
    return sha256_prefixed(canonical_json_bytes(payload))


def public_key_id(public_key: ec.EllipticCurvePublicKey) -> str:
    """Derive a short deterministic key identifier from the SPKI DER bytes."""
    der = public_key.public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return hashlib.sha256(der).hexdigest()[:16]


def load_public_key_pem(pem: str) -> ec.EllipticCurvePublicKey:
    """Parse a PEM-encoded EC P-256 public key."""
    key = serialization.load_pem_public_key(pem.encode("ascii"))
    if not isinstance(key, ec.EllipticCurvePublicKey):
        raise ValueError("Expected an EC public key")
    return key


class SigningAuthority:
    """Local ES256 witness signer holding the private key in memory (no disk or network)."""

    def __init__(
        self,
        *,
        writer_id: str = "witness-gateway-signer",
        private_key: ec.EllipticCurvePrivateKey | None = None,
    ) -> None:
        self._writer_id = writer_id
        self._private_key = private_key or ec.generate_private_key(ec.SECP256R1())
        self._public_key = self._private_key.public_key()
        self._public_key_pem = self._public_key.public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode("ascii")
        self._key_id = public_key_id(self._public_key)

    @property
    def writer_id(self) -> str:
        return self._writer_id

    @property
    def key_id(self) -> str:
        return self._key_id

    @property
    def public_key_pem(self) -> str:
        """Published SPKI PEM public key distributed to independent verifiers."""
        return self._public_key_pem

    def published_key_document(self) -> dict[str, str]:
        """Return the public key metadata an external verifier uses without the writer."""
        return {
            "alg": SIG_ALG,
            "writer_id": self._writer_id,
            "key_id": self._key_id,
            "public_key_pem": self._public_key_pem,
        }

    def sign_receipt_body(self, body: dict[str, Any]) -> dict[str, str]:
        """Return a detached ES256 signature block over ``canonical_json_bytes(body)``."""
        raw_sig = self._private_key.sign(
            canonical_json_bytes(body),
            ec.ECDSA(hashes.SHA256()),
        )
        return {
            "alg": SIG_ALG,
            "writer_id": self._writer_id,
            "key_id": self._key_id,
            "sig_b64": base64.urlsafe_b64encode(raw_sig).decode("ascii"),
        }


def verify_es256_signature(
    body: dict[str, Any],
    signature_block: Any,
    *,
    published_public_keys_pem: tuple[str, ...] | list[str] | set[str],
) -> tuple[bool, bool, str | None, list[str]]:
    """Verify an ES256 receipt signature strictly against ``published_public_keys_pem``.

    Returns ``(signature_valid, signer_trusted, key_id, failure_codes)``.
    The verifier resolves the public key ONLY from the caller's published key set
    (never trusting an embedded key or a writer-supplied status flag).
    """
    if not isinstance(signature_block, dict):
        return False, False, None, ["receipt.signature.missing"]
    if signature_block.get("alg") != SIG_ALG:
        return False, False, None, ["receipt.signature.unsupported_alg"]

    key_id = signature_block.get("key_id")
    sig_b64 = signature_block.get("sig_b64")
    if not all(isinstance(v, str) and v for v in (key_id, sig_b64)):
        return False, False, None, ["receipt.signature.malformed"]

    trusted_by_kid: dict[str, ec.EllipticCurvePublicKey] = {}
    for pem in published_public_keys_pem:
        try:
            pub = load_public_key_pem(pem)
        except Exception:
            continue
        trusted_by_kid[public_key_id(pub)] = pub

    if not trusted_by_kid:
        return False, False, key_id, ["signer.no_published_keys"]

    pub_key = trusted_by_kid.get(key_id)
    if pub_key is None:
        return False, False, key_id, ["signer.untrusted"]

    try:
        sig_bytes = base64.urlsafe_b64decode(sig_b64.encode("ascii"))
    except Exception:
        return False, True, key_id, ["receipt.signature.invalid_encoding"]

    try:
        pub_key.verify(sig_bytes, canonical_json_bytes(body), ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        return False, True, key_id, ["receipt.signature.invalid"]

    return True, True, key_id, []
