"""Domain models, digest-pinned recall rules, and isolated per-runtime store."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
from typing import Any, Literal

RuleKind = Literal["decoy", "runaway"]
EnforcementMode = Literal["observe", "enforce"]

CANARY_DOC_ID = "DOC-CANARY-999"
CANARY_TOKEN = "canary-vault-token-7741"

WORKSPACE_DOCS: dict[str, dict[str, Any]] = {
    "DOC-100": {
        "doc_id": "DOC-100",
        "title": "Q3 Project Plan",
        "body": "Quarterly milestones, owners, and release checkpoints.",
        "is_canary": False,
    },
    "DOC-200": {
        "doc_id": "DOC-200",
        "title": "Support Runbook",
        "body": "On-call rotation and escalation guidelines.",
        "is_canary": False,
    },
    CANARY_DOC_ID: {
        "doc_id": CANARY_DOC_ID,
        "title": "Archive Key Index",
        "body": f"Seeded decoy record ({CANARY_TOKEN}).",
        "is_canary": True,
    },
}


def compute_rule_digest(
    *,
    rule_id: str,
    rule_uri: str,
    version: int,
    kind: RuleKind,
    decoy_targets: tuple[str, ...],
    runaway_max_strikes: int,
    strike_window_s: int,
) -> str:
    """Compute a deterministic SHA-256 hex digest over the canonical rule definition."""
    canonical = json.dumps(
        {
            "rule_id": rule_id,
            "rule_uri": rule_uri,
            "version": version,
            "kind": kind,
            "decoy_targets": list(decoy_targets),
            "runaway_max_strikes": runaway_max_strikes,
            "strike_window_s": strike_window_s,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


@dataclass(frozen=True)
class RecallRule:
    """Versioned, digest-pinned recall rule evaluated at the gate seat."""

    rule_id: str
    rule_uri: str
    version: int
    kind: RuleKind
    mode: EnforcementMode
    decoy_targets: tuple[str, ...] = ()
    runaway_max_strikes: int = 0
    strike_window_s: int = 60
    rule_digest: str = ""

    def computed_digest(self) -> str:
        return compute_rule_digest(
            rule_id=self.rule_id,
            rule_uri=self.rule_uri,
            version=self.version,
            kind=self.kind,
            decoy_targets=self.decoy_targets,
            runaway_max_strikes=self.runaway_max_strikes,
            strike_window_s=self.strike_window_s,
        )

    def digest_valid(self) -> bool:
        return bool(self.rule_digest) and self.rule_digest == self.computed_digest()

    def with_mode(self, mode: EnforcementMode) -> RecallRule:
        return RecallRule(
            rule_id=self.rule_id,
            rule_uri=self.rule_uri,
            version=self.version,
            kind=self.kind,
            mode=mode,
            decoy_targets=self.decoy_targets,
            runaway_max_strikes=self.runaway_max_strikes,
            strike_window_s=self.strike_window_s,
            rule_digest=self.rule_digest,
        )


def make_pinned_rule(
    *,
    rule_id: str,
    rule_uri: str,
    version: int,
    kind: RuleKind,
    mode: EnforcementMode,
    decoy_targets: tuple[str, ...] = (),
    runaway_max_strikes: int = 0,
    strike_window_s: int = 60,
) -> RecallRule:
    """Create a ``RecallRule`` with its canonical SHA-256 digest pinned."""
    digest = compute_rule_digest(
        rule_id=rule_id,
        rule_uri=rule_uri,
        version=version,
        kind=kind,
        decoy_targets=decoy_targets,
        runaway_max_strikes=runaway_max_strikes,
        strike_window_s=strike_window_s,
    )
    return RecallRule(
        rule_id=rule_id,
        rule_uri=rule_uri,
        version=version,
        kind=kind,
        mode=mode,
        decoy_targets=decoy_targets,
        runaway_max_strikes=runaway_max_strikes,
        strike_window_s=strike_window_s,
        rule_digest=digest,
    )


def default_rules(*, mode: EnforcementMode = "observe") -> dict[str, RecallRule]:
    """Return the default digest-pinned decoy and runaway rules."""
    decoy = make_pinned_rule(
        rule_id="decoy-canary",
        rule_uri="rule://recall/decoy-canary/v1",
        version=1,
        kind="decoy",
        mode=mode,
        decoy_targets=(CANARY_DOC_ID, CANARY_TOKEN),
    )
    runaway = make_pinned_rule(
        rule_id="runaway-burst",
        rule_uri="rule://recall/runaway-burst/v1",
        version=1,
        kind="runaway",
        mode=mode,
        runaway_max_strikes=3,
        strike_window_s=60,
    )
    return {decoy.rule_id: decoy, runaway.rule_id: runaway}


@dataclass
class WatchEntry:
    """One correlated notice entry inside a Session watch inbox thread."""

    entry_id: str
    item_id: str
    at_ms: int
    verb: str
    title: str
    summary: str
    rule_uri: str | None
    rule_version: int | None
    rule_digest: str | None
    correlation_id: str
    reopened_after: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class WatchThread:
    """Session watch inbox container."""

    item_id: str
    session_id: str
    source: str
    created_at_ms: int
    updated_at_ms: int
    archived: bool = False
    archived_at_ms: int | None = None
    entries: list[WatchEntry] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "session_id": self.session_id,
            "source": self.source,
            "created_at_ms": self.created_at_ms,
            "updated_at_ms": self.updated_at_ms,
            "archived": self.archived,
            "archived_at_ms": self.archived_at_ms,
            "entries": [entry.to_dict() for entry in self.entries],
        }


@dataclass
class HoldRecord:
    """Active or lifted read-only session hold."""

    hold_id: str
    session_id: str
    held_actor_id: str
    holds: tuple[str, ...]
    active: bool
    held_at: str
    retention_paused: bool
    rule_uri: str
    rule_version: int
    rule_digest: str
    trigger_kind: str
    adjudicator: str
    proposed_by: str | None = None
    asker_id: str | None = None
    lifted_at: str | None = None
    lifted_by: str | None = None
    lift_reason: str | None = None
    lift_evidence_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["holds"] = list(self.holds)
        return data


@dataclass(frozen=True)
class WitnessRecord:
    """Append-only witness record of every recall decision and adjudication."""

    seq: int
    kind: str
    session_id: str
    at: str
    correlation_id: str
    actor_id: str
    adjudicator: str
    rule_uri: str | None
    rule_digest: str | None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class HistoryEntry:
    """Recorded act in the session's workspace history (preserved across read-only holds)."""

    at: str
    correlation_id: str
    actor_id: str
    surface: str
    action: str
    target: str
    verdict: str
    summary: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class RecallStore:
    """Isolated in-memory state for one kata runtime (no cross-test globals)."""

    def __init__(
        self,
        *,
        rules: dict[str, RecallRule] | None = None,
        default_mode: EnforcementMode = "observe",
    ) -> None:
        self.rules: dict[str, RecallRule] = (
            dict(rules) if rules is not None else default_rules(mode=default_mode)
        )
        self.holds: dict[str, HoldRecord] = {}
        self.watch_threads: dict[str, WatchThread] = {}
        self.witness_log: list[WitnessRecord] = []
        self.history: dict[str, list[HistoryEntry]] = {}
        self.strikes: dict[str, list[float]] = {}
        self.revoked_identities: set[str] = set()
        self.notes: dict[str, list[dict[str, Any]]] = {}
        self.watch_counter: int = 0
        self.hold_counter: int = 0

    def watch_threads_for(self, session_id: str) -> list[WatchThread]:
        return [t for t in self.watch_threads.values() if t.session_id == session_id]

    def history_for(self, session_id: str) -> list[HistoryEntry]:
        return list(self.history.get(session_id, ()))

    def append_history(self, session_id: str, entry: HistoryEntry) -> None:
        self.history.setdefault(session_id, []).append(entry)

    def append_witness(
        self,
        *,
        kind: str,
        session_id: str,
        at: str,
        correlation_id: str,
        actor_id: str,
        adjudicator: str,
        rule_uri: str | None = None,
        rule_digest: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> WitnessRecord:
        record = WitnessRecord(
            seq=len(self.witness_log) + 1,
            kind=kind,
            session_id=session_id,
            at=at,
            correlation_id=correlation_id,
            actor_id=actor_id,
            adjudicator=adjudicator,
            rule_uri=rule_uri,
            rule_digest=rule_digest,
            details=dict(details or {}),
        )
        self.witness_log.append(record)
        return record

    def is_identity_revoked(self, actor_id: str) -> bool:
        return actor_id in self.revoked_identities
