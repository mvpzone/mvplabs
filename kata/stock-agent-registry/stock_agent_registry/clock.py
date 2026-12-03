"""Injectable UTC clock for deterministic registry and gateway witness timestamps."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Protocol


class Clock(Protocol):
    """Minimal UTC clock interface."""

    def now(self) -> datetime: ...

    def iso(self) -> str: ...


class SystemClock:
    """Real wall-clock UTC time."""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def iso(self) -> str:
        return self.now().isoformat().replace("+00:00", "Z")


class ManualClock:
    """Deterministic controllable UTC clock for offline tests."""

    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self._now

    def iso(self) -> str:
        return self._now.isoformat().replace("+00:00", "Z")

    def advance(self, seconds: int = 1) -> datetime:
        self._now = self._now + timedelta(seconds=seconds)
        return self._now


system_clock = SystemClock()
