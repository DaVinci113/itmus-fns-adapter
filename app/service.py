from __future__ import annotations

from . import repositories as repo
from .config import Settings
from .db import Database


class BindConflict(Exception):
    def __init__(self, user, reason: str):
        self.user = user
        self.reason = reason


async def bind_user(db: Database, *, full_name: str, phone: str, declared_inn: str | None,
                    permissions: list[str], settings: Settings):
    """Идемпотентность: одна активная заявка на телефон; после FAILED — можно заново."""
    async with db.transaction():
        existing = await repo.latest_user_by_phone(db, phone)
        if existing is not None:
            if existing["status"] in ("PENDING", "IN_PROGRESS"):
                raise BindConflict(existing, "По этому телефону уже есть активная заявка")
            if existing["status"] == "COMPLETED":
                raise BindConflict(existing, "Пользователь уже привязан к партнёру")
        user = await repo.create_user(
            db, full_name=full_name, phone=phone, declared_inn=declared_inn,
            permissions=permissions, ttl_seconds=settings.application_ttl_seconds)
        await repo.enqueue(db, user["id"], "SEND_BIND")
    return user
