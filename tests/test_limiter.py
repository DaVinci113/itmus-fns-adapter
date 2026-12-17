from __future__ import annotations

import pytest

from app import repositories as repo
from app.config import Settings
from app.db import Database
from app.limiter import poll_gate_delay, status_cycle_delay
from app.utils import utcnow

pytestmark = pytest.mark.anyio


@pytest.fixture
def prod_settings():
    return Settings()  # боевые значения: 5 с / 720 с / 3600 с / 5


async def test_queue_dedup_and_recovery(tmp_path):
    db = Database(str(tmp_path / "q.db"))
    await db.connect()
    try:
        user = await repo.create_user(db, full_name="Т Т Т", phone="+79990000001",
                                      declared_inn=None, permissions=["INCOME_LIST"],
                                      ttl_seconds=86400)
        assert await repo.enqueue(db, user["id"], "SEND_BIND") is True
        assert await repo.enqueue(db, user["id"], "SEND_BIND") is False  # дубль
        task = await repo.claim_ready(db)
        assert task["kind"] == "SEND_BIND"
        assert await repo.enqueue(db, user["id"], "SEND_BIND") is False  # IN_FLIGHT тоже дубль
        await repo.reset_inflight(db)                                   # рестарт
        task2 = await repo.claim_ready(db)
        assert task2["id"] == task["id"]
        await repo.finish_task(db, task["id"], "DONE")
        assert await repo.enqueue(db, user["id"], "SEND_BIND") is True  # после DONE можно
    finally:
        await db.close()


async def test_poll_gate(tmp_path, prod_settings):
    db = Database(str(tmp_path / "g.db"))
    await db.connect()
    try:
        now = utcnow()
        assert await poll_gate_delay(db, prod_settings, now) == 0.0
        await repo.audit_log(db, direction="OUTGOING", method_name="GetMessageRequest", payload="<x/>")
        delay = await poll_gate_delay(db, prod_settings, utcnow())
        assert 4.5 < delay <= 5.0
        # GetBindPartnerStatusRequest тоже входит в общий шлюз
        await repo.audit_log(db, direction="OUTGOING", method_name="SendMessageRequest",
                             business_method="GetBindPartnerStatusRequest", payload="<x/>",
                             message_id="app-1")
        delay = await poll_gate_delay(db, prod_settings, utcnow())
        assert 4.5 < delay <= 5.0
    finally:
        await db.close()


async def test_status_window_and_interval(tmp_path, prod_settings):
    db = Database(str(tmp_path / "s.db"))
    await db.connect()
    try:
        now = utcnow()
        assert await status_cycle_delay(db, prod_settings, "app-1", now) == 0.0
        await repo.audit_log(db, direction="OUTGOING", method_name="SendMessageRequest",
                             business_method="GetBindPartnerStatusRequest", payload="<x/>",
                             message_id="app-1")
        delay = await status_cycle_delay(db, prod_settings, "app-1", utcnow())
        assert 700 < delay <= 720          # минимальный интервал
        assert await status_cycle_delay(db, prod_settings, "app-2", utcnow()) == 0.0
        for _ in range(4):
            await repo.audit_log(db, direction="OUTGOING", method_name="SendMessageRequest",
                                 business_method="GetBindPartnerStatusRequest", payload="<x/>",
                                 message_id="app-1")
        delay = await status_cycle_delay(db, prod_settings, "app-1", utcnow())
        assert 3500 < delay <= 3600        # 5 запросов в час исчерпаны — ждём окно
    finally:
        await db.close()
