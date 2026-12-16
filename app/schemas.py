from __future__ import annotations

import json
import re
from typing import List, Optional

from pydantic import BaseModel

# п.17 «Перечень разрешений на действия Партнёра от имени НП НПД»
PERMISSIONS = frozenset({
    "PAYMENT_INFORMATION", "TAX_PAYMENT", "INCOME_LIST", "INCOME_SUMMARY",
    "CANCEL_INCOME", "CANCEL_ANY_INCOME", "TAXPAYER_UPDATE", "PERMISSIONS_MGMT",
    "INCOME_REGISTRATION",
})

# Контрольные числа ИНН (стандартный алгоритм ФНС, 10 и 12 цифр)
_INN_W10 = (2, 4, 10, 3, 5, 9, 4, 6, 8)
_INN_W12_1 = (7, 2, 4, 10, 3, 5, 9, 4, 6, 8)
_INN_W12_2 = (3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8)


def validate_inn(value: str | None) -> str | None:
    """ИНН: 10 или 12 цифр + контрольные числа по алгоритму ФНС."""
    if value is None:
        return None
    if not value.isdigit() or len(value) not in (10, 12):
        raise ValueError("inn: 10 или 12 цифр")
    digits = [int(c) for c in value]
    if len(digits) == 10:
        if sum(d * w for d, w in zip(digits, _INN_W10)) % 11 % 10 != digits[9]:
            raise ValueError("inn: неверное контрольное число")
    else:
        if sum(d * w for d, w in zip(digits, _INN_W12_1)) % 11 % 10 != digits[10]:
            raise ValueError("inn: неверное контрольное число")
        if sum(d * w for d, w in zip(digits, _INN_W12_2)) % 11 % 10 != digits[11]:
            raise ValueError("inn: неверное контрольное число")
    return value


class BindRequest(BaseModel):
    full_name: str
    phone: str
    inn: Optional[str] = None          # заявленный ИНН; подтверждённый придёт из SOAP
    permissions: List[str]


class UserOut(BaseModel):
    id: int
    full_name: str
    phone: str
    declared_inn: Optional[str] = None
    inn: Optional[str] = None
    status: str
    requested_permissions: List[str]
    confirmed_permissions: Optional[List[str]] = None
    message_id: Optional[str] = None
    application_id: Optional[str] = None
    error_text: Optional[str] = None
    created_at: str
    updated_at: str
    deadline_at: str
    completed_at: Optional[str] = None
    considered_at: Optional[str] = None


class AuditOut(BaseModel):
    id: int
    created_at: str
    direction: str
    method_name: str
    business_method: Optional[str] = None
    payload: str
    related_user_id: Optional[int] = None
    related_message_id: Optional[str] = None
    http_status: Optional[int] = None
    soap_status: Optional[str] = None
    error_text: Optional[str] = None


def validate_bind(data: BindRequest) -> BindRequest:
    """Чистая валидация/нормализация (совместима с pydantic v1 и v2)."""
    name = data.full_name.strip()
    if not name:
        raise ValueError("full_name не может быть пустым")
    phone = re.sub(r"[\s\-()]", "", data.phone)
    if phone.startswith("8") and len(phone) == 11:
        phone = "+7" + phone[1:]
    elif phone.startswith("7") and len(phone) == 11:
        phone = "+" + phone
    if not re.fullmatch(r"\+7\d{10}", phone):
        raise ValueError("phone: ожидается формат +7XXXXXXXXXX")
    validate_inn(data.inn)
    if not data.permissions:
        raise ValueError("permissions: нужно минимум одно право")
    unknown = [p for p in data.permissions if p not in PERMISSIONS]
    if unknown:
        raise ValueError(f"permissions: неизвестные значения {unknown}")
    return BindRequest(full_name=name, phone=phone, inn=data.inn,
                       permissions=list(dict.fromkeys(data.permissions)))


_USER_FIELDS = tuple(getattr(UserOut, "model_fields", None) or UserOut.__fields__)
_AUDIT_FIELDS = tuple(getattr(AuditOut, "model_fields", None) or AuditOut.__fields__)


def user_out(row) -> dict:
    data = dict(row)
    data["requested_permissions"] = json.loads(data["requested_permissions"])
    confirmed = data.get("confirmed_permissions")
    data["confirmed_permissions"] = json.loads(confirmed) if confirmed else None
    return {key: data.get(key) for key in _USER_FIELDS}


def audit_out(row) -> dict:
    data = dict(row)
    return {key: data.get(key) for key in _AUDIT_FIELDS}
