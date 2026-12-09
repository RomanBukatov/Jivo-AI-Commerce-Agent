import asyncio
import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from .config import Config
from .database import Database
from .routers import admin_api, webhooks


class WebhookAccessFilter(logging.Filter):
    def filter(self, record):
        if any(path in record.getMessage() for path in ("/webhooks/jivo", "/jivo/webhook")):
            return False
        args = record.args
        return not (isinstance(args, tuple) and len(args) == 5 and args[1:3] == ("GET", "/health") and args[4] == 200)


async def retention(app):
    while True:
        await app.state.db.rotate(app.state.config.log_retention_days)
        await asyncio.sleep(3600)


def create_app(config=None, transport=None):
    config = config or Config()
    production = config.app_env.casefold() == "production"
    @asynccontextmanager
    async def lifespan(app):
        app.state.config = config
        app.state.db = Database(app.state.config.database_path)
        await app.state.db.initialize()
        app.state.wake = asyncio.Event()
        app.state.background_tasks = set()
        app.state.chat_locks = {}
        app.state.jivo_llm_slots = asyncio.Semaphore(8)
        app.state.playground_locks = [asyncio.Lock() for _ in range(64)]
        access = logging.getLogger("uvicorn.access")
        redaction = WebhookAccessFilter()
        access.addFilter(redaction)
        for name in ("httpx", "httpcore", "aiosqlite"):
            logging.getLogger(name).setLevel(logging.WARNING)
        async with httpx.AsyncClient(transport=transport, timeout=10) as http:
            app.state.http = http
            tasks = [asyncio.create_task(fn(app)) for fn in (webhooks.worker, retention)]
            try:
                yield
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                if app.state.background_tasks:
                    _, pending = await asyncio.wait(list(app.state.background_tasks), timeout=7)
                    for task in pending:
                        task.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)
                await app.state.db.engine.dispose()
                access.removeFilter(redaction)

    app = FastAPI(title="Jivo AI Commerce Agent", lifespan=lifespan,
                  docs_url=None if production else "/docs", redoc_url=None if production else "/redoc",
                  openapi_url=None if production else "/openapi.json")
    if not production:
        app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                           allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"], allow_headers=["Authorization", "Content-Type"])

    @app.get("/health")
    async def health(request: Request):
        async with request.app.state.db.session() as db:
            await db.execute(text("SELECT 1"))
        return {"ok": True}

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        return JSONResponse(status_code=422, content={"detail": [{"loc": e["loc"], "type": e["type"]} for e in exc.errors()]})

    app.include_router(admin_api.router)
    app.include_router(webhooks.router)
    return app


app = create_app()
