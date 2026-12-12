import asyncio
import re
from uuid import NAMESPACE_URL, uuid5

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import case, select, update
from sqlalchemy.dialects.sqlite import insert

from ..clients.base import UpstreamError
from ..clients.jivo import JivoClient
from ..database import session
from ..models import Conversation, Message, Settings, SystemLog, now
from ..schemas import MAX_IGNORED_PATTERNS, MAX_IGNORED_PATTERN_LENGTH, NESTED_QUANTIFIERS
from ..security import verify
from ..services.agent_service import handle_user_message, integrations
from ..services.chat_text import ATTACHMENT_MESSAGE, HANDOFF_MESSAGE, OPERATOR_UNAVAILABLE_MESSAGE, sanitize_chat_text

router = APIRouter()


def ignores_message(patterns, text):
    if text is None or len(text) > 1000:
        return False
    for pattern in patterns[:MAX_IGNORED_PATTERNS]:
        if not isinstance(pattern, str) or not 1 <= len(pattern) <= MAX_IGNORED_PATTERN_LENGTH:
            continue
        if NESTED_QUANTIFIERS.search(pattern):
            continue
        try:
            if re.fullmatch(pattern, text):
                return True
        except (re.error, OverflowError, RecursionError, TypeError):
            continue
    return False


def unavailable_notice(conversation_id):
    return select(Message.id).where(
        Message.conversation_id == conversation_id, Message.role == "assistant",
        Message.reply_to.is_(None), Message.content == OPERATOR_UNAVAILABLE_MESSAGE,
    ).limit(1)


def cancel_pending(query):
    return query.values(pending=False, delivery_status=case(
        (Message.delivery_status == "pending", "failed"), else_=Message.delivery_status,
    ))


@router.post("/webhooks/jivo")
@router.post("/webhooks/jivo/{token:path}")
@router.post("/jivo/webhook")
async def webhook(request: Request, token: str = "", db=Depends(session)):
    settings = await db.get(Settings, 1)
    secret = request.app.state.config.jivo_webhook_token.get_secret_value() or settings.jivo_bot_token
    if request.scope["route"].path == "/jivo/webhook":
        supplied = request.query_params.getlist("secret")
        if len(supplied) != 1:
            raise HTTPException(401)
        verify(supplied[0].partition("/")[0], secret.partition("/")[0])
    else:
        supplied = request.query_params.getlist("token")
        if len(supplied) > 1 or (token and supplied and token != supplied[0]):
            raise HTTPException(401)
        verify(token or (supplied[0] if supplied else ""), secret)
    try:
        e = JivoClient.parse(await request.json())
    except (KeyError, TypeError, AttributeError, ValueError):
        raise HTTPException(422, "Invalid event") from None
    event = e["event"]
    if event not in {"CLIENT_MESSAGE", "AGENT_JOINED", "CHAT_CLOSED", "AGENT_UNAVAILABLE"}:
        return {"ok": True}
    if event == "CLIENT_MESSAGE" and not e["message_id"]:
        raise HTTPException(422, "Missing event identifier")
    if event == "CLIENT_MESSAGE" and ignores_message(settings.ignored_message_patterns, e["text"]):
        db.add(SystemLog(level="info", event="jivo.ignored_auto_message", details={}))
        await db.commit()
        return {"ok": True}
    await db.execute(insert(Conversation).values(jivo_chat_id=e["chat_id"], source="jivo",
                     client_id=e["client_id"], client_name=e["client_name"], client_phone=e["client_phone"])
                     .on_conflict_do_nothing(index_elements=["jivo_chat_id"]))
    conv = await db.scalar(select(Conversation).where(Conversation.jivo_chat_id == e["chat_id"]))
    pending = Message.conversation_id == conv.id, Message.pending
    if event == "CLIENT_MESSAGE":
        external_id = f'{len(e["chat_id"])}:{e["chat_id"]}:{e["message_id"]}'
        can_handoff = settings.escalation_enabled and bool(settings.jivo_endpoint_url)
        await db.execute(insert(Message).values(conversation_id=conv.id, role="user", content=(e["text"] or "").strip(),
                         pending=(conv.status == "active" and (settings.bot_enabled or can_handoff)) or
                         (conv.status == "waiting_operator" and can_handoff), external_message_id=external_id)
                         .on_conflict_do_nothing(index_elements=["external_message_id"]))
    elif event == "AGENT_UNAVAILABLE":
        if conv.status in {"closed", "operator_joined"}:
            await db.rollback()
            return {"ok": True}
        db.add(SystemLog(level="warning", event="jivo.agent_unavailable", details={"conversation_id": conv.id}))
        notice_id = await db.scalar(unavailable_notice(conv.id))
        conv.status = "waiting_operator"
        conv.handed_off = False
        cancel = update(Message).where(*pending)
        if settings.bot_enabled and notice_id is not None:
            cancel = cancel.where(Message.id != notice_id)
        await db.execute(cancel_pending(cancel))
        if settings.bot_enabled and notice_id is None:
            db.add(Message(conversation_id=conv.id, role="assistant", content=OPERATOR_UNAVAILABLE_MESSAGE,
                           pending=True, delivery_status="pending"))
    else:
        if conv.status != "closed":
            if event == "AGENT_JOINED":
                conv.status = "operator_joined"
                conv.handed_off = True
            else:
                conv.status = "closed"
        await db.execute(cancel_pending(update(Message).where(*pending)))
    conv.updated_at = now()
    await db.commit()
    request.app.state.wake.set()
    return {"ok": True}


