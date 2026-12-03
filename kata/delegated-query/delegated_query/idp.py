"""ES256 (P-256) kata identity provider, RFC 7515 JWT signing, and RFC 7517 JWKS helpers.

Uses only ``cryptography`` (already in the parent folder's ``pyproject.toml``) and emits
standard RFC 7515 IEEE P1363 64-byte ``(r || s)`` ES256 signatures accepted by
Google STS as well as the strict offline verifier.
"""

from __future__ import annotations

import argparse
import base64
from collections.abc import Mapping
import json
import os
from pathlib import Path
import sys
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
    encode_dss_signature,
)

from .clock import Clock, system_clock, to_epoch_seconds
from .models import (
    DEFAULT_ALLOWED_ACTOR,
    DEFAULT_DATASET,
    DEFAULT_ISSUER,
    DEFAULT_KEY_ID,
    DEFAULT_POOL_ID,
    DEFAULT_PROVIDER_ID,
    DEFAULT_TABLE,
    DelegatedQueryConfig,
    provider_audience,
)

ES256_ALG = "ES256"
_P256_COORD_BYTES = 32


def b64url_encode(raw: bytes) -> str:
    """Encode raw bytes using unpadded URL-safe base64."""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64url_decode(encoded: str) -> bytes:
    """Decode unpadded URL-safe base64 into raw bytes."""
    pad = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode((encoded + pad).encode("ascii"))


