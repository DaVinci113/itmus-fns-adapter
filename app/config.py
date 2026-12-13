from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()  # .env рядом с местом запуска; переменные окружения имеют приоритет


@dataclass(frozen=True)
class Settings:
    """Все настройки читаются из переменных окружения (см. .env.example)."""

    soap_endpoint: str = "http://localhost:19191/soap"  # реальный адрес — только в .env
    db_path: str = "data/app.db"
    soap_timeout: float = 30.0
    soap_max_retries: int = 3            # ретраев ПОСЛЕ первой попытки
    retry_backoff_base: float = 1.0      # 1с, 2с, 4с ...
    poll_gate_seconds: float = 5.0       # общий шлюз на ВСЕ исходящие запросы: 1 / 5 с
    status_min_interval: float = 720.0   # >= 3600/5 между статус-циклами одной заявки
    status_window_seconds: float = 3600.0
    status_max_per_window: int = 5       # не более 5 GetBindPartnerStatusRequest в час на заявку
    application_ttl_seconds: float = 86400.0  # дедлайн жизни заявки: 24 ч -> FAILED
    worker_tick: float = 0.25

    @classmethod
    def from_env(cls) -> "Settings":
        def s(name: str, default: str) -> str:
            return os.environ.get(name, default)

        def f(name: str, default: float) -> float:
            return float(os.environ[name]) if name in os.environ else default

        def i(name: str, default: int) -> int:
            return int(os.environ[name]) if name in os.environ else default

        return cls(
            soap_endpoint=s("SOAP_ENDPOINT", cls.soap_endpoint),
            db_path=s("DB_PATH", cls.db_path),
            soap_timeout=f("SOAP_TIMEOUT", cls.soap_timeout),
            soap_max_retries=i("SOAP_MAX_RETRIES", cls.soap_max_retries),
            retry_backoff_base=f("RETRY_BACKOFF_BASE", cls.retry_backoff_base),
            poll_gate_seconds=f("POLL_GATE_SECONDS", cls.poll_gate_seconds),
            status_min_interval=f("STATUS_MIN_INTERVAL", cls.status_min_interval),
            status_window_seconds=f("STATUS_WINDOW_SECONDS", cls.status_window_seconds),
            status_max_per_window=i("STATUS_MAX_PER_WINDOW", cls.status_max_per_window),
            application_ttl_seconds=f("APPLICATION_TTL_SECONDS", cls.application_ttl_seconds),
            worker_tick=f("WORKER_TICK", cls.worker_tick),
        )
