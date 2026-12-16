from __future__ import annotations

from datetime import datetime, timedelta

from . import repositories as repo
from .config import Settings
from .db import Database
from .utils import iso, parse_iso


async def poll_gate_delay(db: Database, settings: Settings, now: datetime) -> float:
    """Общий шлюз: не чаще 1 запроса в poll_gate_seconds суммарно
    на все исходящие запросы (включая инициирующую отправку).

    Источник истины — аудит-лог OUTGOING: переживает рестарт, считает
    и ретраи (каждая фактическая отправка учитывается).
    """
    ts = await repo.last_poll_send(db)
    if not ts:
        return 0.0
    elapsed = (now - parse_iso(ts)).total_seconds()
    return max(0.0, settings.poll_gate_seconds - elapsed)


async def status_cycle_delay(db: Database, settings: Settings,
                             application_id: str, now: datetime) -> float:
    """Лимиты GetBindPartnerStatusRequest по одной заявке:
    скользящее окно status_max_per_window / status_window_seconds
    + минимальный интервал status_min_interval между циклами.
    """
    since = iso(now - timedelta(seconds=settings.status_window_seconds))
    sends = await repo.status_sends(db, application_id, since)
    delay = 0.0
    if len(sends) >= settings.status_max_per_window:
        oldest = parse_iso(sends[0])
        delay = max(delay, (oldest + timedelta(seconds=settings.status_window_seconds)
                            - now).total_seconds())
    if sends:
        last = parse_iso(sends[-1])
        delay = max(delay, settings.status_min_interval - (now - last).total_seconds())
    return max(0.0, delay)