def canonical_json_bytes(obj: Any) -> bytes:
    """Serialize ``obj`` as compact deterministic UTF-8 JSON bytes."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def public_key_to_jwk(public_key: ec.EllipticCurvePublicKey, *, kid: str) -> dict[str, str]:
    """Export an ES256 public key as an RFC 7517 public JWK."""
    numbers = public_key.public_numbers()
    return {
        "kty": "EC",
        "crv": "P-256",
        "alg": ES256_ALG,
        "use": "sig",
        "kid": kid,
        "x": b64url_encode(numbers.x.to_bytes(_P256_COORD_BYTES, "big")),
        "y": b64url_encode(numbers.y.to_bytes(_P256_COORD_BYTES, "big")),
    }


def jwk_to_public_key(jwk: Mapping[str, Any]) -> ec.EllipticCurvePublicKey:
    """Reconstruct a P-256 ``EllipticCurvePublicKey`` from an RFC 7517 JWK dict."""
    if jwk.get("kty") != "EC" or jwk.get("crv") != "P-256":
        raise ValueError(f"unsupported JWK key/curve: kty={jwk.get('kty')!r} crv={jwk.get('crv')!r}")
    x_bytes = b64url_decode(str(jwk["x"]))
    y_bytes = b64url_decode(str(jwk["y"]))
    if len(x_bytes) != _P256_COORD_BYTES or len(y_bytes) != _P256_COORD_BYTES:
        raise ValueError("invalid P-256 coordinate length in JWK")
    x_int = int.from_bytes(x_bytes, "big")
    y_int = int.from_bytes(y_bytes, "big")
    return ec.EllipticCurvePublicNumbers(x_int, y_int, ec.SECP256R1()).public_key()


def sign_es256_jwt(
    private_key: ec.EllipticCurvePrivateKey,
    claims: Mapping[str, Any],
    *,
    kid: str,
) -> str:
    """Sign ``claims`` as a standard RFC 7515 compact ES256 JWT (64-byte P1363 signature)."""
    header = {"alg": ES256_ALG, "typ": "JWT", "kid": kid}
    header_b64 = b64url_encode(canonical_json_bytes(header))
    payload_b64 = b64url_encode(canonical_json_bytes(dict(claims)))
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")

    der_sig = private_key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der_sig)
    raw_sig = r.to_bytes(_P256_COORD_BYTES, "big") + s.to_bytes(_P256_COORD_BYTES, "big")
    return f"{header_b64}.{payload_b64}.{b64url_encode(raw_sig)}"


def verify_es256_jwt(token: str, jwks: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Verify an RFC 7515 ES256 JWT against a JWKS document and return ``(header, claims)``."""
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("malformed_jwt: expected 3 dot-separated segments")
    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(b64url_decode(header_b64).decode("utf-8"))
        claims = json.loads(b64url_decode(payload_b64).decode("utf-8"))
        raw_sig = b64url_decode(sig_b64)
    except Exception as exc:
        raise ValueError(f"malformed_jwt: {exc}") from exc

    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise ValueError("malformed_jwt: header and payload must be JSON objects")
    if header.get("alg") != ES256_ALG:
        raise ValueError(f"unsupported_alg: {header.get('alg')!r}")
    if len(raw_sig) != _P256_COORD_BYTES * 2:
        raise ValueError("invalid_signature: ES256 signature must be 64 bytes")

    kid = header.get("kid")
    keys = jwks.get("keys")
    if not isinstance(keys, list) or not keys:
        raise ValueError("invalid_jwks: no keys available")

    matched_jwk: Mapping[str, Any] | None = None
    for entry in keys:
        if isinstance(entry, Mapping) and (kid is None or entry.get("kid") == kid):
            matched_jwk = entry
            break
    if matched_jwk is None:
        raise ValueError(f"unknown_kid: {kid!r}")

    pub_key = jwk_to_public_key(matched_jwk)
    r = int.from_bytes(raw_sig[:_P256_COORD_BYTES], "big")
    s = int.from_bytes(raw_sig[_P256_COORD_BYTES:], "big")
    der_sig = encode_dss_signature(r, s)
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    try:
        pub_key.verify(der_sig, signing_input, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature as exc:
        raise ValueError("invalid_signature: ES256 verification failed") from exc
    return header, claims


def decode_jwt_unverified(token: str) -> dict[str, Any]:
    """Decode the payload claims of a compact JWT without verifying its signature."""
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("malformed_jwt: expected 3 segments")
    payload = json.loads(b64url_decode(parts[1]).decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("malformed_jwt: payload must be a JSON object")
    return payload


class KataIdP:
    """Minimal ES256 OIDC issuer for the kata (in-memory offline, or ``.kata/`` on laptop)."""

    def __init__(
        self,
        private_key: ec.EllipticCurvePrivateKey,
        *,
        issuer: str = DEFAULT_ISSUER,
        kid: str = DEFAULT_KEY_ID,
        clock: Clock | None = None,
    ) -> None:
        self._private_key = private_key
        self._public_key = private_key.public_key()
        self.issuer = issuer
        self.kid = kid
        self._clock: Clock = clock if clock is not None else system_clock

    @classmethod
    def generate(
        cls,
        *,
        issuer: str = DEFAULT_ISSUER,
        kid: str = DEFAULT_KEY_ID,
        clock: Clock | None = None,
    ) -> KataIdP:
        """Generate a fresh ephemeral ES256 keypair in memory."""
        return cls(ec.generate_private_key(ec.SECP256R1()), issuer=issuer, kid=kid, clock=clock)

    @classmethod
    def from_pem(
        cls,
        pem_bytes: bytes,
        *,
        issuer: str = DEFAULT_ISSUER,
        kid: str = DEFAULT_KEY_ID,
        clock: Clock | None = None,
    ) -> KataIdP:
        """Load an ES256 private key from PEM bytes."""
        key = serialization.load_pem_private_key(pem_bytes, password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey):
            raise TypeError("expected an EC private key for ES256")
        return cls(key, issuer=issuer, kid=kid, clock=clock)

    @classmethod
    def load_from_dir(cls, kata_dir: Path, *, clock: Clock | None = None) -> KataIdP:
        """Load the kata IdP private key and metadata from a ``.kata/`` directory."""
        key_path = kata_dir / "idp_key.pem"
        if not key_path.is_file():
            raise FileNotFoundError(
                f"missing {key_path} — run ./delegated_query/setup.sh first for local/cloud mode"
            )
        issuer = DEFAULT_ISSUER
        kid = DEFAULT_KEY_ID
        cfg_path = kata_dir / "config.json"
        if cfg_path.is_file():
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            issuer = str(cfg.get("issuer") or issuer)
            kid = str(cfg.get("kid") or kid)
        return cls.from_pem(key_path.read_bytes(), issuer=issuer, kid=kid, clock=clock)

    def private_key_pem(self) -> bytes:
        """Export the private key as unencrypted PKCS8 PEM bytes."""
        return self._private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )

    def jwks(self) -> dict[str, Any]:
        """Return the public JWKS document uploaded to the WIF OIDC provider."""
        return {"keys": [public_key_to_jwk(self._public_key, kid=self.kid)]}

    def save_to_dir(self, kata_dir: Path) -> tuple[Path, Path]:
        """Write ``idp_key.pem`` (mode 0600) and ``idp_jwks.json`` inside ``kata_dir`` (mode 0700)."""
        kata_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(kata_dir, 0o700)
        key_path = kata_dir / "idp_key.pem"
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(self.private_key_pem())
        os.chmod(key_path, 0o600)
        jwks_path = kata_dir / "idp_jwks.json"
        jwks_path.write_text(json.dumps(self.jwks(), indent=2) + "\n", encoding="utf-8")
        return key_path, jwks_path

    def mint_user_jwt(
        self,
        *,
        subject: str,
        audience: str,
        actor: str = DEFAULT_ALLOWED_ACTOR,
        ttl_seconds: int = 300,
        now_epoch: int | None = None,
    ) -> str:
        """Mint an ES256 user OIDC JWT carrying ``sub``, ``aud``, ``azp``, and ``act``."""
        iat = to_epoch_seconds(self._clock()) if now_epoch is None else int(now_epoch)
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "sub": subject,
            "aud": audience,
            "azp": actor,
            "act": {"sub": actor},
            "iat": iat,
            "exp": iat + int(ttl_seconds),
        }
        return sign_es256_jwt(self._private_key, claims, kid=self.kid)


