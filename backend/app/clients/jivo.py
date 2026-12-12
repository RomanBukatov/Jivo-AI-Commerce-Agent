from time import time
from urllib.parse import quote
from uuid import uuid4

from .base import Client, UpstreamError


class JivoClient(Client):
    @staticmethod
    def parse(payload):
        message = payload.get("message") or {}
        sender = payload.get("sender") or {}
        for field in ("chat_id", "client_id"):
            if type(payload.get(field)) not in (int, str) or not str(payload[field]).strip():
                raise ValueError("Invalid identifier")
        text = message.get("text")
        if text is not None and not isinstance(text, str):
            raise ValueError("Invalid text")
        if not isinstance(payload.get("event"), str):
            raise ValueError("Invalid event")
        for field in ("name", "phone"):
            if sender.get(field) is not None and not isinstance(sender[field], str):
                raise ValueError("Invalid sender")
        message_id = message.get("id") or payload.get("id")
        if message_id is not None and type(message_id) not in (int, str):
            raise ValueError("Invalid message identifier")
        return {"event": payload["event"], "chat_id": str(payload["chat_id"]),
                "client_id": str(payload["client_id"]), "client_name": sender.get("name"),
                "client_phone": sender.get("phone"),
                "text": text if message.get("type", "TEXT") == "TEXT" else None,
                "message_id": message_id}

    def endpoint(self):
        url = self.s.jivo_endpoint_url.rstrip("/")
        if self.s.jivo_bot_token:
            return url + "/" + quote(self.s.jivo_bot_token, safe="")
        return url

    async def check_connection(self):
        if not self.s.jivo_endpoint_url:
            raise UpstreamError("JivoClient")
        try:
            await self.request("HEAD", self.endpoint())
        except UpstreamError as exc:
            if exc.status != 405:
                raise
        return True

    async def send(self, chat_id, client_id, text=None, event_id=None):
        payload = {"id": event_id or str(uuid4()), "chat_id": chat_id, "client_id": client_id,
                   "event": "BOT_MESSAGE" if text is not None else "INVITE_AGENT"}
        if text is not None:
            payload["message"] = {"type": "TEXT", "text": text, "timestamp": int(time())}
        response = await self.request("POST", self.endpoint(), json=payload, attempts=1 if text is not None else 3)
        return response.status_code

    async def send_bot_message(self, chat_id, client_id, text, event_id):
        return await self.send(chat_id, client_id, text, event_id)

    async def invite_agent(self, chat_id, client_id, event_id):
        return await self.send(chat_id, client_id, event_id=event_id)
