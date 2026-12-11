import re
from datetime import UTC, datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, field_validator


def utc_timestamp(value: datetime):
    return (value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)).isoformat()


def https_url(value):
    if value:
        url = urlsplit(value)
        if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment or url.port == 0:
            raise ValueError("Expected an HTTPS API base URL")
    return value.rstrip("/")


URL = Annotated[str, AfterValidator(https_url)]
Text = Annotated[str, Field(min_length=1, max_length=1000)]
ProductId = Annotated[int, Field(gt=0, description="Числовой id товара из уже полученного результата search_catalog.")]
MAX_IGNORED_PATTERNS = 50
MAX_IGNORED_PATTERN_LENGTH = 500
NESTED_QUANTIFIERS = re.compile(r"\([^)]*(?:[+*]|\{\d+,\d*\})[^)]*\)[+*?{]")


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SettingsInput(Schema):
    id: Literal[1] = Field(1, exclude=True)
    jivo_endpoint_url: URL = ""
    jivo_bot_token: str = ""
    cscart_url: URL = ""
    cscart_email: str = ""
    cscart_api_key: str = ""
    retailcrm_url: URL = ""
    retailcrm_api_key: str = ""
    retailcrm_site: str = ""
    cdek_url: URL = ""
    cdek_client_id: str = ""
    cdek_client_secret: str = ""
    system_prompt: str = Field("", min_length=1, max_length=32000)
    knowledge_base: str = Field("", max_length=32000)
    ignored_message_patterns: list[Annotated[str, StringConstraints(
        strip_whitespace=False, min_length=1, max_length=MAX_IGNORED_PATTERN_LENGTH,
    )]] = Field(default_factory=list, max_length=MAX_IGNORED_PATTERNS)
    max_bot_replies_per_session: int = Field(5, ge=0, le=50)
    temperature: float = Field(0.2, ge=0, le=1)
    history_limit: int = Field(20, ge=1, le=200)
    bot_enabled: bool = True
    escalation_enabled: bool = True

    @field_validator("ignored_message_patterns")
    @classmethod
    def valid_ignored_patterns(cls, patterns):
        for index, pattern in enumerate(patterns, 1):
            try:
                re.compile(pattern)
            except (re.error, OverflowError, RecursionError):
                raise ValueError(f"Некорректный шаблон автоматического сообщения в строке {index}.") from None
            if NESTED_QUANTIFIERS.search(pattern):
                raise ValueError(f"Вложенные квантификаторы в шаблоне автоматического сообщения в строке {index}.")
        return patterns


class ProviderInput(Schema):
    last_health: Literal["unknown", "ok", "error"] = Field("unknown", exclude=True)
    id: int | None = None
    provider_type: Literal["openai", "anthropic", "deepseek", "qwen", "glm", "openai_compatible"]
    name: Text
    base_url: Annotated[URL, Field(min_length=1)]
    api_key: str = ""
    model: Text
    priority: int = Field(0, ge=0)
    enabled: bool = True
    timeout_seconds: float = Field(30, gt=0, le=180)
    max_tokens: int = Field(2048, ge=1, le=131072)


class Playground(Schema):
    session_id: Text = Field(default_factory=lambda: str(uuid4()))
    message: str = Field(min_length=1, max_length=16000)


class Catalog(Schema):
    query: Text


class Product(Schema):
    product_id: ProductId


class Order(Schema):
    order_number: Text | None = None
    phone: Text | None = None


class Track(Schema):
    track_number: Text


class Transfer(Schema):
    reason: Text
