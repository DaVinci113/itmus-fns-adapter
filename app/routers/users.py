from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import repositories as repo, service
from ..schemas import AuditOut, BindRequest, UserOut, audit_out, user_out, validate_bind

router = APIRouter(prefix="/api/users", tags=["users"])


async def _get_user_or_404(request: Request, inn: str):
    if not re.fullmatch(r"\d{10}|\d{12}", inn):
        raise HTTPException(status_code=404, detail="Пользователь не найден")
    row = await repo.find_user_by_inn(request.app.state.db, inn)
    if row is None:
        raise HTTPException(status_code=404, detail="Пользователь не найден")
    return row


@router.post("/bind", response_model=UserOut, status_code=201)
async def bind(payload: BindRequest, request: Request):
    try:
        payload = validate_bind(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    try:
        user = await service.bind_user(
            request.app.state.db,
            full_name=payload.full_name, phone=payload.phone,
            declared_inn=payload.inn, permissions=payload.permissions,
            settings=request.app.state.settings)
    except service.BindConflict as exc:
        return JSONResponse(status_code=409,
                            content={"detail": exc.reason, "user": user_out(exc.user)})
    return user_out(user)


@router.get("/{inn}", response_model=UserOut)
async def get_user(inn: str, request: Request):
    return user_out(await _get_user_or_404(request, inn))


@router.get("/{inn}/audit", response_model=list[AuditOut])
async def get_user_audit(inn: str, request: Request, limit: int = 200):
    row = await _get_user_or_404(request, inn)
    rows = await repo.audit_for_user(request.app.state.db, row["id"], limit)
    return [audit_out(r) for r in rows]
