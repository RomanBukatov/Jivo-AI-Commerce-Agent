from datetime import timedelta

from fastapi import Request
from sqlalchemy import URL, delete, event, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from .models import Base, Provider, Settings, SystemLog, now


DEFAULT_PROVIDERS = (
    ("openai", "OpenAI", "https://api.openai.com/v1", "gpt-6-luna"),
    ("anthropic", "Anthropic Claude", "https://api.anthropic.com/v1", "claude-haiku-5-5"),
    ("glm", "GLM", "https://open.bigmodel.cn/api/paas/v4", "glm-5.3-flash"),
    ("deepseek", "DeepSeek", "https://api.deepseek.com/v1", "deepseek-flash"),
    ("qwen", "Qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen3.7-flash"),
)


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
            columns = await conn.exec_driver_sql("PRAGMA table_info(settings)")
            names = {column[1] for column in columns}
            if "knowledge_base" not in names:
                await conn.exec_driver_sql("ALTER TABLE settings ADD COLUMN knowledge_base TEXT NOT NULL DEFAULT ''")
            if "ignored_message_patterns" not in names:
                await conn.exec_driver_sql("ALTER TABLE settings ADD COLUMN ignored_message_patterns JSON NOT NULL DEFAULT '[]'")
            if "max_bot_replies_per_session" not in names:
                await conn.exec_driver_sql("ALTER TABLE settings ADD COLUMN max_bot_replies_per_session INTEGER NOT NULL DEFAULT 5")
            columns = await conn.exec_driver_sql("PRAGMA table_info(messages)")
            if not any(column[1] == "delivery_status" for column in columns):
                await conn.exec_driver_sql("ALTER TABLE messages ADD COLUMN delivery_status TEXT NOT NULL DEFAULT 'delivered'")
                await conn.exec_driver_sql("UPDATE messages SET delivery_status = 'pending' WHERE pending AND role = 'assistant'")
            settings = await conn.execute(insert(Settings).values(id=1).on_conflict_do_nothing())
            if settings.rowcount:
                await conn.execute(insert(Provider).on_conflict_do_nothing(), [
                    dict(id=priority, provider_type=kind, name=name, base_url=url, model=model,
                         api_key="", enabled=False, priority=priority, timeout_seconds=30, max_tokens=2048)
                    for priority, (kind, name, url, model) in enumerate(DEFAULT_PROVIDERS, 1)
                ])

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
