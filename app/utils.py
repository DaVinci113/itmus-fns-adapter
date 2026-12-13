from __future__ import annotations

from datetime import datetime, timezone

_FMT = "%Y-%m-%dT%H:%M:%S.%fZ"  # фиксированная ширина -> сравнение строк = сравнение времени


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(_FMT)


def parse_iso(value: str) -> datetime:
    return datetime.strptime(value, _FMT).replace(tzinfo=timezone.utc)


def local(tag: str) -> str:
    """Локальное имя XML-тега без namespace."""
    return tag.rsplit("}", 1)[-1]
