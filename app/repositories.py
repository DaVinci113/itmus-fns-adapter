from __future__ import annotations

import json
from datetime import timedelta

from .db import Database
from .utils import iso, utcnow

_USER_UPDATABLE = {
    "status", "inn", "confirmed_permissions", "message_id", "application_id",
    "status_message_id", "error_text", "completed_at", "considered_at",
}


# ---------------- users ----------------

async def create_user(db: Database, *, full_name: str, phone: str, declared_inn: str | None,
                      permissions: list[str], ttl_seconds: float):
    now = utcnow()
    cur = await db.execute(
        """INSERT INTO users (full_name, phone, declared_inn, status, requested_permissions,
                              created_at, updated_at, deadline_at)
           VALUES (?, ?, ?, 'PENDING', ?, ?, ?, ?)""",
        (full_name, phone, declared_inn, json.dumps(permissions, ensure_ascii=False),
         iso(now), iso(now), iso(now + timedelta(seconds=ttl_seconds))),
    )
    return await get_user(db, cur.lastrowid)


async def get_user(db: Database, user_id: int):
    return await db.fetchone("SELECT * FROM users WHERE id = ?", (user_id,))


async def latest_user_by_phone(db: Database, phone: str):
    return await db.fetchone("SELECT * FROM users WHERE phone = ? ORDER BY id DESC LIMIT 1", (phone,))


async def find_user_by_inn(db: Database, inn: str):
    """Сначала подтверждённый ИНН, затем заявленный клиентом."""
    row = await db.fetchone("SELECT * FROM users WHERE inn = ? ORDER BY id DESC LIMIT 1", (inn,))
    if row is None:
        row = await db.fetchone(
            "SELECT * FROM users WHERE declared_inn = ? ORDER BY id DESC LIMIT 1", (inn,))
    return row


async def update_user(db: Database, user_id: int, **fields) -> None:
    assert set(fields) <= _USER_UPDATABLE, f"недопустимые поля: {set(fields) - _USER_UPDATABLE}"
    assignments = ", ".join(f"{name} = ?" for name in fields)
    await db.execute(
        f"UPDATE users SET {assignments}, updated_at = ? WHERE id = ?",
        (*fields.values(), iso(utcnow()), user_id),
    )


# ---------------- audit ----------------

async def audit_log(db: Database, *, direction: str, method_name: str, payload: str,
                    business_method: str | None = None, user_id: int | None = None,
                    message_id: str | None = None, http_status: int | None = None,
                    soap_status: str | None = None, error_text: str | None = None) -> int:
    cur = await db.execute(
        """INSERT INTO soap_audit (created_at, direction, method_name, business_method, payload,
                                   related_user_id, related_message_id, http_status, soap_status, error_text)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (iso(utcnow()), direction, method_name, business_method, payload,
         user_id, message_id, http_status, soap_status, error_text),
    )
    return cur.lastrowid


async def audit_set_http(db: Database, audit_id: int, http_status: int) -> None:
    await db.execute("UPDATE soap_audit SET http_status = ? WHERE id = ?", (http_status, audit_id))


async def audit_for_user(db: Database, user_id: int, limit: int = 200):
    return await db.fetchall(
        "SELECT * FROM soap_audit WHERE related_user_id = ? ORDER BY id LIMIT ?", (user_id, limit))


# ---------------- queue ----------------

async def enqueue(db: Database, user_id: int, kind: str, *, not_before: str | None = None) -> bool:
    now = iso(utcnow())
    cur = await db.execute(
        """INSERT INTO soap_queue (user_id, kind, dedup_key, not_before, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT (dedup_key) WHERE status IN ('QUEUED','IN_FLIGHT') DO NOTHING""",
        (user_id, kind, f"{kind}:{user_id}", not_before or now, now, now),
    )
    return cur.rowcount > 0


async def claim_ready(db: Database):
    """Забирает одну готовую задачу. Воркер один, но claim сделан через
    условный UPDATE — безопасен и при нескольких воркерах (PostgreSQL)."""
    now = iso(utcnow())
    row = await db.fetchone(
        """SELECT id FROM soap_queue
           WHERE status = 'QUEUED' AND not_before <= ?
           ORDER BY not_before, id LIMIT 1""", (now,))
    if row is None:
        return None
    cur = await db.execute(
        "UPDATE soap_queue SET status = 'IN_FLIGHT', updated_at = ? "
        "WHERE id = ? AND status = 'QUEUED'", (now, row["id"]))
    if cur.rowcount == 0:
        return None
    return await db.fetchone("SELECT * FROM soap_queue WHERE id = ?", (row["id"],))


async def finish_task(db: Database, task_id: int, status: str, *, error: str | None = None) -> None:
    await db.execute(
        "UPDATE soap_queue SET status = ?, last_error = ?, updated_at = ? WHERE id = ?",
        (status, error, iso(utcnow()), task_id),
    )


async def reschedule_task(db: Database, task_id: int, *, not_before: str,
                          attempts: int | None = None, error: str | None = None) -> None:
    if attempts is None:
        await db.execute(
            "UPDATE soap_queue SET status = 'QUEUED', not_before = ?, last_error = ?, updated_at = ? "
            "WHERE id = ?", (not_before, error, iso(utcnow()), task_id))
    else:
        await db.execute(
            "UPDATE soap_queue SET status = 'QUEUED', not_before = ?, attempts = ?, last_error = ?, "
            "updated_at = ? WHERE id = ?", (not_before, attempts, error, iso(utcnow()), task_id))


async def cancel_user_tasks(db: Database, user_id: int) -> None:
    await db.execute(
        "UPDATE soap_queue SET status = 'CANCELLED', updated_at = ? "
        "WHERE user_id = ? AND status IN ('QUEUED','IN_FLIGHT')",
        (iso(utcnow()), user_id),
    )


async def reset_inflight(db: Database) -> None:
    """Восстановление после рестарта: незавершённые задачи возвращаются в очередь."""
    await db.execute(
        "UPDATE soap_queue SET status = 'QUEUED', updated_at = ? WHERE status = 'IN_FLIGHT'",
        (iso(utcnow()),),
    )


# ---------------- выборки для rate limiter ----------------

async def last_poll_send(db: Database) -> str | None:
    """Последняя отправка, подпадающая под общий шлюз 5 с
    (все транспортные операции + статус-запросы)."""
    row = await db.fetchone(
        """SELECT MAX(created_at) AS ts FROM soap_audit
           WHERE direction = 'OUTGOING'
             AND (method_name = 'GetMessageRequest' OR business_method = 'GetBindPartnerStatusRequest')""")
    return row["ts"]


async def status_sends(db: Database, application_id: str, since_iso: str) -> list[str]:
    """Отправки GetBindPartnerStatusRequest по конкретной заявке с момента since_iso."""
    rows = await db.fetchall(
        """SELECT created_at FROM soap_audit
           WHERE direction = 'OUTGOING' AND business_method = 'GetBindPartnerStatusRequest'
             AND related_message_id = ? AND created_at >= ?
           ORDER BY created_at""",
        (application_id, since_iso),
    )
    return [row["created_at"] for row in rows]
