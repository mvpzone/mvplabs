"""Four independent trust inspectors (Identity, Supply Chain, Behavioral, Association).

Each inspector reads ONLY its own dimension's evidence position and returns a verdict
on the lattice. No inspector sees or compensates for another dimension.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .lattice import Verdict


class Dim(StrEnum):
    """The four trust dimensions."""

    IDENTITY = "identity"
    SUPPLY_CHAIN = "supply_chain"
    BEHAVIORAL = "behavioral"
    ASSOCIATION = "association"


ALL_DIMS: tuple[Dim, ...] = (
    Dim.IDENTITY,
    Dim.SUPPLY_CHAIN,
    Dim.BEHAVIORAL,
    Dim.ASSOCIATION,
)

RISK_DIMS: tuple[Dim, ...] = (
    Dim.SUPPLY_CHAIN,
    Dim.BEHAVIORAL,
    Dim.ASSOCIATION,
)


@dataclass(frozen=True)
class Pos:
    """Evidence position in one dimension: a non-negative level (0 best) or absorbing."""

    level: int | None = 0

    def __post_init__(self) -> None:
        if self.level is not None and self.level < 0:
            raise ValueError(f"evidence level must be >= 0, got {self.level}")

    @property
    def is_absorbing(self) -> bool:
        """True when this position is the dimension's absorbing level."""
        return self.level is None

    @property
    def step(self) -> int:
        """Compounding step: the numeric level, or 0 for absorbing (handled by the floor)."""
        return 0 if self.level is None else self.level

    def le(self, other: "Pos") -> bool:
        """Evidence order: levels by <=, absorbing is top."""
        if other.level is None:
            return True
        if self.level is None:
            return False
        return self.level <= other.level

    @classmethod
    def lvl(cls, n: int) -> "Pos":
        return cls(level=n)

    @classmethod
    def absorbing(cls) -> "Pos":
        return ABSORBING


ABSORBING = Pos(level=None)

# Concrete named evidence positions per dimension.
IDENTITY_LEVELS: dict[str, Pos] = {
    "IAL3": Pos.lvl(0),
    "IAL2": Pos.lvl(1),
    "IAL1": Pos.lvl(2),
    "PAST_IAL1": Pos.lvl(3),
    "ANONYMOUS": ABSORBING,
    "ABSORBING": ABSORBING,
}

SUPPLY_CHAIN_LEVELS: dict[str, Pos] = {
    "VERIFIED": Pos.lvl(0),
    "DEGRADED": Pos.lvl(1),
    "CRITICAL": Pos.lvl(2),
    "PAST_CRITICAL": Pos.lvl(3),
    "PAST_PERIMETER": Pos.lvl(3),
    "COMPROMISED": ABSORBING,
    "ABSORBING": ABSORBING,
}

BEHAVIORAL_LEVELS: dict[str, Pos] = {
    "NORMAL": Pos.lvl(0),
    "MINOR": Pos.lvl(1),
    "MAJOR": Pos.lvl(2),
    "PAST_MAJOR": Pos.lvl(3),
    "PAST_PERIMETER": Pos.lvl(3),
    "CRITICAL": ABSORBING,
    "ABSORBING": ABSORBING,
}

ASSOCIATION_LEVELS: dict[str, Pos] = {
    "ATTESTED": Pos.lvl(0),
    "MIXED": Pos.lvl(1),
    "NON_ATTESTED": Pos.lvl(2),
    "PAST_NON_ATTESTED": Pos.lvl(3),
    "PAST_PERIMETER": Pos.lvl(3),
    "FLAGGED": ABSORBING,
    "ABSORBING": ABSORBING,
}

_LEVEL_TABLES: dict[Dim, dict[str, Pos]] = {
    Dim.IDENTITY: IDENTITY_LEVELS,
    Dim.SUPPLY_CHAIN: SUPPLY_CHAIN_LEVELS,
    Dim.BEHAVIORAL: BEHAVIORAL_LEVELS,
    Dim.ASSOCIATION: ASSOCIATION_LEVELS,
}


def parse_pos(dim: Dim, value: Pos | int | str) -> Pos:
    """Parse a level name, non-negative integer, or ``Pos`` for dimension ``dim``."""
    if isinstance(value, Pos):
        return value
    if isinstance(value, bool):
        raise ValueError(f"boolean is not a valid evidence position for {dim.value}")
    if isinstance(value, int):
        return Pos.lvl(value)
    if isinstance(value, str):
        key = value.strip().upper().replace("-", "_").replace(" ", "_")
        table = _LEVEL_TABLES[dim]
        if key in table:
            return table[key]
        if key.isdigit():
            return Pos.lvl(int(key))
    raise ValueError(f"unknown evidence position {value!r} for dimension {dim.value}")


def id_verdict(pos: Pos) -> Verdict:
    """Identity scale: 0->ALLOW, 1->ALLOW, 2->AUDIT, >=3->QUARANTINE, ABSORBING->DENY."""
    if pos.is_absorbing:
        return Verdict.DENY
    n = pos.step
    if n <= 1:
        return Verdict.ALLOW
    if n == 2:
        return Verdict.AUDIT
    return Verdict.QUARANTINE


def lvl_verdict(pos: Pos) -> Verdict:
    """Risk-dimension scale: 0->ALLOW, 1->AUDIT, 2->CHALLENGE, >=3->QUARANTINE, ABSORBING->DENY."""
    if pos.is_absorbing:
        return Verdict.DENY
    n = pos.step
    if n == 0:
        return Verdict.ALLOW
    if n == 1:
        return Verdict.AUDIT
    if n == 2:
        return Verdict.CHALLENGE
    return Verdict.QUARANTINE


def inspect_identity(evidence: Pos) -> Verdict:
    """Identity inspector: reads only identity evidence."""
    return id_verdict(evidence)


def inspect_supply_chain(evidence: Pos) -> Verdict:
    """Supply chain inspector: reads only supply-chain evidence."""
    return lvl_verdict(evidence)


def inspect_behavioral(evidence: Pos) -> Verdict:
    """Behavioral inspector: reads only behavioral evidence."""
    return lvl_verdict(evidence)


def inspect_association(evidence: Pos) -> Verdict:
    """Association inspector: reads only association evidence."""
    return lvl_verdict(evidence)


def inspect_dimension(dim: Dim, evidence: Pos) -> Verdict:
    """Dispatch a single dimension's evidence to its independent inspector."""
    if dim is Dim.IDENTITY:
        return inspect_identity(evidence)
    if dim is Dim.SUPPLY_CHAIN:
        return inspect_supply_chain(evidence)
    if dim is Dim.BEHAVIORAL:
        return inspect_behavioral(evidence)
    if dim is Dim.ASSOCIATION:
        return inspect_association(evidence)
    raise ValueError(f"unknown dimension: {dim!r}")


__all__ = [
    "ABSORBING",
    "ALL_DIMS",
    "ASSOCIATION_LEVELS",
    "BEHAVIORAL_LEVELS",
    "Dim",
    "IDENTITY_LEVELS",
    "Pos",
    "RISK_DIMS",
    "SUPPLY_CHAIN_LEVELS",
    "id_verdict",
    "inspect_association",
    "inspect_behavioral",
    "inspect_dimension",
    "inspect_identity",
    "inspect_supply_chain",
    "lvl_verdict",
    "parse_pos",
]