async def process_one(app, conversation_id):
    async with app.state.db.session() as db:
        # Send an already prepared response before generating another.
        query = select(Message).where(Message.pending, Message.conversation_id == conversation_id).order_by(Message.role, Message.id).limit(1)
        msg = await db.scalar(query)
        if not msg:
            return False
        settings = await db.get(Settings, 1)
        conv = await db.get(Conversation, msg.conversation_id)
        can_handoff = settings.escalation_enabled and bool(settings.jivo_endpoint_url)
        event_id = str(uuid5(NAMESPACE_URL, f"{conv.jivo_chat_id}/{msg.created_at}/{msg.id}"))
        if msg.role == "user":
            if can_handoff and (not settings.bot_enabled or (
                conv.status == "waiting_operator" and await db.scalar(unavailable_notice(conv.id))
            )) and conv.status in {"active", "waiting_operator"}:
                await deliver(db, conv, msg, (conv.status,), "INVITE_AGENT", event_id,
                              integrations(app, settings).jivo.invite_agent)
                return True
            if settings.bot_enabled and conv.status == "active" and msg.content:
                pending_users = (await db.scalars(select(Message).where(
                    Message.conversation_id == conv.id, Message.role == "user", Message.pending,
                ).order_by(Message.id))).all()
                if not pending_users:
                    return True
                attachment = next((user for user in pending_users if not user.content), None)
                if attachment is None:
                    latest = pending_users[-1]
                    delay = app.state.config.jivo_debounce_seconds - (now() - latest.created_at).total_seconds()
                    if delay > 0:
                        await db.commit()
                        await asyncio.sleep(delay)
                        return True
                    await db.commit()
                    async with app.state.jivo_llm_slots:
                        await db.refresh(settings)
                        await db.refresh(conv)
                        await db.refresh(latest, ["pending"])
                        if latest.pending and settings.bot_enabled and conv.status == "active":
                            await handle_user_message(app, db, latest, batch=pending_users)
                    return True
                msg = attachment
            if can_handoff and conv.status in {"active", "waiting_operator"}:
                claim = await db.execute(update(Message).where(Message.id == msg.id, Message.pending,
                    select(Conversation.status).where(Conversation.id == conv.id).scalar_subquery() == conv.status,
                ).values(pending=False))
                if claim.rowcount:
                    note = HANDOFF_MESSAGE if msg.content else ATTACHMENT_MESSAGE
                    db.add(Message(conversation_id=conv.id, reply_to=msg.id, role="assistant", escalated=True,
                                   content=note, pending=True, delivery_status="pending"))
            else:
                msg.pending = False
            await db.commit()
            return True
        unavailable = msg.reply_to is None and msg.content == OPERATOR_UNAVAILABLE_MESSAGE
        delivery_enabled = bool(settings.jivo_endpoint_url) if unavailable else (
            can_handoff if msg.escalated else settings.bot_enabled)
        if delivery_enabled:
            client = integrations(app, settings).jivo
            note_id = str(uuid5(NAMESPACE_URL, event_id + "/BOT_MESSAGE")) if msg.escalated else event_id
            statuses = ("active", "waiting_operator") if msg.escalated else (
                ("waiting_operator",) if unavailable else ("active",))
            if settings.bot_enabled and msg.delivery_status == "pending":
                await deliver(db, conv, msg, statuses, "BOT_MESSAGE", note_id,
                              client.send_bot_message, sanitize_chat_text(msg.content))
            if msg.escalated:
                await deliver(db, conv, msg, statuses, "INVITE_AGENT", event_id, client.invite_agent)
        await db.execute(cancel_pending(update(Message).where(Message.id == msg.id, Message.pending)))
        await db.commit()
        return True


