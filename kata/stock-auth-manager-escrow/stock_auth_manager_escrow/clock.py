"""Injectable UTC clock for deterministic tests in ``stock_auth_manager_escrow``."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Callable

Clock = Callable[[], datetime]

DEFAULT_START = datetime(2026, 12, 9, 17, 0, 0, tzinfo=timezone.utc)


def system_clock() -> datetime:
    """Return the current UTC time."""
    return datetime.now(timezone.utc)


def format_utc(dt: datetime) -> str:
    """Format a UTC datetime as ISO-8601 with trailing ``Z``."""
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_utc(value: str) -> datetime:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime."""
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def add_seconds(dt: datetime, seconds: float) -> datetime:
    """Return ``dt`` shifted forward by ``seconds``."""
    return dt + timedelta(seconds=seconds)


class ManualClock:
    """Deterministic UTC clock whose current time advances only when tests call ``advance``."""

    def __init__(self, start: datetime = DEFAULT_START) -> None:
        self._now = start.astimezone(timezone.utc)

    def __call__(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> datetime:
        self._now = self._now + timedelta(seconds=seconds)
        return self._now

    def set(self, dt: datetime) -> datetime:
        self._now = dt.astimezone(timezone.utc)
        return self._now
