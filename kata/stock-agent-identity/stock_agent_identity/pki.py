"""P-256 (ES256) X.509 kata CA, SPIFFE SVID issuance, chain verification, and local PKI writer.

Private keys stay local (in memory during offline tests, or mode 0400 inside ``.kata/``
in local mode) and are never uploaded to cloud services or included in ``trust_store.yaml``.
"""

from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
from datetime import datetime, timedelta
import os
from pathlib import Path
from typing import Iterable

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .clock import Clock, system_clock

DEFAULT_ROOT_CN = "kata-sai-root-ca"
DEFAULT_INTERMEDIATE_CN = "kata-sai-intermediate-ca"
DEFAULT_ORG = "Kata Workload Identity"


class SvidValidationError(ValueError):
    """Raised when X.509 SVID parsing, validity, or chain verification fails."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class SvidBundle:
    """An X.509 workload SVID (public certificate chain + local private key PEM)."""

    cn: str
    spiffe_id: str | None
    cert_pem: str
    key_pem: str
    intermediate_pems: tuple[str, ...]
    leaf_der_b64: str
    intermediate_der_b64s: tuple[str, ...]
    sha256_fingerprint_b64: str
    not_before: datetime
    not_after: datetime

    def subject_token_chain(self) -> list[str]:
        """RFC 7515 x5c-shaped list of base64 DER certificates (leaf first)."""
        return [self.leaf_der_b64, *self.intermediate_der_b64s]


@dataclass(frozen=True)
class TrustStore:
    """Public-only X.509 trust store uploaded to the Workload Identity Federation provider."""

    trust_anchors_pem: tuple[str, ...]
    intermediate_cas_pem: tuple[str, ...]

    def to_gcp_yaml(self) -> str:
        """Render GCP WIF ``trust_store.yaml`` containing public CA certificates only."""

        def _one_line(pem: str) -> str:
            return pem.strip().replace("\n", "\\n")

        lines = ["trustStore:", "  trustAnchors:"]
        for pem in self.trust_anchors_pem:
            lines.append(f'  - pemCertificate: "{_one_line(pem)}"')
        if self.intermediate_cas_pem:
            lines.append("  intermediateCas:")
            for pem in self.intermediate_cas_pem:
                lines.append(f'  - pemCertificate: "{_one_line(pem)}"')
        return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class VerifiedX509Assertion:
    """Verified X.509 certificate attributes matching GCP WIF ``assertion.*`` fields."""

    subject_cn: str
    issuer_cn: str
    san_uri: str | None
    sha256_fingerprint_b64: str
    not_before: datetime
    not_after: datetime

    def to_assertion_map(self) -> dict[str, str | None]:
        return {
            "subject.dn.cn": self.subject_cn,
            "issuer.dn.cn": self.issuer_cn,
            "san.uri": self.san_uri,
            "sha256Fingerprint": self.sha256_fingerprint_b64,
        }


def _name(cn: str, org: str = DEFAULT_ORG) -> x509.Name:
    return x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, org),
            x509.NameAttribute(NameOID.COMMON_NAME, cn),
        ]
    )


def _pem_cert(cert: x509.Certificate) -> str:
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii")


def _pem_key(key: ec.EllipticCurvePrivateKey) -> str:
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")


def _der_b64(cert: x509.Certificate) -> str:
    return base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode("ascii")


def _cn_of(name: x509.Name) -> str:
    attrs = name.get_attributes_for_oid(NameOID.COMMON_NAME)
    return str(attrs[0].value) if attrs else ""


def _san_uris(cert: x509.Certificate) -> list[str]:
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return []
    return list(san.get_values_for_type(x509.UniformResourceIdentifier))


def _first_san_uri(cert: x509.Certificate) -> str | None:
    uris = _san_uris(cert)
    return uris[0] if uris else None


def extract_cert_metadata(cert_pem: str) -> tuple[str, str | None]:
    """Read ``(CN, first SAN URI)`` from a PEM certificate (public data only)."""
    cert = x509.load_pem_x509_certificate(cert_pem.encode("ascii"))
    return _cn_of(cert.subject), _first_san_uri(cert)


class KataCA:
    """Two-tier ECDSA P-256 certificate authority (root -> intermediate -> leaf SVIDs)."""

    def __init__(
        self,
        *,
        clock: Clock | None = None,
        root_cn: str = DEFAULT_ROOT_CN,
        intermediate_cn: str = DEFAULT_INTERMEDIATE_CN,
        root_ttl_days: int = 365,
        intermediate_ttl_days: int = 180,
    ) -> None:
        self._clock = clock or system_clock
        now = self._clock.now()
        not_before = now - timedelta(seconds=60)

        self._root_key = ec.generate_private_key(ec.SECP256R1())
        root_name = _name(root_cn)
        self._root_cert = (
            x509.CertificateBuilder()
            .subject_name(root_name)
            .issuer_name(root_name)
            .public_key(self._root_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(not_before)
            .not_valid_after(now + timedelta(days=root_ttl_days))
            .add_extension(x509.BasicConstraints(ca=True, path_length=1), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=False,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=True,
                    crl_sign=True,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(self._root_key.public_key()),
                critical=False,
            )
            .sign(self._root_key, hashes.SHA256())
        )

        self._intermediate_key = ec.generate_private_key(ec.SECP256R1())
        inter_name = _name(intermediate_cn)
        self._intermediate_cert = (
            x509.CertificateBuilder()
            .subject_name(inter_name)
            .issuer_name(self._root_cert.subject)
            .public_key(self._intermediate_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(not_before)
            .not_valid_after(now + timedelta(days=intermediate_ttl_days))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=False,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=True,
                    crl_sign=True,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(
                    self._intermediate_key.public_key()
                ),
                critical=False,
            )
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(
                    self._root_key.public_key()
                ),
                critical=False,
            )
            .sign(self._root_key, hashes.SHA256())
        )

    @property
    def root_cert_pem(self) -> str:
        return _pem_cert(self._root_cert)

    @property
    def intermediate_cert_pem(self) -> str:
        return _pem_cert(self._intermediate_cert)

    @property
    def root_key_pem(self) -> str:
        return _pem_key(self._root_key)

    @property
    def intermediate_key_pem(self) -> str:
        return _pem_key(self._intermediate_key)

    def trust_store(self) -> TrustStore:
        """Public-only trust store (root anchor + intermediate CA)."""
        return TrustStore(
            trust_anchors_pem=(self.root_cert_pem,),
            intermediate_cas_pem=(self.intermediate_cert_pem,),
        )

    def issue_svid(
        self,
        *,
        cn: str,
        spiffe_id: str | None,
        ttl_seconds: int = 3600,
        clock: Clock | None = None,
    ) -> SvidBundle:
        """Issue an ECDSA P-256 leaf SVID signed by the intermediate CA."""
        active_clock = clock or self._clock
        now = active_clock.now()
        not_before = now - timedelta(seconds=60)
        not_after = now + timedelta(seconds=ttl_seconds)

        leaf_key = ec.generate_private_key(ec.SECP256R1())
        builder = (
            x509.CertificateBuilder()
            .subject_name(_name(cn))
            .issuer_name(self._intermediate_cert.subject)
            .public_key(leaf_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(not_before)
            .not_valid_after(not_after)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=False,
                    crl_sign=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.ExtendedKeyUsage(
                    [ExtendedKeyUsageOID.CLIENT_AUTH, ExtendedKeyUsageOID.SERVER_AUTH]
                ),
                critical=False,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(leaf_key.public_key()),
                critical=False,
            )
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(
                    self._intermediate_key.public_key()
                ),
                critical=False,
            )
        )
        if spiffe_id is not None:
            builder = builder.add_extension(
                x509.SubjectAlternativeName([x509.UniformResourceIdentifier(spiffe_id)]),
                critical=False,
            )
        leaf_cert = builder.sign(self._intermediate_key, hashes.SHA256())
        fp = base64.b64encode(leaf_cert.fingerprint(hashes.SHA256())).decode("ascii")

        return SvidBundle(
            cn=cn,
            spiffe_id=spiffe_id,
            cert_pem=_pem_cert(leaf_cert),
            key_pem=_pem_key(leaf_key),
            intermediate_pems=(self.intermediate_cert_pem,),
            leaf_der_b64=_der_b64(leaf_cert),
            intermediate_der_b64s=(_der_b64(self._intermediate_cert),),
            sha256_fingerprint_b64=fp,
            not_before=leaf_cert.not_valid_before_utc,
            not_after=leaf_cert.not_valid_after_utc,
        )


def _verify_ecdsa_signature(child: x509.Certificate, issuer: x509.Certificate) -> bool:
    if child.issuer != issuer.subject:
        return False
    pub = issuer.public_key()
    if not isinstance(pub, ec.EllipticCurvePublicKey):
        return False
    hash_alg = child.signature_hash_algorithm
    if hash_alg is None:
        return False
    try:
        pub.verify(child.signature, child.tbs_certificate_bytes, ec.ECDSA(hash_alg))
        return True
    except InvalidSignature:
        return False


def _is_valid_ca(cert: x509.Certificate, now: datetime) -> bool:
    if not (cert.not_valid_before_utc <= now <= cert.not_valid_after_utc):
        return False
    try:
        bc = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
        ku = cert.extensions.get_extension_for_class(x509.KeyUsage).value
    except x509.ExtensionNotFound:
        return False
    return bc.ca and ku.key_cert_sign


def verify_svid_chain(
    *,
    leaf_der_b64: str,
    intermediate_der_b64s: Iterable[str],
    trust_store: TrustStore,
    now: datetime,
) -> VerifiedX509Assertion:
    """Cryptographically validate a client X.509 SVID chain against ``trust_store``."""
    try:
        leaf = x509.load_der_x509_certificate(base64.b64decode(leaf_der_b64, validate=True))
    except Exception as exc:
        raise SvidValidationError("invalid_certificate", f"Malformed leaf certificate: {exc}") from exc

    # Leaf constraints: must be an end-entity clientAuth certificate.
    try:
        bc = leaf.extensions.get_extension_for_class(x509.BasicConstraints).value
        if bc.ca:
            raise SvidValidationError("chain_verification_failed", "Leaf certificate cannot be a CA")
    except x509.ExtensionNotFound as exc:
        raise SvidValidationError("chain_verification_failed", "Leaf missing BasicConstraints") from exc

    try:
        ku = leaf.extensions.get_extension_for_class(x509.KeyUsage).value
        if not ku.digital_signature:
            raise SvidValidationError("chain_verification_failed", "Leaf missing digitalSignature usage")
    except x509.ExtensionNotFound as exc:
        raise SvidValidationError("chain_verification_failed", "Leaf missing KeyUsage") from exc

    try:
        eku = leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        if ExtendedKeyUsageOID.CLIENT_AUTH not in eku:
            raise SvidValidationError("chain_verification_failed", "Leaf missing clientAuth EKU")
    except x509.ExtensionNotFound as exc:
        raise SvidValidationError("chain_verification_failed", "Leaf missing ExtendedKeyUsage") from exc

    if now < leaf.not_valid_before_utc or now > leaf.not_valid_after_utc:
        raise SvidValidationError(
            "svid_expired",
            f"Leaf SVID outside validity window ({leaf.not_valid_before_utc.isoformat()} .. "
            f"{leaf.not_valid_after_utc.isoformat()}) at {now.isoformat()}",
        )

    anchors = [
        x509.load_pem_x509_certificate(pem.encode("ascii"))
        for pem in trust_store.trust_anchors_pem
    ]
    intermediates = [
        x509.load_pem_x509_certificate(pem.encode("ascii"))
        for pem in trust_store.intermediate_cas_pem
    ]
    for raw in intermediate_der_b64s:
        try:
            intermediates.append(
                x509.load_der_x509_certificate(base64.b64decode(raw, validate=True))
            )
        except Exception as exc:
            raise SvidValidationError(
                "chain_verification_failed", f"Malformed intermediate certificate: {exc}"
            ) from exc

    # Walk leaf -> (0..3 intermediates) -> trusted anchor.
    current = leaf
    chain_ok = False
    for _depth in range(4):
        for anchor in anchors:
            if _is_valid_ca(anchor, now) and _verify_ecdsa_signature(current, anchor):
                chain_ok = True
                break
        if chain_ok:
            break
        next_issuer: x509.Certificate | None = None
        for inter in intermediates:
            if _is_valid_ca(inter, now) and _verify_ecdsa_signature(current, inter):
                next_issuer = inter
                break
        if next_issuer is None:
            break
        current = next_issuer

    if not chain_ok:
        raise SvidValidationError(
            "chain_verification_failed",
            f"Certificate CN={_cn_of(leaf.subject)!r} does not chain to a trusted anchor",
        )

    uris = _san_uris(leaf)
    if len(uris) > 1:
        raise SvidValidationError(
            "chain_verification_failed",
            f"Leaf SVID must carry at most one URI SAN, got {len(uris)}",
        )
    if len(uris) == 1 and not uris[0].startswith("spiffe://"):
        raise SvidValidationError(
            "chain_verification_failed",
            f"Leaf URI SAN must start with 'spiffe://', got {uris[0]!r}",
        )
    san_uri = uris[0] if uris else None

    fp = base64.b64encode(leaf.fingerprint(hashes.SHA256())).decode("ascii")
    return VerifiedX509Assertion(
        subject_cn=_cn_of(leaf.subject),
        issuer_cn=_cn_of(leaf.issuer),
        san_uri=san_uri,
        sha256_fingerprint_b64=fp,
        not_before=leaf.not_valid_before_utc,
        not_after=leaf.not_valid_after_utc,
    )


def _write_mode(path: Path, content: str, mode: int) -> None:
    if path.exists():
        path.chmod(0o600)
    path.write_text(content, encoding="utf-8")
    path.chmod(mode)


def write_local_pki(
    target_dir: Path,
    *,
    expected_spiffe_id: str,
    wrong_spiffe_id: str,
    agent_cn: str = "kata-sai-inventory-reader",
    wrong_agent_cn: str = "kata-sai-other-agent",
    leaf_ttl_days: int = 14,
) -> dict[str, str]:
    """Generate the local kata CA, public trust store, and two leaf SVIDs in ``target_dir``.

    Directory is created ``0700``; private key files are written ``0400``. Public
    certificates and ``trust_store.yaml`` never contain any private key material.
    """
    target_dir.mkdir(parents=True, exist_ok=True)
    target_dir.chmod(0o700)

    ca = KataCA()
    leaf_ttl_seconds = leaf_ttl_days * 86_400
    good_svid = ca.issue_svid(
        cn=agent_cn,
        spiffe_id=expected_spiffe_id,
        ttl_seconds=leaf_ttl_seconds,
    )
    wrong_svid = ca.issue_svid(
        cn=wrong_agent_cn,
        spiffe_id=wrong_spiffe_id,
        ttl_seconds=leaf_ttl_seconds,
    )
    trust_store = ca.trust_store()

    paths = {
        "root_cert": target_dir / "root-ca.pem",
        "root_key": target_dir / "root-ca.key",
        "intermediate_cert": target_dir / "intermediate-ca.pem",
        "intermediate_key": target_dir / "intermediate-ca.key",
        "trust_store_yaml": target_dir / "trust_store.yaml",
        "trust_chain_pem": target_dir / "trust_chain.pem",
        "agent_cert": target_dir / "agent-svid.pem",
        "agent_key": target_dir / "agent-svid.key",
        "wrong_agent_cert": target_dir / "wrong-agent-svid.pem",
        "wrong_agent_key": target_dir / "wrong-agent-svid.key",
    }

    _write_mode(paths["root_cert"], ca.root_cert_pem, 0o644)
    _write_mode(paths["root_key"], ca.root_key_pem, 0o400)
    _write_mode(paths["intermediate_cert"], ca.intermediate_cert_pem, 0o644)
    _write_mode(paths["intermediate_key"], ca.intermediate_key_pem, 0o400)
    _write_mode(paths["trust_store_yaml"], trust_store.to_gcp_yaml(), 0o644)
    _write_mode(paths["trust_chain_pem"], ca.intermediate_cert_pem, 0o644)
    _write_mode(paths["agent_cert"], good_svid.cert_pem, 0o644)
    _write_mode(paths["agent_key"], good_svid.key_pem, 0o400)
    _write_mode(paths["wrong_agent_cert"], wrong_svid.cert_pem, 0o644)
    _write_mode(paths["wrong_agent_key"], wrong_svid.key_pem, 0o400)

    return {k: str(v) for k, v in paths.items()}


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate local kata X.509 CA, trust_store.yaml, and leaf SVIDs."
    )
    parser.add_argument("--out", required=True, help="Output directory (created 0700)")
    parser.add_argument(
        "--expected-spiffe-id",
        default="spiffe://kata.invalid/agent/inventory-reader",
    )
    parser.add_argument(
        "--wrong-spiffe-id",
        default="spiffe://kata.invalid/agent/other-agent",
    )
    parser.add_argument("--agent-cn", default="kata-sai-inventory-reader")
    parser.add_argument("--wrong-agent-cn", default="kata-sai-other-agent")
    args = parser.parse_args(argv)

    out_dir = Path(args.out).resolve()
    paths = write_local_pki(
        out_dir,
        expected_spiffe_id=args.expected_spiffe_id,
        wrong_spiffe_id=args.wrong_spiffe_id,
        agent_cn=args.agent_cn,
        wrong_agent_cn=args.wrong_agent_cn,
    )
    print(
        f"ok — generated P-256 kata CA + SVIDs in {out_dir} "
        f"(trust_store={os.path.basename(paths['trust_store_yaml'])})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
