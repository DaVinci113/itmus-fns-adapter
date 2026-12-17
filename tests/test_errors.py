from __future__ import annotations

from dataclasses import replace

import httpx
import pytest

from app import repositories as repo
from helpers import (PAYLOAD, Emulator, running_app, wait_status, xml_bind_completed,
                     xml_fault, xml_platform_error, xml_processing_failed,
                     xml_send_response, xml_status)

pytestmark = pytest.mark.anyio


async def test_network_error_retry_then_success(settings):
    emu = Emulator()
    state = {"n": 0}

    def handler(request):
        state["n"] += 1
        if state["n"] == 1:
            raise httpx.ConnectError("connection refused", request=request)
        return emu(request)

    async with running_app(settings, handler) as (client, app):
        await client.post("/api/users/bind", json=PAYLOAD)
        user = await wait_status(client, PAYLOAD["inn"], "COMPLETED")
        rows = await repo.audit_for_user(app.state.db, user["id"], limit=100)
        # сетевой сбой залогирован: INCOMING с пустым payload и error_text
        failed = [r for r in rows if r["direction"] == "INCOMING" and r["error_text"]]
        assert len(failed) == 1
        assert "ConnectError" in failed[0]["error_text"]
        assert failed[0]["payload"] == ""
        assert failed[0]["http_status"] is None
        # OUTGOING оборванного запроса тоже сохранён
        assert sum(r["direction"] == "OUTGOING" for r in rows) == 5


async def test_soap_fault_exhausts_retries(settings):
    emu = Emulator()

    def handler(request):
        body = request.content.decode()
        if "GetMessageRequest" in body:
            return httpx.Response(500, text=xml_fault("soap:Server", "сервис временно недоступен"))
        return emu(request)

    async with running_app(settings, handler) as (client, app):
        await client.post("/api/users/bind", json=PAYLOAD)
        user = await wait_status(client, PAYLOAD["inn"], "FAILED")
        assert "SOAP Fault" in user["error_text"]
        rows = await repo.audit_for_user(app.state.db, user["id"], limit=100)
        faults = [r for r in rows if r["soap_status"] == "FAULT"]
        assert len(faults) == 4  # 1 попытка + 3 ретрая
        assert all(r["http_status"] == 500 for r in faults)


async def test_processing_status_failed_is_terminal(settings):
    def handler(request):
        body = request.content.decode()
        if "SendMessageRequest" in body:
            return httpx.Response(200, text=xml_send_response("m-1"))
        return httpx.Response(200, text=xml_processing_failed())

    async with running_app(settings, handler) as (client, _):
        await client.post("/api/users/bind", json=PAYLOAD)
        user = await wait_status(client, PAYLOAD["inn"], "FAILED")
        assert user["error_text"] == "ProcessingStatus=FAILED"


async def test_platform_error_is_terminal(settings):
    def handler(request):
        body = request.content.decode()
        if "SendMessageRequest" in body:
            return httpx.Response(200, text=xml_send_response("m-1"))
        return httpx.Response(200, text=xml_platform_error(
            "TAXPAYER_NOT_FOUND", "Самозанятый с таким телефоном не зарегистрирован"))

    async with running_app(settings, handler) as (client, _):
        await client.post("/api/users/bind", json=PAYLOAD)
        user = await wait_status(client, PAYLOAD["inn"], "FAILED")
        assert "TAXPAYER_NOT_FOUND" in user["error_text"]


async def test_http_4xx_is_terminal(settings):
    def handler(request):
        return httpx.Response(400, text="<error>bad request</error>")

    async with running_app(settings, handler) as (client, app):
        await client.post("/api/users/bind", json=PAYLOAD)
        user = await wait_status(client, PAYLOAD["inn"], "FAILED")
        rows = await repo.audit_for_user(app.state.db, user["id"], limit=100)
        assert sum(r["direction"] == "OUTGOING" for r in rows) == 1  # без ретраев


async def test_application_ttl(settings):
    fast_ttl = replace(settings, application_ttl_seconds=0.2)
    emu = Emulator(status_results=["IN_PROGRESS"])
    async with running_app(fast_ttl, emu) as (client, _):
        await client.post("/api/users/bind", json=PAYLOAD)
        user = await wait_status(client, PAYLOAD["inn"], "FAILED", timeout=5)
        assert "Дедлайн" in user["error_text"]


async def test_rebind_after_failed(settings):
    box = {"emu": Emulator(status_results=["FAILED"])}
    async with running_app(settings, lambda req: box["emu"](req)) as (client, _):
        await client.post("/api/users/bind", json=PAYLOAD)
        first = await wait_status(client, PAYLOAD["inn"], "FAILED")
        box["emu"] = Emulator()  # новая заявка — успешный сценарий
        again = await client.post("/api/users/bind", json=PAYLOAD)
        assert again.status_code == 201
        assert again.json()["id"] != first["id"]
        second = await wait_status(client, PAYLOAD["inn"], "COMPLETED")
        assert second["id"] != first["id"]
        assert second["inn"] == "770123456703"


async def test_completed_without_permissions_not_substituted(settings):
    """COMPLETED без списка прав: сохраняем ровно то, что прислала ФНС (ничего)."""
    mids = {"bind": "aaaa1111-1111-1111-1111-111111111111",
            "status": "bbbb2222-2222-2222-2222-222222222222"}

    def handler(request):
        body = request.content.decode()
        if "SendMessageRequest" in body:
            if "PostBindPartnerWithPhoneRequest" in body:
                return httpx.Response(200, text=xml_send_response(mids["bind"]))
            return httpx.Response(200, text=xml_send_response(mids["status"]))
        if "GetMessageRequest" in body:
            if mids["bind"] in body:
                return httpx.Response(
                    200, text=xml_bind_completed("cccc3333-3333-3333-3333-333333333333"))
            return httpx.Response(
                200, text=xml_status("COMPLETED", inn="770123456703"))  # без Permissions
        return httpx.Response(500, text=xml_fault("soap:Server", "?"))

    async with running_app(settings, handler) as (client, _):
        await client.post("/api/users/bind", json=PAYLOAD)
        user = await wait_status(client, PAYLOAD["inn"], "COMPLETED")
        assert user["confirmed_permissions"] == []
