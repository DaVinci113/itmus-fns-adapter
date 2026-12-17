from __future__ import annotations

import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI

from .config import Settings
from .db import Database
from .routers.users import router as users_router
from .soap.client import SoapClient
from .worker import Worker


def create_app(settings: Settings | None = None,
               soap_transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    """Фабрика приложения. soap_transport — seam для тестов (httpx.MockTransport)."""
    settings = settings or Settings.from_env()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = Database(settings.db_path)
        await db.connect()
        http = httpx.AsyncClient(timeout=settings.soap_timeout, transport=soap_transport)
        worker = Worker(db, SoapClient(http, db, settings), settings)
        app.state.db = db
        app.state.settings = settings
        app.state.worker = worker
        await worker.start()
        try:
            yield
        finally:
            await worker.stop()
            await http.aclose()
            await db.close()

    app = FastAPI(title="FNS NPD Adapter", version="1.0.0", lifespan=lifespan)
    app.include_router(users_router)
    return app


app = create_app()
