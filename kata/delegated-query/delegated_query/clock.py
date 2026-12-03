"""Injectable UTC clock helpers for deterministic JWT expiry and audit timestamps."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone

Clock = Callable[[], datetime]

DEFAULT_EPOCH = datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc)


def system_clock() -> datetime:
    """Return the current UTC timestamp."""
    return datetime.now(timezone.utc)


class ManualClock:
    """Deterministic clock that advances only when explicitly moved."""

    def __init__(self, start: datetime | None = None) -> None:
        current = start if start is not None else DEFAULT_EPOCH
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        self._now = current.astimezone(timezone.utc)

    def __call__(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> datetime:
        """Move the clock forward (or backward) by ``seconds``."""
        self._now = self._now + timedelta(seconds=seconds)
        return self._now


def to_epoch_seconds(ts: datetime) -> int:
    """Convert a UTC-aware datetime to integer POSIX epoch seconds."""
    return int(ts.astimezone(timezone.utc).timestamp())


def format_utc(ts: datetime) -> str:
    """Serialize a UTC datetime as an ISO-8601 string with a ``Z`` suffix."""
    return ts.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
