from __future__ import annotations

import asyncio
import json
import logging
from datetime import timedelta

from . import limiter
from . import repositories as repo
from .config import Settings
from .db import Database
from .soap import envelopes
from .soap.client import CallResult, SoapClient
from .utils import iso, parse_iso, utcnow

log = logging.getLogger("worker")

# Общий шлюз 1 запрос / 5 с действует на ВСЕ исходящие запросы,
# включая инициирующую отправку привязки (строгая трактовка лимитов).
_GATED_KINDS = {"SEND_BIND", "POLL_MESSAGE", "POLL_STATUS", "SEND_STATUS"}


class Worker:
    """Единственный фоновый воркер: разбирает персистентную очередь SOAP-задач.

    Очередь не отклоняет задачи при превышении лимитов — они ждут not_before.
    Дедупликация: частичный unique-индекс (kind, user) среди активных задач.
    """

    def __init__(self, db: Database, client: SoapClient, settings: Settings):
        self._db = db
        self._client = client
        self._s = settings
        self._stop = asyncio.Event()
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        await repo.reset_inflight(self._db)
        self._stop.clear()
        self._task = asyncio.create_task(self._loop(), name="soap-worker")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                task = await repo.claim_ready(self._db)
                if task is None:
                    await asyncio.sleep(self._s.worker_tick)
                    continue
                await self._execute(task)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("ошибка итерации воркера")
                await asyncio.sleep(self._s.worker_tick)

    async def _execute(self, task) -> None:
        db = self._db
        user = await repo.get_user(db, task["user_id"])
        now = utcnow()
        if user is None or user["status"] in ("COMPLETED", "FAILED"):
            await repo.finish_task(db, task["id"], "CANCELLED")
            return
        if now >= parse_iso(user["deadline_at"]):
            await self._terminal_fail(
                task, user, f"Дедлайн заявки истёк (TTL {int(self._s.application_ttl_seconds)} с)")
            return

        kind = task["kind"]
        if kind in _GATED_KINDS:
            delay = await limiter.poll_gate_delay(db, self._s, now)
            if kind == "SEND_STATUS":
                delay = max(delay, await limiter.status_cycle_delay(
                    db, self._s, user["application_id"], now))
            if delay > 0:
                await repo.reschedule_task(
                    db, task["id"], not_before=iso(now + timedelta(seconds=delay)))
                return

        try:
            if kind == "SEND_BIND":
                await self._send_bind(task, user)
            elif kind == "POLL_MESSAGE":
                await self._poll_message(task, user)
            elif kind == "SEND_STATUS":
                await self._send_status(task, user)
            elif kind == "POLL_STATUS":
                await self._poll_status(task, user)
        except Exception as exc:
            log.exception("задача %s упала", task["id"])
            await self._failure(task, user, CallResult(
                ok=False, retryable=True, error=f"{type(exc).__name__}: {exc}"))

    # ---------- шаги state machine ----------

    async def _send_bind(self, task, user) -> None:
        perms = json.loads(user["requested_permissions"])
        res = await self._client.call(
            envelopes.send_bind(user["phone"], perms),
            method_name="SendMessageRequest", business_method="PostBindPartnerWithPhoneRequest",
            user_id=user["id"])
        if res.ok and res.parsed and res.parsed.message_id:
            async with self._db.transaction():
                await repo.update_user(self._db, user["id"], message_id=res.parsed.message_id)
                await repo.finish_task(self._db, task["id"], "DONE")
                await repo.enqueue(self._db, user["id"], "POLL_MESSAGE")
        else:
            await self._failure(task, user, res, expect="MessageId")

    async def _poll_message(self, task, user) -> None:
        res = await self._client.call(
            envelopes.get_message(user["message_id"]),
            method_name="GetMessageRequest", user_id=user["id"], message_id=user["message_id"])
        if not res.ok:
            return await self._failure(task, user, res)
        p = res.parsed
        if p.processing_status == "COMPLETED":
            if p.platform_error_code:
                return await self._terminal_fail(
                    task, user, f"{p.platform_error_code}: {p.platform_error_text}")
            if not p.application_id:
                return await self._failure(task, user, CallResult(
                    ok=False, retryable=True, error="COMPLETED, но нет Id заявки"))
            async with self._db.transaction():
                await repo.update_user(self._db, user["id"],
                                       application_id=p.application_id, status="IN_PROGRESS")
                await repo.finish_task(self._db, task["id"], "DONE")
                await repo.enqueue(self._db, user["id"], "SEND_STATUS")
        elif p.processing_status == "PROCESSING":
            async with self._db.transaction():
                await repo.finish_task(self._db, task["id"], "DONE")
                await repo.enqueue(self._db, user["id"], "POLL_MESSAGE")
        elif p.processing_status == "FAILED":
            await self._terminal_fail(task, user, "ProcessingStatus=FAILED")
        else:
            await self._failure(task, user, CallResult(
                ok=False, retryable=True, error=f"Неизвестный ProcessingStatus: {p.processing_status}"))

    async def _send_status(self, task, user) -> None:
        res = await self._client.call(
            envelopes.send_status(user["application_id"]),
            method_name="SendMessageRequest", business_method="GetBindPartnerStatusRequest",
            user_id=user["id"], message_id=user["application_id"])
        if res.ok and res.parsed and res.parsed.message_id:
            async with self._db.transaction():
                await repo.update_user(self._db, user["id"], status_message_id=res.parsed.message_id)
                await repo.finish_task(self._db, task["id"], "DONE")
                await repo.enqueue(self._db, user["id"], "POLL_STATUS")
        else:
            await self._failure(task, user, res, expect="MessageId")

    async def _poll_status(self, task, user) -> None:
        res = await self._client.call(
            envelopes.get_message(user["status_message_id"]),
            method_name="GetMessageRequest", user_id=user["id"], message_id=user["status_message_id"])
        if not res.ok:
            return await self._failure(task, user, res)
        p = res.parsed
        if p.processing_status == "PROCESSING":
            async with self._db.transaction():
                await repo.finish_task(self._db, task["id"], "DONE")
                await repo.enqueue(self._db, user["id"], "POLL_STATUS")
            return
        if p.processing_status != "COMPLETED":
            if p.processing_status == "FAILED":
                return await self._terminal_fail(task, user, "ProcessingStatus=FAILED")
            return await self._failure(task, user, CallResult(
                ok=False, retryable=True, error=f"Неизвестный ProcessingStatus: {p.processing_status}"))
        if p.platform_error_code:
            return await self._terminal_fail(
                task, user, f"{p.platform_error_code}: {p.platform_error_text}")
        if p.result == "COMPLETED":
            if not p.inn:
                return await self._terminal_fail(task, user, "COMPLETED, но ИНН не передан")
            # Сохраняем ровно то, что подтвердила ФНС: без подмены запрошенными
            # правами, если список подтверждённых оказался пуст.
            confirmed = p.permissions
            async with self._db.transaction():
                await repo.update_user(
                    self._db, user["id"], status="COMPLETED", inn=p.inn,
                    confirmed_permissions=json.dumps(confirmed, ensure_ascii=False),
                    completed_at=iso(utcnow()), considered_at=p.consideration_date)
                await repo.finish_task(self._db, task["id"], "DONE")
        elif p.result == "FAILED":
            await self._terminal_fail(task, user, "Заявка отклонена (Result=FAILED)")
        elif p.result == "IN_PROGRESS":
            delay = await limiter.status_cycle_delay(
                self._db, self._s, user["application_id"], utcnow())
            async with self._db.transaction():
                await repo.finish_task(self._db, task["id"], "DONE")
                await repo.enqueue(self._db, user["id"], "SEND_STATUS",
                                   not_before=iso(utcnow() + timedelta(seconds=delay)))
        else:
            await self._failure(task, user, CallResult(
                ok=False, retryable=True, error=f"Неизвестный Result: {p.result}"))

    # ---------- ошибки / терминальные состояния ----------

    async def _failure(self, task, user, res: CallResult, *, expect: str | None = None) -> None:
        error = res.error or (f"В ответе нет {expect}" if expect else "Неизвестная ошибка")
        attempts = task["attempts"] + 1
        if not res.retryable or attempts > self._s.soap_max_retries:
            await self._terminal_fail(task, user, error)
            return
        delay = self._s.retry_backoff_base * (2 ** (attempts - 1))
        await repo.reschedule_task(
            self._db, task["id"],
            not_before=iso(utcnow() + timedelta(seconds=delay)),
            attempts=attempts, error=error)

    async def _terminal_fail(self, task, user, error: str) -> None:
        async with self._db.transaction():
            await repo.update_user(self._db, user["id"], status="FAILED", error_text=error)
            await repo.cancel_user_tasks(self._db, user["id"])
            await repo.finish_task(self._db, task["id"], "DONE")
