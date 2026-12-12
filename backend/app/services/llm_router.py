import json
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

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
    response_items: tuple | None = None


def response_input(messages, provider):
    items = []
    for message in messages:
        role = message["role"]
        calls = message.get("tool_calls")
        if role == "tool":
            items.append({"type": "function_call_output", "call_id": message["tool_call_id"],
                          "output": message["content"]})
        elif calls:
            previous = message.get("_responses")
            if previous and previous[:2] == (provider.id, provider.model):
                items.extend(previous[2])
                continue
            if message["content"]:
                items.append({"role": role, "content": message["content"]})
            items.extend({"type": "function_call", "call_id": call["id"],
                          "name": call["function"]["name"], "arguments": call["function"]["arguments"]}
                         for call in calls)
        else:
            items.append({"role": role, "content": message["content"]})
    return items


def function_call(call_id, name, arguments):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}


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

    async def list_models(self, provider):
        native = provider.provider_type == "anthropic"
        headers = self.headers(provider, native)
        base = provider.base_url.rstrip("/")
        if not urlsplit(base).path:
            if provider.provider_type == "glm":
                base += "/api/paas/v4"
            elif provider.provider_type in {"openai", "anthropic", "openai_compatible"}:
                base += "/v1"
        url = base + "/models"
        ids, cursors = set(), set()
        params = None
        while True:
            response = await self.http.get(url, headers=headers, params=params, timeout=provider.timeout_seconds)
            response.raise_for_status()
            page = response.json()
            ids.update(item["id"] for item in page["data"] if isinstance(item["id"], str) and item["id"])
            if not native or not page.get("has_more"):
                return sorted(ids, key=lambda value: (value.casefold(), value))
            cursor = page["last_id"]
            if not isinstance(cursor, str) or not cursor or cursor in cursors:
                raise ValueError("Invalid models cursor")
            cursors.add(cursor)
            params = {"after_id": cursor}

    @staticmethod
    def headers(provider, native):
        if native:
            return {"x-api-key": provider.api_key, "anthropic-version": "2023-06-01"}
        return {"Authorization": "Bearer " + provider.api_key}

    async def complete(self, providers, system, messages, tools, temperature, *, probe=False):
        chat_messages = [{k: v for k, v in msg.items() if k != "_responses"} for msg in messages]
        for p in sorted(providers, key=lambda p: (p.priority, p.id)):
            if not p.enabled and not probe:
                continue
            native = p.provider_type == "anthropic"
            openai_gpt6 = p.provider_type == "openai" and p.model.startswith("gpt-6")
            chat_gpt6 = openai_gpt6 and re.fullmatch(r"gpt-6-(?:luna|sol)(?:-\d{4}-\d{2}-\d{2})?", p.model)
            responses = openai_gpt6 and not chat_gpt6
            body = {"model": p.model, "temperature": temperature, "max_tokens": p.max_tokens}
            headers = self.headers(p, native)
            response_items = None
            if native:
                path = "/messages"
                if re.match(r"claude-(?:haiku|sonnet|opus|fable|mythos)-5(?:-|$)", p.model):
                    body.pop("temperature")
                body.update(system=system, messages=anthropic_messages(chat_messages))
                if tools:
                    body["tools"] = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]} for t in tools]
            elif responses:
                path = "/responses"
                body = {"model": p.model, "instructions": system, "input": response_input(messages, p),
                        "max_output_tokens": p.max_tokens, "store": False,
                        "reasoning": {"effort": "none" if p.model.startswith("gpt-6.1-terra") else "low"},
                        "include": ["reasoning.encrypted_content"]}
                if tools:
                    body["tools"] = [{"type": "function", "strict": False, **t} for t in tools]
            else:
                path = "/chat/completions"
                if chat_gpt6:
                    body.pop("temperature")
                    body.pop("max_tokens")
                    body.update(reasoning_effort="none", max_completion_tokens=p.max_tokens, store=False)
                body["messages"] = [{"role": "system", "content": system}, *chat_messages]
                if tools:
                    body["tools"] = [{"type": "function", "function": t} for t in tools]
            status = 0
            try:
                url = p.base_url.rstrip("/") + path
                response = await self.http.post(url, headers=headers, json=body, timeout=p.timeout_seconds)
                if response.status_code == 400 and "temperature" in body and p.provider_type in {"anthropic", "openai"} and "temperature" in response.text.casefold():
                    body.pop("temperature")
                    response = await self.http.post(url, headers=headers, json=body, timeout=p.timeout_seconds)
                status = response.status_code
                response.raise_for_status()
                data = response.json()
                if native:
                    if data.get("stop_reason") == "max_tokens":
                        raise ValueError("truncated completion")
                    blocks = data["content"]
                    text = " ".join(b["text"] for b in blocks if b["type"] == "text")
                    calls = [function_call(b["id"], b["name"], json.dumps(b["input"]))
                             for b in blocks if b["type"] == "tool_use"]
                elif responses:
                    if data.get("status") == "incomplete":
                        raise ValueError("incomplete response")
                    items = data["output"]
                    text = " ".join(part["text"] for item in items if item["type"] == "message"
                                    for part in item["content"] if part["type"] == "output_text")
                    calls = [function_call(item["call_id"], item["name"], item["arguments"])
                             for item in items if item["type"] == "function_call"]
                    response_items = (p.id, p.model, items)
                else:
                    choice = data["choices"][0]
                    if choice.get("finish_reason") == "length":
                        raise ValueError("truncated completion")
                    msg = choice["message"]
                    text, calls = msg.get("content") or "", msg.get("tool_calls") or []
                if not isinstance(text, str) or not isinstance(calls, list) or len(calls) > 12:
                    raise ValueError("invalid completion")
                for call in calls:
                    if not isinstance(call["id"], str) or not isinstance(call["function"]["name"], str):
                        raise ValueError("invalid tool call")
                    if not isinstance(json.loads(call["function"]["arguments"]), dict):
                        raise ValueError("invalid tool arguments")
                if not (text or "").strip() and not calls:
                    raise ValueError("empty completion")
            except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError):
                p.last_health = "error"
                self.db.add(SystemLog(level="warning", event="provider.failure", details={"provider_id": p.id, "status": status}))
                await self.db.commit()
                continue
            p.last_health = "ok"
            await self.db.commit()
            return Turn(text, calls, p.name, data.get("model") or p.model, response_items)
        raise ProvidersUnavailable()
