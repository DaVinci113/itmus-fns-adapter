from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from app.config import Settings


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.fixture
def settings(tmp_path):
    """Ускоренные тайминги для тестов (в проде — значения из .env)."""
    return Settings(
        soap_endpoint="http://emulator.test/soap",
        db_path=str(tmp_path / "app.db"),
        soap_timeout=2.0,
        soap_max_retries=3,
        retry_backoff_base=0.01,
        poll_gate_seconds=0.05,
        status_min_interval=0.05,
        status_window_seconds=0.5,
        status_max_per_window=2,
        application_ttl_seconds=3.0,
        worker_tick=0.01,
    )
