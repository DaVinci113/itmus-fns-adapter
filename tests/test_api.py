from __future__ import annotations

import pytest

from app import repositories as repo
from helpers import PAYLOAD, Emulator, running_app, wait_status

pytestmark = pytest.mark.anyio


async def test_bind_happy_path(settings):
    emu = Emulator()
    async with running_app(settings, emu) as (client, app):
        response = await client.post("/api/users/bind", json=PAYLOAD)
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["status"] == "PENDING"
        assert body["declared_inn"] == PAYLOAD["inn"]
        assert body["inn"] is None

        user = await wait_status(client, PAYLOAD["inn"], "COMPLETED")
        assert user["inn"] == "770123456703"
        assert user["confirmed_permissions"] == ["INCOME_LIST"]
        assert user["application_id"] == emu.app_id
        assert user["message_id"] == emu.bind_mid
        assert user["considered_at"] == "2026-12-15T10:00:00Z"

        # аудит: 4 пары запрос/ответ, полные XML
        rows = await repo.audit_for_user(app.state.db, user["id"], limit=100)
        assert len(rows) == 8
        assert [r["direction"] for r in rows] == ["OUTGOING", "INCOMING"] * 4
        assert [r["method_name"] for r in rows] == [
            "SendMessageRequest", "SendMessageRequest",
            "GetMessageRequest", "GetMessageRequest",
            "SendMessageRequest", "SendMessageRequest",
            "GetMessageRequest", "GetMessageRequest",
        ]
        assert rows[4]["business_method"] == "GetBindPartnerStatusRequest"
        assert rows[4]["related_message_id"] == emu.app_id
        assert all("<s:Envelope" in r["payload"] or "<soap:Envelope" in r["payload"]
                   for r in rows)
        assert all(r["http_status"] == 200 for r in rows if r["direction"] == "INCOMING")

        # очередь пуста (все задачи DONE)
        active = await app.state.db.fetchall(
            "SELECT * FROM soap_queue WHERE status IN ('QUEUED','IN_FLIGHT')")
        assert active == []

        audit_api = await client.get(f"/api/users/{PAYLOAD['inn']}/audit")
        assert audit_api.status_code == 200
        assert len(audit_api.json()) == 8


async def test_processing_and_in_progress_cycles(settings):
    emu = Emulator(bind_processing_polls=2, status_processing_polls=1,
                   status_results=["IN_PROGRESS", "COMPLETED"])
    async with running_app(settings, emu) as (client, _):
        await client.post("/api/users/bind", json=PAYLOAD)
        user = await wait_status(client, PAYLOAD["inn"], "COMPLETED", timeout=8)
        assert user["inn"] == "770123456703"
        assert emu.bind_polls == 3            # 2 PROCESSING + 1 COMPLETED
        assert emu.status_sent == 2           # два статус-цикла с интервалом


async def test_conflict_while_active(settings):
    emu = Emulator(bind_processing_polls=10**6)   # вечно PROCESSING
    async with running_app(settings, emu) as (client, _):
        first = await client.post("/api/users/bind", json=PAYLOAD)
        assert first.status_code == 201
        second = await client.post("/api/users/bind", json=PAYLOAD)
        assert second.status_code == 409
        assert second.json()["user"]["status"] == "PENDING"


async def test_conflict_when_completed(settings):
    async with running_app(settings, Emulator()) as (client, _):
        await client.post("/api/users/bind", json=PAYLOAD)
        await wait_status(client, PAYLOAD["inn"], "COMPLETED")
        again = await client.post("/api/users/bind", json=PAYLOAD)
        assert again.status_code == 409


async def test_get_by_inn(settings):
    emu = Emulator(bind_processing_polls=10**6, inn="770999888777")
    async with running_app(settings, emu) as (client, _):
        assert (await client.get("/api/users/000000000000")).status_code == 404
        assert (await client.get("/api/users/abc")).status_code == 404
        await client.post("/api/users/bind", json=PAYLOAD)
        # до подтверждения находится по заявленному ИНН
        found = await client.get(f"/api/users/{PAYLOAD['inn']}")
        assert found.status_code == 200
        assert found.json()["status"] == "PENDING"


async def test_validation(settings):
    async with running_app(settings, Emulator()) as (client, _):
        bad_cases = [
            {**PAYLOAD, "phone": "12345"},
            {**PAYLOAD, "inn": "123"},
            {**PAYLOAD, "inn": "770123456704"},   # испорченное контрольное число
            {**PAYLOAD, "permissions": []},
            {**PAYLOAD, "permissions": ["HACK"]},
            {**PAYLOAD, "full_name": "   "},
        ]
        for payload in bad_cases:
            response = await client.post("/api/users/bind", json=payload)
            assert response.status_code == 422, (payload, response.text)
        # нормализация телефона 8 -> +7
        ok = await client.post("/api/users/bind", json={**PAYLOAD, "phone": "8 (999) 000-00-01"})
        assert ok.status_code == 201
        assert ok.json()["phone"] == "+79990000001"
