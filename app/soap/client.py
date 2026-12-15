from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import httpx

from .. import repositories as repo
from ..config import Settings
from ..db import Database
from . import parsing

log = logging.getLogger("soap.client")


@dataclass
class CallResult:
    ok: bool                     # транспорт и SOAP без ошибок (SmzPlatformError — бизнес-результат, ok=True)
    retryable: bool              # имеет смысл повторять
    http_status: int | None = None
    parsed: parsing.Parsed | None = None
    error: str | None = None


class SoapClient:
    """httpx + аудит каждого запроса/ответа, включая сетевые сбои.

    OUTGOING-запись пишется ДО отправки — поэтому даже оборванный запрос
    остаётся в аудит-логе. INCOMING — сразу после ответа (или ошибки).
    """

    def __init__(self, http: httpx.AsyncClient, db: Database, settings: Settings):
        self._http = http
        self._db = db
        self._s = settings

    async def call(self, xml: str, *, method_name: str, business_method: str | None = None,
                   user_id: int | None = None, message_id: str | None = None) -> CallResult:
        out_id = await repo.audit_log(
            self._db, direction="OUTGOING", method_name=method_name,
            business_method=business_method, payload=xml,
            user_id=user_id, message_id=message_id)
        try:
            resp = await self._http.post(
                self._s.soap_endpoint, content=xml.encode("utf-8"),
                headers={"Content-Type": "text/xml; charset=utf-8"})
        except httpx.HTTPError as exc:
            error = f"{type(exc).__name__}: {exc}"
            await repo.audit_log(
                self._db, direction="INCOMING", method_name=method_name,
                business_method=business_method, payload="", user_id=user_id,
                message_id=message_id, error_text=error)
            return CallResult(ok=False, retryable=True, error=error)

        await repo.audit_set_http(self._db, out_id, resp.status_code)

        parsed: parsing.Parsed | None = None
        error: str | None = None
        try:
            parsed = parsing.parse(resp.text)
        except ET.ParseError as exc:
            error = f"Некорректный XML в ответе: {exc}"

        soap_status = None
        if parsed is not None:
            soap_status = (parsed.processing_status or parsed.result
                           or ("FAULT" if parsed.fault_text else None))
            if parsed.fault_text:
                error = f"SOAP Fault [{parsed.fault_code}]: {parsed.fault_text}"
            elif parsed.platform_error_code:
                error = f"{parsed.platform_error_code}: {parsed.platform_error_text}"

        await repo.audit_log(
            self._db, direction="INCOMING", method_name=method_name,
            business_method=(parsed.business_method if parsed and parsed.business_method
                             else business_method),
            payload=resp.text, user_id=user_id,
            message_id=message_id or (parsed.message_id if parsed else None),
            http_status=resp.status_code, soap_status=soap_status, error_text=error)

        if parsed is None:
            return CallResult(ok=False, retryable=True, http_status=resp.status_code, error=error)
        if parsed.fault_text:
            return CallResult(ok=False, retryable=True, http_status=resp.status_code,
                              parsed=parsed, error=error)
        if resp.status_code >= 500:
            return CallResult(ok=False, retryable=True, http_status=resp.status_code,
                              parsed=parsed, error=error or f"HTTP {resp.status_code}")
        if resp.status_code >= 400:
            return CallResult(ok=False, retryable=False, http_status=resp.status_code,
                              parsed=parsed, error=error or f"HTTP {resp.status_code}")
        return CallResult(ok=True, retryable=False, http_status=resp.status_code, parsed=parsed)
