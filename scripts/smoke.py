"""Смоук-тест против запущенного API и реального эмулятора (адрес — в .env).

Запуск: python scripts/smoke.py [+79990000001] [770123456703]
"""
from __future__ import annotations

import os
import sys
import time

import httpx

BASE = os.environ.get("API_BASE", "http://127.0.0.1:8000")
phone = sys.argv[1] if len(sys.argv) > 1 else "+79990000001"
inn = sys.argv[2] if len(sys.argv) > 2 else "770123456703"

payload = {"full_name": "Тестовый Пользователь", "phone": phone,
           "inn": inn, "permissions": ["INCOME_LIST"]}

r = httpx.post(f"{BASE}/api/users/bind", json=payload, timeout=10)
print("POST /bind:", r.status_code, r.json())
if r.status_code not in (201, 409):
    sys.exit(1)

deadline = time.monotonic() + 120
last = None
while time.monotonic() < deadline:
    data = httpx.get(f"{BASE}/api/users/{inn}", timeout=10).json()
    if data != last:
        print("status:", data["status"], "| inn:", data["inn"],
              "| application_id:", data["application_id"])
        last = data
    if data["status"] in ("COMPLETED", "FAILED"):
        break
    time.sleep(2)

audit = httpx.get(f"{BASE}/api/users/{inn}/audit", timeout=10).json()
print(f"audit rows: {len(audit)}")
