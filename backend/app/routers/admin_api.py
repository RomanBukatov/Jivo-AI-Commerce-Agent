import asyncio
from collections import Counter
from contextlib import AsyncExitStack
from time import monotonic

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import String, cast, delete, func, or_, select
from sqlalchemy.dialects.sqlite import insert

from ..clients.base import UpstreamError
from ..config import DEFAULT_PROMPT
from ..database import session
from ..models import Conversation, Message, Provider, Settings, SystemLog, now
from ..schemas import Playground, ProviderInput, SettingsInput
from ..security import SECRETS, admin, outbound_origin, record, validate_outbound_url
from ..services.agent_service import handle_user_message, integrations
from ..services.llm_router import LLMRouter, ProvidersUnavailable

router = APIRouter(prefix="/api/v1", dependencies=[Depends(admin)])
PageSize = Query(default=50, ge=1, le=200)
Offset = Query(default=0, ge=0)
INTEGRATION_SECRETS = {
    "cscart_url": "cscart_api_key",
    "retailcrm_url": "retailcrm_api_key",
    "jivo_endpoint_url": "jivo_bot_token",
    "cdek_url": "cdek_client_secret",
}


def outbound_url(request, value, field, *location):
    try:
        return validate_outbound_url(value, app_env=request.app.state.config.app_env)
    except ValueError:
        raise HTTPException(422, detail=[{"loc": ["body", *location, field], "type": "value_error"}]) from None


def audit(db, event, **details):
    db.add(SystemLog(level="info", event=event, details=details))


@router.get("/settings")
async def settings(db=Depends(session)):
    return record(await db.get(Settings, 1))


@router.get("/settings/default-prompt")
async def default_prompt():
    return {"text": DEFAULT_PROMPT}


@router.put("/settings")
@router.patch("/settings")
async def save_settings(body: SettingsInput, request: Request, db=Depends(session)):
    row = await db.get(Settings, 1)
    changes = body.model_dump(exclude_unset=True)
    # Older integration forms submit their entire snapshot even when checking connections.
    legacy_fields = {"jivo_endpoint_url", "cscart_url", "retailcrm_url", "cdek_url", "escalation_enabled"}
    if request.method == "PUT" and legacy_fields <= changes.keys():
        if changes.get("bot_enabled", row.bot_enabled) != row.bot_enabled:
            raise HTTPException(409, "Обновите страницу перед изменением статуса бота.")
        changes.pop("bot_enabled", None)
    changes = {key: value for key, value in changes.items() if key not in SECRETS or not value.startswith("****")}
    for url_field, key_field in INTEGRATION_SECRETS.items():
        if url_field in changes:
            changes[url_field] = outbound_url(request, changes[url_field], url_field)
            if key_field not in changes and outbound_origin(getattr(row, url_field)) != outbound_origin(changes[url_field]):
                changes[key_field] = ""
    for key, value in changes.items():
        setattr(row, key, value)
    audit(db, "settings.updated", fields=list(changes))
    await db.commit()
    return record(row)


@router.post("/settings/test-connections")
async def test_connections(request: Request, db=Depends(session)):
    clients = integrations(request.app, await db.get(Settings, 1))

    async def check(client):
        try:
            return {"ok": await client.check_connection()}
        except (UpstreamError, KeyError, ValueError):
            return {"ok": False}

    names = ["jivo", "cscart", "retailcrm", "cdek"]
    checks = await asyncio.gather(*(check(getattr(clients, n)) for n in names))
    result = dict(zip(names, checks))
    audit(db, "integrations.checked", **result)
    await db.commit()
    return result


@router.get("/providers")
async def providers(db=Depends(session)):
    rows = await db.scalars(select(Provider).order_by(Provider.priority, Provider.id))
    return [record(p) for p in rows]


@router.put("/providers")
async def save_providers(body: list[ProviderInput], request: Request, db=Depends(session)):
    # PUT replaces the ordered collection atomically. Omit an ID to create a provider.
    existing = {p.id: p for p in await db.scalars(select(Provider))}
    seen = set()
    for index, item in enumerate(body):
        changes = item.model_dump(exclude={"id"})
        changes["base_url"] = outbound_url(request, item.base_url, "base_url", index)
        keep_key = "api_key" not in item.model_fields_set or item.api_key.startswith("****")
        if item.id is None:
            row = Provider()
            db.add(row)
        elif item.id in existing and item.id not in seen:
            row = existing[item.id]
            seen.add(item.id)
        else:
            raise HTTPException(422, "Unknown or repeated provider ID")
        if keep_key and item.id is not None:
            if (row.provider_type != item.provider_type
                    or outbound_origin(row.base_url) != outbound_origin(changes["base_url"])):
                changes["api_key"] = ""
            else:
                changes.pop("api_key")
        elif item.api_key.startswith("****"):
            raise HTTPException(422, "Missing provider key")
        for key, value in changes.items():
            setattr(row, key, value)
    for pid in existing.keys() - seen:
        await db.delete(existing[pid])
    audit(db, "providers.updated", count=len(body))
    await db.commit()
    return await providers(db)


@router.get("/providers/{provider_id}/models")
async def provider_models(provider_id: int, request: Request, db=Depends(session)):
    row = await db.get(Provider, provider_id)
    if not row:
        raise HTTPException(404)
    try:
        return await LLMRouter(request.app.state.http, db).list_models(row)
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(424, "Provider model catalog unavailable") from None