def default_kata_dir() -> Path:
    """Return the gitignored ``.kata/`` directory inside ``delegated_query/``."""
    override = os.environ.get("DQ_KATA_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return Path(__file__).resolve().parent / ".kata"


def load_local_config(kata_dir: Path | None = None) -> DelegatedQueryConfig:
    """Load non-secret local/cloud runtime config from ``.kata/config.json``."""
    directory = kata_dir or default_kata_dir()
    cfg_path = directory / "config.json"
    if not cfg_path.is_file():
        raise FileNotFoundError(
            f"missing {cfg_path} — run ./delegated_query/setup.sh before running in local mode"
        )
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    return DelegatedQueryConfig(
        mode="local",
        project_id=str(raw["project_id"]),
        project_number=str(raw["project_number"]),
        pool_id=str(raw.get("pool_id") or DEFAULT_POOL_ID),
        provider_id=str(raw.get("provider_id") or DEFAULT_PROVIDER_ID),
        dataset=str(raw.get("dataset") or DEFAULT_DATASET),
        table=str(raw.get("table") or DEFAULT_TABLE),
        issuer=str(raw.get("issuer") or DEFAULT_ISSUER),
        kid=str(raw.get("kid") or DEFAULT_KEY_ID),
        allowed_actor=str(raw.get("allowed_actor") or DEFAULT_ALLOWED_ACTOR),
    )


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Kata ES256 IdP helper (init / mint).")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Ensure .kata/idp_key.pem, idp_jwks.json, and config.json exist.")
    p_init.add_argument("--kata-dir", type=Path, default=default_kata_dir())
    p_init.add_argument("--project-id", required=True)
    p_init.add_argument("--project-number", required=True)
    p_init.add_argument("--pool-id", default=DEFAULT_POOL_ID)
    p_init.add_argument("--provider-id", default=DEFAULT_PROVIDER_ID)
    p_init.add_argument("--dataset", default=DEFAULT_DATASET)
    p_init.add_argument("--table", default=DEFAULT_TABLE)
    p_init.add_argument("--issuer", default=DEFAULT_ISSUER)
    p_init.add_argument("--kid", default=DEFAULT_KEY_ID)
    p_init.add_argument("--allowed-actor", default=DEFAULT_ALLOWED_ACTOR)

    p_mint = sub.add_parser("mint", help="Mint a short-lived user OIDC JWT from .kata/idp_key.pem.")
    p_mint.add_argument("--kata-dir", type=Path, default=default_kata_dir())
    p_mint.add_argument("--subject", required=True)
    p_mint.add_argument("--actor", default=DEFAULT_ALLOWED_ACTOR)
    p_mint.add_argument("--audience", default=None)
    p_mint.add_argument("--ttl-seconds", type=int, default=300)

    args = parser.parse_args(argv)
    if args.cmd == "init":
        kata_dir: Path = args.kata_dir
        key_path = kata_dir / "idp_key.pem"
        if key_path.is_file():
            idp = KataIdP.from_pem(key_path.read_bytes(), issuer=args.issuer, kid=args.kid)
        else:
            idp = KataIdP.generate(issuer=args.issuer, kid=args.kid)
        idp.save_to_dir(kata_dir)
        cfg = {
            "project_id": args.project_id,
            "project_number": args.project_number,
            "pool_id": args.pool_id,
            "provider_id": args.provider_id,
            "dataset": args.dataset,
            "table": args.table,
            "issuer": args.issuer,
            "kid": args.kid,
            "allowed_actor": args.allowed_actor,
            "audience": provider_audience(args.project_number, args.pool_id, args.provider_id),
        }
        (kata_dir / "config.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        return 0

    if args.cmd == "mint":
        cfg = load_local_config(args.kata_dir)
        idp = KataIdP.load_from_dir(args.kata_dir)
        aud = args.audience or cfg.audience
        token = idp.mint_user_jwt(
            subject=args.subject,
            audience=aud,
            actor=args.actor,
            ttl_seconds=args.ttl_seconds,
        )
        sys.stdout.write(token)
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(_cli())
