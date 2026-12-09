import json
from dataclasses import dataclass

import httpx

from ..models import SystemLog


class ProvidersUnavailable(Exception):
    pass


@dataclass
class Turn:
    text: str
    calls: list
    provider: str
    model: str


def anthropic_messages(messages):
    result = []
    for msg in messages:
        role = msg["role"]
        if role == "tool":
            block = {"type": "tool_result", "tool_use_id": msg["tool_call_id"], "content": msg["content"]}
            if result and result[-1]["role"] == "user" and isinstance(result[-1]["content"], list):
                result[-1]["content"].append(block)
            else:
                result.append({"role": "user", "content": [block]})
        elif msg.get("tool_calls"):
            blocks = [{"type": "text", "text": msg["content"]}] if msg.get("content") else []
            for call in msg["tool_calls"]:
                fn = call["function"]
                blocks.append({"type": "tool_use", "id": call["id"], "name": fn["name"], "input": json.loads(fn["arguments"])})
            result.append({"role": role, "content": blocks})
        else:
            result.append(msg)
    return result


class LLMRouter:
    def __init__(self, http, db):
        self.http = http
        self.db = db

    async def complete(self, providers, system, messages, tools, temperature, *, probe=False):
        for p in sorted(providers, key=lambda p: (p.priority, p.id)):
            if not p.enabled and not probe:
                continue
            native = p.provider_type == "anthropic"
            body = {"model": p.model, "temperature": temperature, "max_tokens": p.max_tokens}
            if native:
                path = "/messages"
                headers = {"x-api-key": p.api_key, "anthropic-version": "2023-06-01"}
                body.update(system=system, messages=anthropic_messages(messages))
                if tools:
                    body["tools"] = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]} for t in tools]
            else:
                path = "/chat/completions"
                headers = {"Authorization": "Bearer " + p.api_key}
                body["messages"] = [{"role": "system", "content": system}, *messages]
                if tools:
                    body["tools"] = [{"type": "function", "function": t} for t in tools]
            status = 0
            try:
                url = p.base_url.rstrip("/") + path
                response = await self.http.post(url, headers=headers, json=body, timeout=p.timeout_seconds)
                if response.status_code == 400 and p.provider_type in {"anthropic", "openai"} and "temperature" in response.text.casefold():
                    body.pop("temperature")
                    response = await self.http.post(url, headers=headers, json=body, timeout=p.timeout_seconds)
                status = response.status_code
                response.raise_for_status()
                data = response.json()
                if native:
                    blocks = data["content"]
                    text = " ".join(b["text"] for b in blocks if b["type"] == "text")
                    calls = [{"id": b["id"], "type": "function", "function": {"name": b["name"], "arguments": json.dumps(b["input"])}}
                             for b in blocks if b["type"] == "tool_use"]
                else:
                    msg = data["choices"][0]["message"]
                    text, calls = msg.get("content") or "", msg.get("tool_calls") or []
                if not isinstance(text, str) or not isinstance(calls, list) or len(calls) > 12:
                    raise ValueError("invalid completion")
                for call in calls:
                    if not isinstance(call["id"], str) or not isinstance(call["function"]["name"], str):
                        raise ValueError("invalid tool call")
                    if not isinstance(json.loads(call["function"]["arguments"]), dict):
                        raise ValueError("invalid tool arguments")
                if not text and not calls:
                    raise ValueError("empty completion")
            except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError):
                p.last_health = "error"
                self.db.add(SystemLog(level="warning", event="provider.failure", details={"provider_id": p.id, "status": status}))
                await self.db.commit()
                continue
            p.last_health = "ok"
            await self.db.commit()
            return Turn(text, calls, p.name, data.get("model") or p.model)
        raise ProvidersUnavailable()