async def deliver(db, conv, msg, statuses, event, event_id, send, *args):
    eligible = select(Message.id).join(Conversation).where(
        Message.id == msg.id, Message.pending, Conversation.status.in_(statuses))
    is_bot_message = event == "BOT_MESSAGE"
    if is_bot_message:
        eligible = eligible.where(select(Settings.bot_enabled).where(Settings.id == 1).scalar_subquery())
    attempts = 3 if is_bot_message else 1
    for attempt in range(attempts):
        await db.commit()
        if not await db.scalar(eligible):
            return
        try:
            status = await send(conv.jivo_chat_id, conv.client_id, *args, event_id)
            outcome, level = "jivo.delivery_ok", "info"
            break
        except UpstreamError as exc:
            status = exc.status
            outcome, level = "jivo.delivery_failed", "error"
            retryable = not status or status == 429 or status >= 500
            if not retryable or attempt == attempts - 1:
                break
            await db.commit()
            await asyncio.sleep(0.15 * 2 ** attempt)
    if event == "INVITE_AGENT":
        invited = level == "info"
        await db.execute(update(Conversation).where(Conversation.id == conv.id, eligible.exists())
                         .values(status="escalated" if invited else "waiting_operator", handed_off=invited,
                                 updated_at=now()))
        msg.pending = False
    else:
        msg.delivery_status = "delivered" if level == "info" else "failed"
        if not msg.escalated:
            msg.pending = False
    db.add(SystemLog(level=level, event=outcome, details={
        "conversation_id": conv.id, "jivo_chat_id": conv.jivo_chat_id, "message_id": msg.id,
        "jivo_event": event, "event_id": event_id, "status": status,
    }))
    await db.commit()


async def drain_chat(app, conversation_id, lock):
    try:
        async with lock:
            while await process_one(app, conversation_id):
                pass
    except Exception as exc:
        async with app.state.db.session() as db:
            db.add(SystemLog(level="error", event="worker.failure", details={"type": type(exc).__name__, "conversation_id": conversation_id}))
            await db.commit()
    finally:
        app.state.chat_locks.pop(conversation_id, None)


async def worker(app):
    while True:
        app.state.wake.clear()
        try:
            async with app.state.db.session() as db:
                ids = (await db.scalars(select(Message.conversation_id).where(Message.pending).distinct())).all()
            for cid in ids:
                if cid in app.state.chat_locks:
                    continue
                lock = app.state.chat_locks[cid] = asyncio.Lock()
                task = asyncio.create_task(drain_chat(app, cid, lock))
                app.state.background_tasks.add(task)
                task.add_done_callback(app.state.background_tasks.discard)
        except Exception as exc:
            async with app.state.db.session() as db:
                db.add(SystemLog(level="error", event="worker.failure", details={"type": type(exc).__name__}))
                await db.commit()
        try:
            await asyncio.wait_for(app.state.wake.wait(), timeout=2)
        except TimeoutError:
            pass
