from __future__ import annotations

from dataclasses import replace

import pytest

from app.utils import parse_iso
from helpers import PAYLOAD, Emulator, running_app, wait_status

pytestmark = pytest.mark.anyio


async def test_global_gate_spaces_parallel_users(settings):
    spaced = replace(settings, poll_gate_seconds=0.2)
    emu = Emulator()
    payload2 = {**PAYLOAD, "phone": "+79990000002", "inn": "770987654321"}
    async with running_app(spaced, emu) as (client, app):
        assert (await client.post("/api/users/bind", json=PAYLOAD)).status_code == 201
        assert (await client.post("/api/users/bind", json=payload2)).status_code == 201
        await wait_status(client, PAYLOAD["inn"], "COMPLETED", timeout=10)
        await wait_status(client, payload2["inn"], "COMPLETED", timeout=10)
        rows = await app.state.db.fetchall(
            """SELECT created_at FROM soap_audit
               WHERE direction='OUTGOING'
                 AND (method_name='GetMessageRequest' OR business_method='GetBindPartnerStatusRequest')
               ORDER BY id""")
        assert len(rows) == 6  # по 3 гейт-отправки на пользователя
        stamps = [parse_iso(r["created_at"]) for r in rows]
        gaps = [(b - a).total_seconds() for a, b in zip(stamps, stamps[1:])]
        assert min(gaps) >= 0.15, gaps
