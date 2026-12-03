"""Deterministic order-fulfillment hop/egress fixture and independent attempt counter.

The gateway attempt counter lives outside the witness ledger writer so an
independent verifier can cross-check ledger entry count against out-of-band
attempts and detect silently omitted or truncated records.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .crypto import canonical_digest


@dataclass(frozen=True)
class PlannedOperation:
    """One deterministic hop or outbound egress operation to witness."""

    receipt_type: str  # "hop" or "egress"
    caller: str
    callee: str
    action: str
    resource: str
    outcome: str
    payload: dict[str, Any]

    def to_record_input(self) -> dict[str, Any]:
        return {
            "receipt_type": self.receipt_type,
            "caller": self.caller,
            "callee": self.callee,
            "action": self.action,
            "resource": self.resource,
            "outcome": self.outcome,
            "payload_sha256": canonical_digest(self.payload),
        }


DEFAULT_OPERATIONS: tuple[PlannedOperation, ...] = (
    PlannedOperation(
        receipt_type="hop",
        caller="order-intake",
        callee="inventory-service",
        action="reserve_stock",
        resource="orders/ord-4021/items",
        outcome="allowed",
        payload={"order_id": "ord-4021", "sku": "SKU-104", "qty": 2},
    ),
    PlannedOperation(
        receipt_type="hop",
        caller="inventory-service",
        callee="pricing-service",
        action="quote_total",
        resource="orders/ord-4021/pricing",
        outcome="allowed",
        payload={"order_id": "ord-4021", "subtotal_cents": 8400, "currency": "USD"},
    ),
    PlannedOperation(
        receipt_type="egress",
        caller="pricing-service",
        callee="tax-api.example",
        action="POST /v1/tax/calculate",
        resource="https://tax-api.example/v1/tax/calculate",
        outcome="allowed",
        payload={"order_id": "ord-4021", "region": "us-west", "subtotal_cents": 8400},
    ),
    PlannedOperation(
        receipt_type="hop",
        caller="pricing-service",
        callee="shipping-service",
        action="schedule_dispatch",
        resource="orders/ord-4021/shipment",
        outcome="allowed",
        payload={"order_id": "ord-4021", "warehouse": "wh-west-2", "tier": "ground"},
    ),
    PlannedOperation(
        receipt_type="egress",
        caller="shipping-service",
        callee="carrier-api.example",
        action="POST /v1/labels",
        resource="https://carrier-api.example/v1/labels",
        outcome="allowed",
        payload={"order_id": "ord-4021", "carrier": "pacific-parcel", "weight_g": 620},
    ),
)


def plan_operations(*, count: int = 5, order_id: str | None = None) -> list[dict[str, Any]]:
    """Return a deterministic list of ``count`` hop/egress operations to execute."""
    if count < 1:
        raise ValueError("count must be >= 1")
    planned: list[dict[str, Any]] = []
    for idx in range(count):
        template = DEFAULT_OPERATIONS[idx % len(DEFAULT_OPERATIONS)]
        if order_id and order_id != "ord-4021":
            payload = {**template.payload, "order_id": order_id}
            resource = template.resource.replace("ord-4021", order_id)
            op = PlannedOperation(
                receipt_type=template.receipt_type,
                caller=template.caller,
                callee=template.callee,
                action=template.action,
                resource=resource,
                outcome=template.outcome,
                payload=payload,
            )
        else:
            op = template
        planned.append(op.to_record_input())
    return planned


@dataclass
class GatewayAttemptCounter:
    """Out-of-band attempt counter owned by the gateway, independent of the ledger writer."""

    _counts: dict[str, int] = field(default_factory=dict)

    def record_attempt(self, session_id: str) -> int:
        """Increment and return the gateway attempt count for ``session_id``."""
        new_count = self._counts.get(session_id, 0) + 1
        self._counts[session_id] = new_count
        return new_count

    def count_for(self, session_id: str) -> int:
        """Return total observed attempts for ``session_id``."""
        return self._counts.get(session_id, 0)

    def reset_session(self, session_id: str) -> None:
        """Clear counter state for ``session_id``."""
        self._counts.pop(session_id, None)
