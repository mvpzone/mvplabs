"""Injectable UTC clock for deterministic X.509 SVID and STS token expiry tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Protocol


class Clock(Protocol):
    """Minimal UTC clock protocol used by certificate and token verifiers."""

    def now(self) -> datetime: ...


class _SystemClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)


system_clock: Clock = _SystemClock()


class ManualClock:
    """Deterministic clock for offline tests; advance time without sleeping."""

    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 12, 9, 10, 0, 0, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: int) -> datetime:
        self._now = self._now + timedelta(seconds=seconds)
        return self._now

    def set(self, moment: datetime) -> datetime:
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        self._now = moment.astimezone(timezone.utc)
        return self._now


def format_utc(dt: datetime) -> str:
    """Format a timezone-aware datetime as canonical ISO-8601 UTC."""
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
