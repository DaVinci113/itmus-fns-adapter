from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager

import httpx

from app.main import create_app

NS_S = "http://schemas.xmlsoap.org/soap/envelope/"
NS_A = "urn://x-artefacts-gnivc-ru/inplat/servin/OpenApiAsyncMessageConsumerService/types/1.0"
NS_F = "urn://x-artefacts-gnivc-ru/ais3/SMZ/SmzPartnersIntegrationService/types/1.0"

# ИНН валиден по контрольным числам ФНС (проверено)
PAYLOAD = {
    "full_name": "Иванов Иван Иванович",
    "phone": "+79990000001",
    "inn": "770123456703",
    "permissions": ["INCOME_LIST"],
}


def _env(body: str) -> str:
    return (f'<?xml version="1.0" encoding="utf-8"?>'
            f'<soap:Envelope xmlns:soap="{NS_S}"><soap:Body>{body}</soap:Body></soap:Envelope>')


def xml_send_response(message_id: str) -> str:
    return _env(f'<SendMessageResponse xmlns="{NS_A}"><MessageId>{message_id}</MessageId></SendMessageResponse>')


def xml_processing() -> str:
    return _env(f'<GetMessageResponse xmlns="{NS_A}"><ProcessingStatus>PROCESSING</ProcessingStatus></GetMessageResponse>')


def xml_bind_completed(application_id: str) -> str:
    return _env(
        f'<GetMessageResponse xmlns="{NS_A}"><ProcessingStatus>COMPLETED</ProcessingStatus>'
        f"<Message>"
        f'<PostBindPartnerWithPhoneResponse xmlns="{NS_F}"><Id>{application_id}</Id></PostBindPartnerWithPhoneResponse>'
        f"</Message></GetMessageResponse>")


def xml_status(result: str, inn: str | None = None, perms=(), date: str | None = None) -> str:
    parts = [f"<Result>{result}</Result>"]
    if inn:
        parts.append(f"<Inn>{inn}</Inn>")
    parts += [f"<Permissions>{p}</Permissions>" for p in perms]
    if date:
        parts.append(f"<ConsiderationDate>{date}</ConsiderationDate>")
    return _env(
        f'<GetMessageResponse xmlns="{NS_A}"><ProcessingStatus>COMPLETED</ProcessingStatus>'
        f"<Message>"
        f'<GetBindPartnerStatusResponse xmlns="{NS_F}">{"".join(parts)}</GetBindPartnerStatusResponse>'
        f"</Message></GetMessageResponse>")


def xml_processing_failed() -> str:
    return _env(f'<GetMessageResponse xmlns="{NS_A}"><ProcessingStatus>FAILED</ProcessingStatus></GetMessageResponse>')


def xml_platform_error(code: str, text: str) -> str:
    return _env(
        f'<GetMessageResponse xmlns="{NS_A}"><ProcessingStatus>COMPLETED</ProcessingStatus>'
        f"<Message>"
        f'<SmzPlatformError xmlns="{NS_F}"><Code>{code}</Code><Message>{text}</Message></SmzPlatformError>'
        f"</Message></GetMessageResponse>")


def xml_fault(code: str, text: str) -> str:
    return _env(f"<soap:Fault><faultcode>{code}</faultcode><faultstring>{text}</faultstring></soap:Fault>")


class Emulator:
    """Фейковый SOAP-эмулятор: обработчик для httpx.MockTransport."""

    def __init__(self, *, bind_processing_polls: int = 0, status_processing_polls: int = 0,
                 status_results=("COMPLETED",), inn: str = "770123456703",
                 perms=("INCOME_LIST",)):
        self.bind_mid = "11111111-1111-1111-1111-111111111111"
        self.app_id = "22222222-2222-2222-2222-222222222222"
        self.status_mid = "33333333-3333-3333-3333-333333333333"
        self.bind_processing_polls = bind_processing_polls
        self.status_processing_polls = status_processing_polls
        self.status_results = list(status_results)
        self.inn = inn
        self.perms = tuple(perms)
        self.calls: list[str] = []
        self.bind_polls = 0
        self.status_polls = 0
        self.status_sent = 0
        self.status_completed_reads = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = request.content.decode("utf-8")
        self.calls.append(body)
        if "SendMessageRequest" in body:
            if "PostBindPartnerWithPhoneRequest" in body:
                return httpx.Response(200, text=xml_send_response(self.bind_mid))
            if "GetBindPartnerStatusRequest" in body:
                self.status_sent += 1
                return httpx.Response(200, text=xml_send_response(self.status_mid))
        if "GetMessageRequest" in body:
            if self.bind_mid in body:
                self.bind_polls += 1
                if self.bind_polls <= self.bind_processing_polls:
                    return httpx.Response(200, text=xml_processing())
                return httpx.Response(200, text=xml_bind_completed(self.app_id))
            if self.status_mid in body:
                self.status_polls += 1
                if self.status_polls <= self.status_processing_polls:
                    return httpx.Response(200, text=xml_processing())
                idx = min(self.status_completed_reads, len(self.status_results) - 1)
                self.status_completed_reads += 1
                result = self.status_results[idx]
                if result == "COMPLETED":
                    return httpx.Response(200, text=xml_status(
                        "COMPLETED", inn=self.inn, perms=self.perms,
                        date="2026-12-15T10:00:00Z"))
                return httpx.Response(200, text=xml_status(result))
        return httpx.Response(500, text=xml_fault("soap:Server", "неожиданный запрос"))


@asynccontextmanager
async def running_app(settings, handler):
    application = create_app(settings, soap_transport=httpx.MockTransport(handler))
    async with application.router.lifespan_context(application):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application),
                                     base_url="http://test") as client:
            yield client, application


async def wait_status(client, inn: str, expected: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        response = await client.get(f"/api/users/{inn}")
        assert response.status_code == 200, response.text
        last = response.json()
        if last["status"] == expected:
            return last
        await asyncio.sleep(0.02)
    raise AssertionError(f"ожидали статус {expected}, последнее состояние: {last}")
