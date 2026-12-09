from datetime import timedelta

from fastapi import Request
from sqlalchemy import URL, delete, event, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from .models import Base, Settings, SystemLog, now


class Database:
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_async_engine(URL.create("sqlite+aiosqlite", database=str(path)))
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)

        @event.listens_for(self.engine.sync_engine, "connect")
        def configure(conn, _):
            cursor = conn.cursor()
            for pragma in ("busy_timeout=30000", "journal_mode=WAL", "foreign_keys=ON"):
                cursor.execute("PRAGMA " + pragma)
            cursor.close()

    async def initialize(self):
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.execute(insert(Settings).values(id=1).on_conflict_do_nothing())

    async def rotate(self, days):
        cutoff = now() - timedelta(days=days)
        async with self.session() as db:
            while True:
                batch = select(SystemLog.id).where(SystemLog.created_at < cutoff).limit(500)
                result = await db.execute(delete(SystemLog).where(SystemLog.id.in_(batch)))
                await db.commit()
                if result.rowcount < 500:
                    return


async def session(request: Request):
    async with request.app.state.db.session() as db:
        yield db
