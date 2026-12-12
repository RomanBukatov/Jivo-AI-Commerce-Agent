from datetime import UTC, datetime

from sqlalchemy import JSON, ForeignKey
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .config import DEFAULT_PROMPT


def now():
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Settings(Base):
    __tablename__ = "settings"
    id: Mapped[int] = mapped_column(primary_key=True)
    jivo_endpoint_url: Mapped[str] = mapped_column(default="")
    jivo_bot_token: Mapped[str] = mapped_column(default="")
    cscart_url: Mapped[str] = mapped_column(default="")
    cscart_email: Mapped[str] = mapped_column(default="")
    cscart_api_key: Mapped[str] = mapped_column(default="")
    retailcrm_url: Mapped[str] = mapped_column(default="")
    retailcrm_api_key: Mapped[str] = mapped_column(default="")
    retailcrm_site: Mapped[str] = mapped_column(default="")
    cdek_url: Mapped[str] = mapped_column(default="https://api.cdek.ru/v2")
    cdek_client_id: Mapped[str] = mapped_column(default="")
    cdek_client_secret: Mapped[str] = mapped_column(default="")
    system_prompt: Mapped[str] = mapped_column(default=DEFAULT_PROMPT)
    knowledge_base: Mapped[str] = mapped_column(default="", server_default="")
    ignored_message_patterns: Mapped[list[str]] = mapped_column(JSON, default=list, server_default="[]")
    max_bot_replies_per_session: Mapped[int] = mapped_column(default=5, server_default="5")
    temperature: Mapped[float] = mapped_column(default=0.2)
    history_limit: Mapped[int] = mapped_column(default=20)
    bot_enabled: Mapped[bool] = mapped_column(default=True)
    escalation_enabled: Mapped[bool] = mapped_column(default=True)


class Provider(Base):
    __tablename__ = "llm_providers"
    id: Mapped[int] = mapped_column(primary_key=True)
    provider_type: Mapped[str]
    name: Mapped[str]
    base_url: Mapped[str]
    api_key: Mapped[str]
    model: Mapped[str]
    priority: Mapped[int]
    enabled: Mapped[bool]
    timeout_seconds: Mapped[float]
    max_tokens: Mapped[int]
    last_health: Mapped[str] = mapped_column(default="unknown")


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[int] = mapped_column(primary_key=True)
    jivo_chat_id: Mapped[str | None] = mapped_column(unique=True)
    playground_session_id: Mapped[str | None] = mapped_column(unique=True)
    client_id: Mapped[str | None]
    client_name: Mapped[str | None]
    client_phone: Mapped[str | None]
    source: Mapped[str]
    status: Mapped[str] = mapped_column(default="active")
    handed_off: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=now)
    updated_at: Mapped[datetime] = mapped_column(default=now, onupdate=now)


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"), index=True)
    role: Mapped[str]
    reply_to: Mapped[int | None] = mapped_column(ForeignKey("messages.id"))
    content: Mapped[str]
    provider_used: Mapped[str | None]
    model_used: Mapped[str | None]
    latency_ms: Mapped[int | None]
    tool_calls_json: Mapped[list] = mapped_column(JSON, default=list)
    escalated: Mapped[bool] = mapped_column(default=False)
    external_message_id: Mapped[str | None] = mapped_column(unique=True)
    pending: Mapped[bool] = mapped_column(default=False, index=True)
    delivery_status: Mapped[str] = mapped_column(default="delivered", server_default="delivered")
    created_at: Mapped[datetime] = mapped_column(default=now)


class SystemLog(Base):
    __tablename__ = "system_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    level: Mapped[str]
    event: Mapped[str]
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(default=now, index=True)