@router.post("/providers/{provider_id}/test")
async def test_provider(provider_id: int, request: Request, tool_calling: bool = False, db=Depends(session)):
    row = await db.get(Provider, provider_id)
    if not row:
        raise HTTPException(404)
    router = LLMRouter(request.app.state.http, db)
    if tool_calling:
        started = monotonic()
        tools = [{"name": "read_test_value", "description": "Read a synthetic test value",
                  "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}]
        messages = [{"role": "user", "content":
                     "Call read_test_value with no arguments, then reply with exactly its result."}]
        try:
            turn = await router.complete([row], "Follow the test instruction.", messages, tools, 0, probe=True)
            if len(turn.calls) != 1 or turn.calls[0]["function"]["name"] != "read_test_value":
                return {"ok": False}
            messages.extend([
                {"role": "assistant", "content": turn.text or None, "tool_calls": turn.calls,
                 "_responses": turn.response_items},
                {"role": "tool", "tool_call_id": turn.calls[0]["id"], "content": "CHECK_OK"},
            ])
            answer = await router.complete([row], "Follow the test instruction.", messages, tools, 0, probe=True)
            return {"ok": not answer.calls and answer.text.strip() == "CHECK_OK",
                    "model_used": answer.model, "latency_ms": round((monotonic() - started) * 1000)}
        except ProvidersUnavailable:
            return {"ok": False}
    try:
        await router.complete([row], "Reply OK.", [{"role": "user", "content": "ping"}], [], 0, probe=True)
        return {"ok": True}
    except ProvidersUnavailable:
        return {"ok": False}


@router.post("/playground/chat")
async def playground(body: Playground, request: Request, db=Depends(session)):
    locks = request.app.state.playground_locks
    async with locks[hash(body.session_id) % len(locks)]:
        await db.execute(insert(Conversation).values(source="playground", playground_session_id=body.session_id)
                         .on_conflict_do_nothing(index_elements=["playground_session_id"]))
        conv = await db.scalar(select(Conversation).where(Conversation.playground_session_id == body.session_id))
        user = Message(conversation_id=conv.id, role="user", content=body.message)
        conv.updated_at = now()
        db.add(user)
        await db.commit()
        answer = await handle_user_message(request.app, db, user)
        return {"session_id": body.session_id, "conversation_id": conv.id, "reply": answer.content if answer else None,
                "provider_used": answer.provider_used if answer else None, "model_used": answer.model_used if answer else None,
                "latency_ms": answer.latency_ms if answer else None, "tool_calls": answer.tool_calls_json if answer else [],
                "status": conv.status}


@router.delete("/playground/conversations")
async def clear_playground(request: Request, db=Depends(session)):
    async with AsyncExitStack() as locks:
        for lock in request.app.state.playground_locks:
            await locks.enter_async_context(lock)
        playground_chats = Conversation.source == "playground"
        await db.execute(delete(Message).where(Message.conversation_id.in_(
            select(Conversation.id).where(playground_chats))))
        removed = await db.execute(delete(Conversation).where(playground_chats))
        await db.commit()
    return {"deleted": removed.rowcount}


@router.get("/conversations")
async def conversations(limit: int = PageSize, offset: int = Offset, source: str = "", handed_off: bool = False,
                        q: str = "", db=Depends(session)):
    query = select(Conversation)
    if source:
        query = query.where(Conversation.source == source)
    if handed_off:
        query = query.where(Conversation.handed_off)
    if q:
        query = query.where(or_(*(field.contains(q, autoescape=True) for field in
            (Conversation.client_name, Conversation.jivo_chat_id, Conversation.playground_session_id, cast(Conversation.id, String)))))
    rows = await db.scalars(query.order_by(Conversation.updated_at.desc(), Conversation.id.desc()).offset(offset).limit(limit))
    return [record(c) for c in rows]


@router.get("/conversations/{conversation_id}")
async def conversation(conversation_id: int, db=Depends(session)):
    row = await db.get(Conversation, conversation_id)
    if not row:
        raise HTTPException(404)
    messages = await db.scalars(select(Message).where(Message.conversation_id == row.id).order_by(Message.id))
    return {**record(row), "messages": [record(m) for m in messages]}


@router.get("/logs")
async def logs(level: str | None = None, event: str | None = None, source: str = "", q: str = "",
               limit: int = PageSize, offset: int = Offset, db=Depends(session)):
    query = select(SystemLog)
    if level:
        query = query.where(SystemLog.level == level)
    if event:
        query = query.where(SystemLog.event == event)
    if source:
        query = query.where(SystemLog.event.startswith(source + ".", autoescape=True))
    if q:
        query = query.where(or_(SystemLog.event.contains(q, autoescape=True), cast(SystemLog.details, String).contains(q, autoescape=True)))
    return [record(row) for row in await db.scalars(query.order_by(SystemLog.id.desc()).offset(offset).limit(limit))]


@router.get("/dashboard")
async def dashboard(db=Depends(session)):
    total = await db.scalar(select(func.count()).select_from(Conversation))
    autonomous = await db.scalar(select(func.count()).select_from(Conversation).where(~Conversation.handed_off))
    latency = await db.scalar(select(func.avg(Message.latency_ms)).where(Message.role == "assistant"))
    counts = Counter()
    traces = await db.stream_scalars(select(Message.tool_calls_json).where(Message.role == "assistant"))
    async for trace in traces:
        counts.update(call["name"] for call in trace)
    check = await db.scalar(select(SystemLog).where(SystemLog.event == "integrations.checked").order_by(SystemLog.id.desc()).limit(1))
    return {"integration_health": check.details if check else {}, "checked_at": record(check)["created_at"] if check else None,
            "total_conversations": total, "autonomy_percent": round(100 * autonomous / total, 1) if total else 0,
            "average_latency_ms": round(latency or 0), "top_tools": dict(counts.most_common()),
            "provider_health": [{"id": p.id, "name": p.name, "health": p.last_health} for p in await db.scalars(select(Provider).where(Provider.enabled))]}
