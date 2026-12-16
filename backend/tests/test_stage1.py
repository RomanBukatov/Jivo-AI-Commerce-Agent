import asyncio
import json
from datetime import datetime, timedelta, timezone
from secrets import token_urlsafe

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select, text

from backend.app.clients.base import UpstreamError
from backend.app.clients.cscart import CSCartClient
from backend.app.clients import retailcrm
from backend.app.config import COURIER_DELIVERY_GUIDANCE, OFFER_GUIDANCE, OFFER_REPLY, Config
from backend.app.database import Database
from backend.app.main import create_app
from backend.app.models import Conversation, Message, Settings, SystemLog, now
from backend.app.routers.webhooks import ignores_message
from backend.app.services import agent_service
from backend.app.services.agent_service import analogs_for_model, integrations
from backend.app.services.chat_text import (
    ATTACHMENT_MESSAGE, HANDOFF_MESSAGE, OPERATOR_UNAVAILABLE_MESSAGE, REPLY_LIMIT_MESSAGE,
    REPLY_LIMIT_NO_HANDOFF_MESSAGE, sanitize_chat_text,
)

API = "/api/v1"
HOST = "https://fixture.invalid"
PRODUCT = {"product_id": "7", "product": "Образец", "product_code": "DEMO-7", "price": "120.00",
           "amount": "4", "status": "A", "full_description": "<p>Инструкция из карточки</p>",
           "category_ids": [3], "composition": "<b>Компонент</b>"}


def reply(content):
    return {"choices": [{"message": {"content": content}}]}


def call(name, **args):
    return {"choices": [{"message": {"tool_calls": [{"id": name, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}]}}]}


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["tracking_number", "shipment_id", "orders", "missing", "post"])
async def test_tracking_from_cscart_in_playground(env, source):
    api, ext, *_ = env
    ext.crm_number = "306552"
    ext.crm_delivery = {"code": "pochta" if source == "post" else "cdek", "data": {}}
    track = "10364331541"
    if source in ("tracking_number", "shipment_id", "post"):
        ext.shipments = [{"order_id": "306552", "shipment_id": 95928,
                          "carrier": "rus_post" if source == "post" else "sdek",
                          "tracking_number": "" if source == "shipment_id" else track}]
    if source == "orders":
        ext.shipment_ids = ["95928"]
    ext.cdek_im_number = "306552_95928"
    ext.cdek_entity = {"number": ext.cdek_im_number, "cdek_number": track,
                       "statuses": [{"name": "Отправлен в г. транзит", "date_time": "2026-12-15"}]}
    await provider(api)
    ext.llm = [call("get_order_status", order_number="306552"), reply("Заказ найден.")]
    response = await playground(api, "306552")
    order = response["tool_calls"][0]["result"][0]
    lookups = [dict(req.url.params) for req in ext.requests if req.url.path == "/v2/orders"]
    if source == "missing":
        assert order["track_number"] is None and order["tracking"] == {}
        assert not any("sent" in key or "handed" in key for key in order)
        assert lookups == [{"im_number": "306552"}, {"im_number": "7"}]
        llm_request = next(req for req in reversed(ext.requests) if req.url.path.endswith("/chat/completions"))
        system = json.loads(llm_request.content)["messages"][0]["content"]
        assert "Сейчас не удалось автоматически получить трек-номер" in system
    elif source == "post":
        assert order["tracking_url"] == f"https://www.pochta.ru/tracking#{track}"
        assert not lookups
    else:
        assert order["track_number"] == track
        assert order["tracking_url"] == f"https://www.cdek.ru/ru/tracking?order_id={track}"
        assert order["cdek_tracking"]["status"] == "Отправлен в г. транзит"
        assert order["tracking_url"] in response["reply"]
        assert lookups == ([{"cdek_number": track}] if source == "tracking_number"
                           else [{"im_number": "306552_95928"}])


class External:
    def __init__(self):
        self.sent = []
        self.requests = []
        self.llm = []
        self.failures = []
        self.waiting = None
        self.release = None
        self.crm_delivery = {"code": "cdek", "address": {"city": "Москва"}, "data": {"trackNumber": "test-track", "courierId": 8}}
        self.cdek_im_number = None
        self.cdek_entity = None
        self.crm_number = "demo"
        self.crm_orders = None
        self.crm_statuses = {"ready": {"code": "ready", "name": "Готов"}}
        self.crm_courier = {"id": 8, "firstName": "Курьер", "phone": "0000000000"}
        self.shipments = None
        self.shipment_ids = None
        self.crm_phone = "0000000000"
        self.crm_delivery_name = "Партнёрская доставка"
        self.invite_failures = 0
        self.bot_message_hook = None

    async def __call__(self, req):
        self.requests.append(req)
        path = req.url.path
        if self.failures:
            return httpx.Response(self.failures.pop(0))
        if path.endswith(("/chat/completions", "/messages", "/responses", "/models")):
            if self.waiting:
                self.waiting.set()
                await self.release.wait()
            answer = self.llm.pop(0)
            if isinstance(answer, int):
                return httpx.Response(answer)
            if isinstance(answer, httpx.Response):
                return answer
            data = answer
        elif path == "/api/products/":
            data = {"products": [PRODUCT, {**PRODUCT, "product_id": "8"}]}
        elif path == "/api/products/7":
            data = PRODUCT
        elif path in ("/api/shipments/", "/api/shipments"):
            if self.shipments is None:
                return httpx.Response(403)
            assert req.url.params["order_id"] == self.crm_number
            data = {"shipments": self.shipments}
        elif path == f"/api/orders/{self.crm_number}":
            if self.shipment_ids is None:
                return httpx.Response(403)
            data = {"shipment_ids": self.shipment_ids}
        elif path == "/api/v5/orders":
            orders = self.crm_orders if self.crm_orders is not None else [
                {"id": 7, "number": self.crm_number, "status": "ready", "phone": self.crm_phone,
                 "items": [{"quantity": 2, "productName": "Образец"}], "totalSumm": 240, "delivery": self.crm_delivery}]
            data = {"orders": orders}
        elif path.endswith("/reference/delivery-types"):
            data = {"deliveryTypes": {"custom": {"code": "custom", "name": self.crm_delivery_name}}}
        elif path.endswith("/reference/statuses"):
            data = {"statuses": self.crm_statuses}
        elif path.endswith("/reference/couriers"):
            data = {"couriers": [self.crm_courier]}
        elif path.endswith("/oauth/token"):
            data = {"access_token": token_urlsafe(), "expires_in": 3600}
        elif path == "/v2/orders":
            data = {"entity": {"statuses": [{"name": "В пути", "date_time": "2026-01-01"}],
                               "delivery_point": "DEMO", "planned_delivery_date": "2026-01-02"}}
            if "im_number" in req.url.params:
                if req.url.params["im_number"] != self.cdek_im_number:
                    return httpx.Response(400)
                data["entity"].update(cdek_number=12345, number=self.cdek_im_number)
            if self.cdek_entity is not None:
                data["entity"] = self.cdek_entity
        elif path == "/v2/deliverypoints":
            data = [{"location": {"city": "Город", "address": "Тестовый ПВЗ"}}]
        elif path.startswith("/bot/"):
            if req.method == "POST":
                payload = json.loads(req.content)
                if payload["event"] == "BOT_MESSAGE" and self.bot_message_hook:
                    response = await self.bot_message_hook()
                    if response is not None:
                        return response
                if payload["event"] == "INVITE_AGENT" and self.invite_failures:
                    self.invite_failures -= 1
                    return httpx.Response(503)
                self.sent.append(payload)
            return httpx.Response(405 if req.method == "HEAD" else 200)
        else:
            raise AssertionError(path)
        return httpx.Response(200, json=data)


@pytest.fixture
async def env(tmp_path):
    token = token_urlsafe()
    config = Config(_env_file=None, database_path=tmp_path / "stage.db", admin_api_token=token,
                    jivo_webhook_token=token_urlsafe(), jivo_debounce_seconds=0)
    ext = External()
    app = create_app(config, httpx.MockTransport(ext))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=HOST,
                                     headers={"Authorization": "Bearer " + token}) as api:
            secret = token_urlsafe()
            response = await api.put(API + "/settings", json={"cdek_url": HOST + "/v2", "cdek_client_secret": secret,
                "cdek_client_id": "fixture", "retailcrm_url": HOST, "retailcrm_api_key": secret, "cscart_url": HOST,
                "cscart_email": "test@example.invalid", "cscart_api_key": secret, "jivo_endpoint_url": HOST + "/bot",
                "jivo_bot_token": secret})
            assert response.status_code == 200 and secret not in response.text
            async with app.state.db.session() as db:
                clients = integrations(app, await db.get(Settings, 1))
            yield api, ext, clients, app


async def provider(api, kinds=("openai",)):
    providers = [{"name": k, "provider_type": k, "base_url": HOST + "/" + k, "max_tokens": 100,
                  "api_key": token_urlsafe(), "model": "fixture-model", "priority": i} for i, k in enumerate(kinds)]
    result = await api.put(API + "/providers", json=providers[::-1])
    assert result.status_code == 200
    return result.json()


async def playground(api, message="Нужна информация"):
    response = await api.post(API + "/playground/chat", json={"message": message})
    assert response.status_code == 200
    return response.json()


async def test_catalog_cache_retry_and_analogs(env):
    _, ext, clients, _ = env
    ext.failures = [429, 503]
    assert (await clients.cscart.search_products("DEMO-7"))[0]["price"] == "120.00"
    assert {req.url.path for req in ext.requests} == {"/api/products/"}
    assert ext.requests[-1].url.params["pcode"] == "DEMO-7" and "q" not in ext.requests[-1].url.params
    await clients.cscart.search_products("DEMO-7")
    assert len(ext.requests) == 3
    card = await clients.cscart.get_product(7)
    assert card["instruction"] == "" and card["description"] == "Инструкция из карточки"
    assert card["composition"] == "Компонент"
    assert [p["id"] for p in await clients.cscart.get_product_analogs(7)] == [8]
    assert len([r for r in ext.requests if r.url.path == "/api/products/7"]) == 1


@pytest.mark.parametrize("respond_at", [1, 2])
async def test_cscart_dosage_search_and_fallback(env, respond_at):
    _, _, clients, _ = env
    queries = []
    target = {**PRODUCT, "product_id": "10", "product": "Апоквел 5.4 мг 20 таблеток"}
    wrong_dose = {**target, "product_id": "11", "product": "Апоквел 16 мг 20 таблеток"}
    unavailable = {**target, "product_id": "12", "amount": "0"}

    def upstream(request):
        assert request.url.path == "/api/products/"
        assert all(request.url.params[key] == value for key, value in {
            "match": "all", "pname": "Y", "pkeywords": "Y", "pcode_from_q": "Y"}.items())
        queries.append(request.url.params["q"])
        assert "pcode" not in request.url.params
        products = [wrong_dose, unavailable, target] if len(queries) == 2 else [target]
        return httpx.Response(200, json={"products": products if len(queries) == respond_at else []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
        client = CSCartClient(http, clients.cscart.s)
        assert [p["id"] for p in await client.search_products("Апоквел 5,4 мг", limit=1)] == [10]
    assert queries == ["апоквел 5.4", "апоквел"][:respond_at]


async def test_cscart_cleans_bars_query_and_ranks_keyword_fallback(env):
    _, _, clients, _ = env
    queries = []

    def upstream(request):
        queries.append((request.url.params["q"], request.url.params.get("pcode")))
        products = [
            {**PRODUCT, "product_id": "8", "product": "Капли Барс Форте от клещей для кошек"},
            {**PRODUCT, "product_id": "9", "product": "Капли Барс Форте от клещей для собак"},
        ]
        return httpx.Response(200, json={"products": products if len(queries) > 1 else []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
        client = CSCartClient(http, clients.cscart.s)
        result = await client.search_products("оригинальные капли Барс Форте от клещей для собак")
    assert queries == [("барс форте", None), ("форте", None), ("барс", None)]
    assert [p["id"] for p in result] == [9, 8]


async def test_cscart_text_and_numeric_sku_filter_disabled_products(env):
    _, _, clients, _ = env
    expected = [{"q": "апоквел"}, {"pcode": "3369"}]

    def upstream(req):
        assert {k: v for k, v in req.url.params.items() if k in {"q", "pcode"}} == expected.pop(0)
        product = {**PRODUCT, "product": "Апоквел", "product_code": "3369"}
        return httpx.Response(200, json={"products": [product,
            {**product, "product_id": 8, "amount": "0"},
            {**product, "product_id": 9, "status": "D"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
        client = CSCartClient(http, clients.cscart.s)
        for query in ("апоквел", "3369"):
            assert [(row["id"], row["in_stock"]) for row in await client.search_products(query)] == [(7, True), (8, False)]
    assert not expected


async def test_cscart_instruction_seo_and_analog_evidence(env):
    _, _, clients, _ = env
    active = {"description": "Действующее вещество", "value": "<b>Компонент</b>", "variant_id": "3"}
    original = {**PRODUCT, "product": "Пример таблетки 5.4 мг", "seo_name": "primer-5-4",
                "instruction": "<p>Официальная инструкция.</p><script>скрипт</script>",
                "product_features": {"20": active}, "similar_product_ids": []}
    variant = {**original, "product_id": "8", "product": "Пример таблетки 16 мг"}
    analog = {**original, "product_id": "9", "product": "Другой препарат 5.4 мг"}
    similar_category = {**original, "product_id": "10", "product": "Категория 1 мг", "product_features": {}}
    sold_out = {**analog, "product_id": "11", "amount": "0"}
    cards = {p["product_id"]: p for p in (original, variant, analog, similar_category, sold_out)}

    def upstream(request):
        if request.url.path == "/api/products/":
            if request.url.params.get("pid"):
                assert request.url.params["get_frontend_urls"] == "Y"
                product = cards[request.url.params["pid"]]
                return httpx.Response(200, json={"products": [{**product, "url": HOST + "/primer-5-4.html"}]})
            rows = [original, variant, analog, similar_category, sold_out]
            return httpx.Response(200, json={"products": rows})
        return httpx.Response(200, json=cards[request.url.path.rsplit("/", 1)[-1]])

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
        client = CSCartClient(http, clients.cscart.s)
        card = await client.get_product(7)
        assert card["description"] == "Инструкция из карточки"
        assert card["instruction"] == "Официальная инструкция."
        assert card["composition"] == "Компонент"
        assert card["url"] == HOST + "/primer-5-4.html"
        analogs = await client.get_product_analogs(7)
        assert [(p["id"], p["match_basis"]) for p in analogs] == [
            (9, "active_ingredient"), (10, "category"), (8, "same_product_variant")]
        assert {group: [row["id"] for row in products] for group, products in analogs_for_model(analogs).items()} == {
            "same_active_ingredient": [9], "different_packaging_or_dosage": [8], "related_products_not_substitutes": [10]}


@pytest.mark.parametrize("destination", ["/api/products/7/", "https://other.invalid/api/products/7/", "http://fixture.invalid/api/products/7/"])
async def test_cscart_get_redirect(env, destination):
    _, _, clients, _ = env
    requests = []

    def upstream(request):
        requests.append(request)
        if request.url.path == "/api/products/7":
            return httpx.Response(301, headers={"location": destination})
        if request.url.path == "/api/products/7/":
            return httpx.Response(302, headers={"location": "../8"})
        return httpx.Response(200, json={**PRODUCT, "product_id": "8"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream), follow_redirects=True) as http:
        cscart = CSCartClient(http, clients.cscart.s)
        if destination.startswith("/"):
            assert (await cscart.get_product(7))["id"] == 8
            assert [req.url.path for req in requests] == ["/api/products/7", "/api/products/7/", "/api/products/8"]
            assert all(req.method == "GET" and req.headers["authorization"] == requests[0].headers["authorization"] for req in requests)
        else:
            with pytest.raises(UpstreamError, match="CSCartClient") as exc:
                await cscart.get_product(7)
            assert exc.value.status == 301 and len(requests) == 1


async def test_crm_filters_reference_and_courier(env):
    _, ext, clients, _ = env
    ext.crm_delivery = {"code": "courier", "data": {"courierId": 8}}
    rows = await clients.retailcrm.find_orders("demo", "8 000 000 00 00", "fixture")
    req = ext.requests[0]
    assert req.url.params["filter[customer]"] == "70000000000" and req.url.params["filter[sites][]"] == "fixture"
    assert req.headers.get("x-api-key")
    assert rows[0]["status"] == "Готов" and rows[0]["courier"]["name"] == "Курьер"
    assert rows[0]["items"][0]["quantity"] == 2
    assert await clients.retailcrm.find_orders("another") == []
    assert len([r for r in ext.requests if r.url.path.endswith("/statuses")]) == 1


@pytest.mark.parametrize("separator", [", ", ";", "/", "|", "?", "\n", " и ", " ", ""])
async def test_crm_courier_only_exposes_first_name_and_phone(env, separator):
    _, ext, clients, _ = env
    ext.crm_delivery = {"code": "courier", "data": {"courierId": 8}}
    ext.crm_courier = {"id": 8, "name": "Евгений Алексеев Иванович", "firstName": "Евгений",
                       "lastName": "Алексеев", "patronymic": "Иванович",
                       "phone": f"8 985 550-02-72{separator}8 967-066-76-83"}

    order, = await clients.retailcrm.find_orders("demo")

    assert order["courier"] == {"name": "Евгений", "phone": "8 985 550-02-72"}


@pytest.mark.parametrize(("phone", "phones"), [
    ("", ["8 985 550-02-72", "8 967-066-76-83"]),
    ("8 985 550-02-72", [{"number": "8 967-066-76-83"}]),
])
async def test_crm_courier_falls_back_to_first_word_and_first_listed_phone(env, phone, phones):
    _, ext, clients, _ = env
    ext.crm_delivery = {"code": "courier", "data": {"courierId": 8}}
    ext.crm_courier = {"id": 8, "name": "  Евгений   Алексеев", "firstName": " ",
                       "phone": phone, "phones": phones}

    order, = await clients.retailcrm.find_orders("demo")

    assert order["courier"] == {"name": "Евгений", "phone": "8 985 550-02-72"}


async def test_crm_courier_with_full_name_in_first_name_and_phone_object(env):
    _, ext, clients, _ = env
    ext.crm_delivery = {"code": "courier", "data": {"courierId": 8}}
    ext.crm_courier = {"id": 8, "firstName": "Евгений Алексеев",
                       "phone": {"number": "8 985 550-02-72, 8 967-066-76-83"}}

    order, = await clients.retailcrm.find_orders("demo")

    assert order["courier"] == {"name": "Евгений", "phone": "8 985 550-02-72"}


@pytest.mark.parametrize(("app_timezone", "date", "time", "expected_time", "is_today"), [
    ("Europe/Moscow", "2026-12-15", {"from": "09:00", "to": "18:00"}, "09:00–18:00", True),
    ("Europe/Moscow", "2026-12-14", {"custom": "После 12:00"}, "После 12:00", False),
    ("Europe/Moscow", None, {}, None, False),
    ("UTC", "2026-12-15", {}, None, False),
])
async def test_crm_delivery_schedule_uses_app_timezone(env, monkeypatch, app_timezone, date, time, expected_time, is_today):
    _, ext, clients, app = env

    class FixedDateTime:
        @staticmethod
        def now(tz):
            return datetime(2026, 12, 14, 22, 30, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(retailcrm, "datetime", FixedDateTime)
    app.state.config.app_timezone = app_timezone
    ext.crm_delivery = {"code": "courier", "date": date, "time": time}
    crm = integrations(app, clients.retailcrm.s).retailcrm

    order, = await crm.find_orders("demo")

    assert (order["delivery_date"], order["delivery_time"], order["is_delivery_today"]) == (date, expected_time, is_today)


async def test_courier_guidance_applies_to_default_and_custom_prompts(env):
    api, ext, *_ = env
    assert COURIER_DELIVERY_GUIDANCE in (await api.get(API + "/settings/default-prompt")).json()["text"]
    await api.put(API + "/settings", json={"system_prompt": "Тестовый промпт магазина."})
    await provider(api)
    ext.llm = [reply("Проверка.")]
    await playground(api, "Когда будет доставка?")
    request = next(req for req in ext.requests if req.url.path.endswith("/chat/completions"))
    assert COURIER_DELIVERY_GUIDANCE in json.loads(request.content)["messages"][0]["content"]


async def test_crm_self_delivery_and_custom_reference(env):
    _, ext, clients, _ = env
    ext.crm_delivery = {"code": "self-delivery", "address": {"address": "PRIVATE"}, "data": {"courierId": 8}}
    order, = await clients.retailcrm.find_orders("demo")
    assert (order["delivery_category"], order["delivery_type"], order["courier"]) == ("self_delivery", "Самовывоз", None)
    assert order["total"] == 240 and "PRIVATE" not in str(order)
    assert not any(r.url.path.endswith("/couriers") for r in ext.requests)
    ext.crm_delivery = {"code": "custom"}
    custom, = await clients.retailcrm.find_orders("demo")
    assert custom["delivery_type"] == "Партнёрская доставка"
    assert sum(r.url.path.endswith("/delivery-types") for r in ext.requests) == 1


async def test_crm_cdek_reference_name_and_double_phone(env):
    _, ext, clients, _ = env
    ext.crm_delivery = {"code": "custom", "data": {"trackNumber": "demo"}}
    ext.crm_delivery_name = "  СДЭК  "
    ext.crm_phone = "8 (900) 000-00-00 ? +7 (901) 000-00-00"
    for phone in ("89000000000", "89010000000"):
        order, = await clients.retailcrm.find_orders(phone=phone)
        assert order["delivery_category"] == "cdek" and order["delivery_type"] == "СДЭК"
        assert order["tracking_url"].endswith("order_id=demo")
    assert await clients.retailcrm.find_orders(phone="89020000000") == []


@pytest.mark.parametrize(("has_active", "order_number", "expected"), [
    (True, None, "306552"),
    (False, None, "304541"),
    (True, "304543", "304543"),
])
async def test_crm_phone_lookup_prefers_active_or_latest_order(env, has_active, order_number, expected):
    _, ext, clients, _ = env
    ext.crm_phone = "79990001122"
    ext.crm_statuses = {code: {"code": code, "group": group, "name": code}
                        for code, group in [("paid", "approval"), ("complete", "complete"),
                                            ("paid-to-courier", "complete"), ("cancel-other", "cancel")]}
    rows = [(130, "304543", "2026-02-20", "complete"),
            (12, "304542", "2026-03-01", "complete"),
            (21, "304541", "2026-03-01", "complete")]
    if has_active:
        rows.extend([(140, "306552", "2026-04-01", "paid"),
                     (141, "306553", "2026-04-02", "cancel-other"),
                     (142, "306554", "2026-04-03", "paid-to-courier")])
    ext.crm_orders = [{"id": identifier, "number": number, "createdAt": date, "status": status,
                       "phone": ext.crm_phone} for identifier, number, date, status in rows]
    orders = await agent_service.execute(clients, "get_order_status",
                                         {"phone": "89990001122", "order_number": order_number}, clients.retailcrm.s)
    assert [order["number"] for order in orders] == [expected]


@pytest.mark.parametrize(("has_active", "expected"), [(True, ["active-order", "active-customer"]), (False, ["latest"])])
async def test_crm_email_lookup_prefers_active_or_latest_without_personal_data(env, has_active, expected):
    _, ext, clients, _ = env
    settings = clients.retailcrm.s
    settings.retailcrm_site = "fixture"
    email = "buyer@example.invalid"
    private = {
        "phone": "+7 999 000 11 22",
        "delivery": {"code": "courier", "address": {"address": "PRIVATE HOME"}},
    }
    ext.crm_orders = [
        {**private, "number": "older", "createdAt": "2026-01-01", "status": "complete", "email": email},
        {**private, "number": "latest", "createdAt": "2026-02-01", "status": "complete", "email": email},
        {**private, "number": "other", "createdAt": "2026-03-01", "status": "ready", "email": "other@example.invalid"},
    ]
    if has_active:
        ext.crm_orders.extend([
            {**private, "number": "active-order", "status": "ready", "email": " Buyer@Example.Invalid "},
            {**private, "number": "active-customer", "status": "ready", "email": "other@example.invalid",
             "customer": {"email": email}},
        ])
    tool_call = call("get_order_status", email=" BUYER@example.invalid ")["choices"][0]["message"]["tool_calls"][0]
    trace = await agent_service.run_tool(clients, tool_call, settings)
    assert trace["arguments"] == {"email": "[скрыт]"}
    assert [row["number"] for row in trace["result"]] == expected
    assert all(value not in str(trace["result"]).lower()
               for value in (email, "other@example.invalid", private["phone"], "private home"))
    request = next(req for req in ext.requests if req.url.path == "/api/v5/orders")
    assert request.url.params["filter[email]"] == email
    assert request.url.params["filter[sites][]"] == "fixture"


async def test_cdek_list_uses_latest_active_invoice(env):
    _, ext, clients, _ = env
    ext.cdek_im_number = "demo"
    cancelled = {"number": "demo", "cdek_number": 11, "statuses": [
        {"code": "CANCELLED", "date_time": "2026-04-04"}]}
    active = {"number": "demo", "cdek_number": 12, "statuses": [
        {"code": "CREATED", "date_time": "2026-04-01"}, {"name": "В пути", "date_time": "2026-04-02"}]}
    ext.cdek_entity = [cancelled, active]
    tracking = await clients.cdek.get_order_by_im_number("demo")
    assert tracking["cdek_number"] == "12" and tracking["status"] == "В пути"
    older = {**active, "cdek_number": 10, "statuses": [{"date_time": "2026-03-31"}]}
    ext.cdek_entity = [active, cancelled, older]
    assert (await clients.cdek.get_order_by_im_number("demo"))["cdek_number"] == "12"


async def test_cdek_refresh_and_point(env):
    _, ext, clients, _ = env
    await clients.cdek.check_connection()
    old = clients.cdek.token
    ext.failures = [401]
    result = await clients.cdek.get_order_tracking("test-track")
    assert result["status"] == "В пути" and "address" not in result
    assert result["planned_delivery_date"] == "2026-01-02"
    assert old != clients.cdek.token
    await clients.cdek.get_order_tracking("test-track")
    assert sum(r.url.path.endswith("oauth/token") for r in ext.requests) == 2


async def test_jivo_wire_format(env):
    _, ext, clients, _ = env
    await clients.jivo.send("chat", "client", "Ответ")
    await clients.jivo.send("chat", "client")
    msg, invite = ext.sent
    assert msg["message"]["type"] == "TEXT" and msg["message"]["text"] == "Ответ"
    assert invite["event"] == "INVITE_AGENT" and invite["client_id"] == "client"


@pytest.mark.parametrize("fallback", ["deepseek", "anthropic"])
async def test_fallback_and_catalog_cycle(env, fallback):
    api, ext, _, _ = env
    await provider(api, ("openai", fallback))
    # Disable the first provider at the upstream on every turn.
    if fallback == "deepseek":
        answers = [call("search_catalog", query="Образец"), call("get_product_instruction", product_id=7), reply("Инструкция из карточки")]
    else:
        answers = [{"content": [{"type": "tool_use", "id": "search", "name": "search_catalog", "input": {"query": "Образец"}}]},
                   {"content": [{"type": "tool_use", "id": "card", "name": "get_product_instruction", "input": {"product_id": 7}}]},
                   {"content": [{"type": "text", "text": "Инструкция из карточки"}]}]
    for answer in answers:
        ext.llm.extend([503, answer])
    result = await playground(api)
    assert result["provider_used"] == fallback and result["reply"] == "Инструкция из карточки"
    assert [t["name"] for t in result["tool_calls"]] == ["search_catalog", "get_product_instruction"]
    requests = [r for r in ext.requests if r.url.path.startswith(("/openai/", f"/{fallback}/"))]
    assert len(requests) == 6
    if fallback == "anthropic":
        assert requests[-1].headers["anthropic-version"] == "2023-06-01"
        assert json.loads(requests[-1].content)["messages"][-1]["content"][0]["type"] == "tool_result"
    dashboard = (await api.get(API + "/dashboard")).json()
    assert dashboard["total_conversations"] == 1 and dashboard["autonomy_percent"] == 100
    assert dashboard["top_tools"]["search_catalog"] == 1
    logs = (await api.get(API + "/logs?level=warning&event=provider.failure")).json()
    assert len(logs) == 3


async def test_crm_enrichment_in_playground(env):
    api, ext, _, _ = env
    await provider(api)
    ext.llm = [call("get_order_status", order_number="demo"), reply("В пути")]
    res = await playground(api)
    order = res["tool_calls"][0]["result"][0]
    assert order["tracking_url"].endswith("?order_id=test-track") and order["tracking"]["status"] == "В пути"
    assert order["courier"] is None and "address" not in order["tracking"]
    transcript = (await api.get(API + f"/conversations/{res['conversation_id']}")).json()
    assert transcript["messages"][-1]["tool_calls_json"] == res["tool_calls"]


async def test_crm_base_status_survives_malformed_cdek_response(env):
    _, ext, clients, _ = env
    ext.cdek_entity = {"delivery_point": "DEMO", "to_location": "invalid location"}
    order, = await agent_service.execute(clients, "get_order_status", {"order_number": "demo"}, clients.retailcrm.s)
    assert order["status"] == "Готов" and order["tracking"] == {"error": "tracking_unavailable"}


@pytest.mark.parametrize("im_number,attempts", [("demo", ["demo"]), ("7", ["demo", "7"])])
async def test_cdek_tracking_fallback_by_order_number_in_playground(env, im_number, attempts):
    api, ext, _, _ = env
    ext.crm_delivery = {"code": "store-delivery", "integrationCode": "sdek", "data": {}}
    ext.cdek_im_number = im_number
    await provider(api)
    ext.llm = [call("get_order_status", order_number="demo"), reply("Заказ отправлен.")]
    response = await playground(api, "Где заказ demo?")
    order = response["tool_calls"][0]["result"][0]
    assert order["track_number"] == "12345"
    assert order["tracking_url"] == "https://www.cdek.ru/ru/tracking?order_id=12345"
    assert order["tracking"]["history"][0]["name"] == "В пути"
    assert order["cdek_tracking"] == {"status": "В пути", "delivery_point": "DEMO", "city": "Город",
                                      "planned_delivery_date": "2026-01-02"}
    assert "«В пути»" in response["reply"] and order["tracking_url"] in response["reply"]
    assert [req.url.params["im_number"] for req in ext.requests if req.url.path == "/v2/orders"] == attempts


def event(kind, mid="event-1"):
    return {"id": mid, "event": kind, "chat_id": "chat", "client_id": "client",
            "sender": {"name": "Тест"}, "message": {"text": "Оператор"}}


async def wait_until(check):
    async with asyncio.timeout(5):
        while not check():
            await asyncio.sleep(.01)


async def test_jivo_offer_and_reminder_use_fixed_reply_without_inviting_agent(env):
    api, ext, _, app = env
    await provider(api)
    await api.patch(API + "/settings", json={"system_prompt": "Помоги покупателю.", "max_bot_replies_per_session": 1})
    combined = call("transfer_to_operator", reason="Просит менеджера")
    combined["choices"][0]["message"]["tool_calls"].extend(call("reply_to_offer")["choices"][0]["message"]["tool_calls"])
    ext.llm = [combined, call("reply_to_offer")]
    url = "/webhooks/jivo/" + app.state.config.jivo_webhook_token.get_secret_value()
    for index, message in enumerate(["Предлагаем продвижение сайта, соедините с менеджером", "Напоминаю о себе"], 1):
        payload = event("CLIENT_MESSAGE", str(index))
        payload["message"]["text"] = message
        assert (await api.post(url, json=payload)).status_code == 200
        await wait_until(lambda: len(ext.sent) >= index and not app.state.background_tasks)
    assert [item["event"] for item in ext.sent] == ["BOT_MESSAGE", "BOT_MESSAGE"]
    assert all(item["message"]["text"] == OFFER_REPLY for item in ext.sent)
    request = next(req for req in ext.requests if req.url.path.endswith("/chat/completions"))
    assert OFFER_GUIDANCE in json.loads(request.content)["messages"][0]["content"]


async def test_direct_offer_reply_without_knowledge_base(env):
    api, ext, *_ = env
    await provider(api)
    ext.llm = [reply(OFFER_REPLY)]
    result = await playground(api, "Куда отправить коммерческое предложение?")
    assert result["reply"] == OFFER_REPLY and result["status"] == "active"
    assert result["tool_calls"] == []


async def test_webhook_duplicates_and_transfer(env):
    api, ext, _, app = env
    await provider(api)
    ext.llm = [call("transfer_to_operator", reason="Просьба")]
    token = app.state.config.jivo_webhook_token.get_secret_value()
    urls = ["/webhooks/jivo/" + token, "/webhooks/jivo?token=" + token]
    replies = await asyncio.gather(*(api.post(url, json=event("CLIENT_MESSAGE")) for url in urls))
    assert all(r.status_code == 200 for r in replies)
    await wait_until(lambda: len(ext.sent) == 2 and not app.state.background_tasks)
    assert [m["event"] for m in ext.sent] == ["BOT_MESSAGE", "INVITE_AGENT"]
    assert ext.sent[0]["message"]["text"] == HANDOFF_MESSAGE
    assert "message" not in ext.sent[1] and ext.sent[0]["id"] != ext.sent[1]["id"]
    conv = (await api.get(API + "/conversations")).json()[0]
    assert conv["status"] == "escalated"
    history = (await api.get(API + f"/conversations/{conv['id']}")).json()["messages"]
    assert [m["role"] for m in history] == ["user", "assistant"]
    logs = (await api.get(API + "/logs", params={"event": "jivo.delivery_ok"})).json()
    assert [(log["details"]["jivo_event"], log["details"]["status"]) for log in logs] == [
        ("INVITE_AGENT", 200), ("BOT_MESSAGE", 200)]
    assert all(log["details"]["message_id"] == history[1]["id"] for log in logs)


@pytest.mark.parametrize("paused", [False, True])
async def test_jivo_attachment_with_null_text(env, paused):
    api, ext, _, app = env
    await provider(api)
    if paused:
        await api.patch(API + "/settings", json={"bot_enabled": False})
    url = "/webhooks/jivo/" + app.state.config.jivo_webhook_token.get_secret_value()
    payload = {**event("CLIENT_MESSAGE"), "message": {"type": "PHOTO", "text": None}}
    assert (await api.post(url, json=payload)).status_code == 200
    expected = ["INVITE_AGENT"] if paused else ["BOT_MESSAGE", "INVITE_AGENT"]
    await wait_until(lambda: len(ext.sent) == len(expected) and not app.state.background_tasks)
    assert [message["event"] for message in ext.sent] == expected
    if not paused:
        assert ext.sent[0]["message"]["text"] == ATTACHMENT_MESSAGE
    assert all(req.url.path.startswith("/bot/") for req in ext.requests)


async def test_jivo_agent_unavailable_notifies_and_waits(env):
    api, ext, _, app = env
    url = "/webhooks/jivo/" + app.state.config.jivo_webhook_token.get_secret_value()
    payload = {**event("CLIENT_MESSAGE"), "message": {"type": "PHOTO", "text": None}}
    await api.post(url, json=payload)
    await wait_until(lambda: len(ext.sent) == 2 and not app.state.background_tasks)
    payload = event("AGENT_UNAVAILABLE", "unavailable")
    assert (await api.post(url, json=payload)).status_code == 200
    assert (await api.post(url, json=payload)).status_code == 200
    await wait_until(lambda: len(ext.sent) == 3 and not app.state.background_tasks)
    assert ext.sent[-1]["message"]["text"] == OPERATOR_UNAVAILABLE_MESSAGE
    conv, = (await api.get(API + "/conversations")).json()
    assert conv["status"] == "waiting_operator" and not conv["handed_off"]
    assert (await api.get(API + "/logs?event=jivo.agent_unavailable")).json()

    ext.invite_failures = 3
    assert (await api.post(url, json=event("CLIENT_MESSAGE", "retry-failed"))).status_code == 200
    await wait_until(lambda: ext.invite_failures == 0 and not app.state.background_tasks)
    assert len(ext.sent) == 3

    assert (await api.post(url, json=event("CLIENT_MESSAGE", "retry-ok"))).status_code == 200
    await wait_until(lambda: len(ext.sent) == 4 and not app.state.background_tasks)
    assert ext.sent[-1]["event"] == "INVITE_AGENT"
    assert (await api.post(url, json=event("AGENT_UNAVAILABLE", "still-unavailable"))).status_code == 200
    assert (await api.post(url, json=event("CLIENT_MESSAGE", "retry-again"))).status_code == 200
    await wait_until(lambda: len(ext.sent) == 5 and not app.state.background_tasks)
    assert [message["event"] for message in ext.sent[2:]] == ["BOT_MESSAGE", "INVITE_AGENT", "INVITE_AGENT"]
    history = (await api.get(API + f"/conversations/{conv['id']}")).json()["messages"]
    assert [message["content"] for message in history if message["role"] == "assistant"] == [
        ATTACHMENT_MESSAGE, OPERATOR_UNAVAILABLE_MESSAGE,
    ]


async def test_jivo_invite_failure_leaves_chat_eligible_for_retry(env):
    api, ext, _, app = env
    url = "/webhooks/jivo/" + app.state.config.jivo_webhook_token.get_secret_value()
    ext.invite_failures = 3
    photo = {**event("CLIENT_MESSAGE"), "message": {"type": "PHOTO", "text": None}}
    assert (await api.post(url, json=photo)).status_code == 200
    await wait_until(lambda: ext.invite_failures == 0 and not app.state.background_tasks)
    conv, = (await api.get(API + "/conversations")).json()
    assert conv["status"] == "waiting_operator" and not conv["handed_off"]
    failed, = (await api.get(API + "/logs?event=jivo.delivery_failed")).json()
    assert failed["details"]["jivo_event"] == "INVITE_AGENT" and failed["details"]["status"] == 503
    assert (await api.post(url, json=event("CLIENT_MESSAGE", "next"))).status_code == 200
    await wait_until(lambda: ext.sent[-1]["event"] == "INVITE_AGENT" and not app.state.background_tasks)
    assert ext.sent[-2]["message"]["text"] == HANDOFF_MESSAGE
    conv, = (await api.get(API + "/conversations")).json()
    assert conv["status"] == "escalated" and conv["handed_off"]


@pytest.mark.parametrize("escalation,endpoint", [(True, HOST + "/bot/channel"), (False, HOST + "/bot/channel"), (True, "")])
async def test_jivo_webhook_alias_when_paused(env, escalation, endpoint):
    api, ext, _, app = env
    token = app.state.config.jivo_webhook_token.get_secret_value()
    app.state.config.jivo_webhook_token = SecretStr(token + "/channel")
    response = await api.put(API + "/settings", json={"bot_enabled": False, "escalation_enabled": escalation,
                             "jivo_endpoint_url": endpoint, "jivo_bot_token": ""})
    assert response.status_code == 200
    payload = event("CLIENT_MESSAGE")
    url = "/jivo/webhook"
    for params in ({}, {"secret": "wrong/channel"}, [("secret", token), ("secret", token)]):
        assert (await api.post(url, params=params, json=payload)).status_code == 401
    for supplied in (token, token + "/channel"):
        reply = await api.post(url, params={"secret": supplied}, json=payload)
        assert reply.status_code == 200 and reply.json() == {"ok": True}

    conv = (await api.get(API + "/conversations")).json()[0]
    if escalation and endpoint:
        await wait_until(lambda: ext.sent)
        await wait_until(lambda: not app.state.background_tasks)
        assert [message["event"] for message in ext.sent] == ["INVITE_AGENT"]
        assert [str(req.url) for req in ext.requests] == [endpoint]
        conv = (await api.get(API + "/conversations")).json()[0]
        assert conv["status"] == "escalated"
    else:
        assert conv["status"] == "active" and not ext.requests


@pytest.mark.parametrize("kind,status", [("AGENT_JOINED", "operator_joined"), ("CHAT_CLOSED", "closed")])
async def test_operator_interrupts_inflight_turn(env, kind, status):
    api, ext, _, app = env
    await provider(api)
    ext.waiting, ext.release = asyncio.Event(), asyncio.Event()
    ext.llm = [call("transfer_to_operator", reason="Просьба")]
    url = "/webhooks/jivo/" + app.state.config.jivo_webhook_token.get_secret_value()
    await api.post(url, json=event("CLIENT_MESSAGE"))
    await asyncio.wait_for(ext.waiting.wait(), 3)
    assert (await api.post(url, json=event(kind, "joined"))).status_code == 200
    ext.release.set()
    assert (await api.post(url, json=event("CLIENT_MESSAGE", "next"))).status_code == 200
    await wait_until(lambda: not ext.llm)
    conv = (await api.get(API + "/conversations")).json()[0]
    assert conv["status"] == status
    messages = (await api.get(API + f"/conversations/{conv['id']}")).json()["messages"]
    assert [m["role"] for m in messages] == ["user", "user"] and not ext.sent


async def test_operator_join_cancels_bot_retry_and_late_unavailable(env):
    api, ext, _, app = env
    await provider(api)
    await api.patch(API + "/settings", json={"knowledge_base": "fixture"})
    url = "/webhooks/jivo/" + app.state.config.jivo_webhook_token.get_secret_value()
    attempts = 0

    async def send():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            assert (await api.post(url, json=event("AGENT_JOINED", "joined"))).status_code == 200
            assert (await api.post(url, json=event("AGENT_UNAVAILABLE", "late"))).status_code == 200
            return httpx.Response(503)

    ext.bot_message_hook = send
    ext.llm = [reply("fixture reply")]
    await api.post(url, json=event("CLIENT_MESSAGE"))
    await wait_until(lambda: attempts and not app.state.background_tasks)
    conv, = (await api.get(API + "/conversations")).json()
    assert conv["status"] == "operator_joined" and conv["handed_off"]
    assert attempts == 1 and not ext.sent


async def test_failed_delivery_is_absent_from_reply_limit_and_history(env):
    api, ext, _, app = env
    await provider(api)
    await api.patch(API + "/settings", json={"knowledge_base": "fixture", "max_bot_replies_per_session": 1})
    url = "/webhooks/jivo/" + app.state.config.jivo_webhook_token.get_secret_value()
    async def fail():
        return httpx.Response(400)

    ext.bot_message_hook = fail
    ext.llm = [reply("undelivered fixture"), reply("delivered fixture")]
    await api.post(url, json=event("CLIENT_MESSAGE", "first"))
    async def messages():
        conv, = (await api.get(API + "/conversations")).json()
        return (await api.get(API + f"/conversations/{conv['id']}")).json()["messages"]
    await wait_until(lambda: len(ext.llm) == 1 and not app.state.background_tasks)
    assert (await messages())[-1]["delivery_status"] == "failed"
    ext.bot_message_hook = None
    await api.post(url, json=event("CLIENT_MESSAGE", "second"))
    await wait_until(lambda: bool(ext.sent) and not app.state.background_tasks)
    assert ext.sent[0]["message"]["text"] == "delivered fixture"
    last_request = [req for req in ext.requests if req.url.path.endswith("/chat/completions")][-1]
    assert "undelivered fixture" not in last_request.content.decode()
    assert (await messages())[-1]["delivery_status"] == "delivered"


async def test_delivery_status_migration_is_idempotent(tmp_path):
    database = Database(tmp_path / "legacy.db")
    try:
        await database.initialize()
        async with database.session() as db:
            conv = Conversation(source="jivo")
            db.add(conv)
            await db.flush()
            db.add_all([Message(conversation_id=conv.id, role="assistant", content="old"),
                        Message(conversation_id=conv.id, role="assistant", content="queued", pending=True)])
            await db.commit()
        async with database.engine.begin() as conn:
            await conn.exec_driver_sql("ALTER TABLE messages DROP COLUMN delivery_status")
        await database.initialize()
        await database.initialize()
        async with database.session() as db:
            statuses = await db.scalars(select(Message.delivery_status).order_by(Message.id))
            assert list(statuses) == ["delivered", "pending"]
    finally:
        await database.engine.dispose()


async def test_paused_unavailable_reinvites_silently(env):
    api, ext, _, app = env
    await api.patch(API + "/settings", json={"bot_enabled": False})
    url = "/webhooks/jivo/" + app.state.config.jivo_webhook_token.get_secret_value()
    await api.post(url, json=event("CLIENT_MESSAGE"))
    await wait_until(lambda: len(ext.sent) == 1 and not app.state.background_tasks)
    await api.post(url, json=event("AGENT_UNAVAILABLE"))
    await api.post(url, json=event("CLIENT_MESSAGE", "retry"))
    await wait_until(lambda: len(ext.sent) >= 2 and not app.state.background_tasks)
    assert [message["event"] for message in ext.sent] == ["INVITE_AGENT", "INVITE_AGENT"]


@pytest.mark.parametrize("field", ["jivo_endpoint_url", "cscart_url", "retailcrm_url", "cdek_url"])
async def test_integration_urls_reject_loopback(env, field):
    api, _, _, _ = env
    response = await api.patch(API + "/settings", json={field: "https://127.0.0.1"})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", field]


@pytest.mark.parametrize("change", [{"base_url": "https://next.invalid/v1"}, {"provider_type": "anthropic"}])
async def test_provider_destination_change_clears_key(env, change):
    api, _, _, _ = env
    row, = await provider(api)
    blocked = await api.put(API + "/providers", json=[{**row, "base_url": "https://127.0.0.1"}])
    assert blocked.status_code == 422
    assert (await api.get(API + "/providers")).json() == [row]
    same_origin = await api.put(API + "/providers", json=[{**row, "base_url": HOST + ":443/new-path"}])
    assert same_origin.json()[0]["api_key"] == "********"
    result = await api.put(API + "/providers", json=[{**same_origin.json()[0], **change}])
    assert result.json()[0]["api_key"] == ""


@pytest.mark.parametrize("field,secret", [("jivo_endpoint_url", "jivo_bot_token"), ("cdek_url", "cdek_client_secret")])
async def test_integration_destination_change_clears_key(env, field, secret):
    api, _, _, _ = env
    masked = (await api.get(API + "/settings")).json()[secret]
    result = await api.patch(API + "/settings", json={field: "https://next.invalid", secret: masked})
    assert result.json()[secret] == ""
    result = await api.patch(API + "/settings", json={field: HOST, secret: "explicit-fixture-secret"})
    assert result.json()[secret] == "********"


async def test_track_cdek_only_returns_minimal_fields(env, monkeypatch):
    _, _, clients, _ = env

    async def tracking(number):
        return {"cdek_number": number, "tracking_url": HOST, "status": "fixture", "status_date": "2026-01-01",
                "city": "fixture", "delivery_point": None, "address": "private fixture", "history": [{"internal": True}]}

    monkeypatch.setattr(clients.cdek, "get_order_tracking", tracking)
    result = await agent_service.execute(clients, "track_cdek", {"track_number": "fixture"}, clients.cdek.s)
    assert set(result) == {"cdek_number", "tracking_url", "status", "status_date", "city"}


async def test_llm_whitespace_uses_next_provider(env):
    api, ext, _, _ = env
    await provider(api, ("openai", "glm"))
    await api.patch(API + "/settings", json={"knowledge_base": "fixture"})
    ext.llm = [reply(" \n\t"), reply("fallback fixture")]
    result = await playground(api)
    assert result["provider_used"] == "glm" and result["reply"] == "fallback fixture"


async def test_disabled_card_with_positive_amount_is_not_in_stock(env, monkeypatch):
    _, _, clients, _ = env

    async def get(*args, **kwargs):
        return {**PRODUCT, "status": "D"}

    monkeypatch.setattr(clients.cscart, "_get", get)
    assert (await clients.cscart.get_product(7))["in_stock"] is False


async def test_crm_courier_reference_can_fail_independently(env, monkeypatch):
    _, ext, clients, _ = env
    ext.crm_delivery = {"code": "courier", "data": {"courierId": 8}}
    original = clients.retailcrm.reference

    async def reference(name):
        if name == "couriers":
            raise UpstreamError("RetailCRMClient", 503)
        return await original(name)

    monkeypatch.setattr(clients.retailcrm, "reference", reference)
    order, = await clients.retailcrm.find_orders(order_number="demo")
    assert order["status"] and order["items"] and order["courier"] is None


async def test_admin_roundtrip_and_checks(env):
    api, ext, _, _ = env
    rows = await provider(api, ("qwen", "glm"))
    assert rows[0]["api_key"] == "********"
    rows[1].update(enabled=False, priority=0)
    assert (await api.put(API + "/providers", json=rows[1:])).status_code == 200
    ext.llm = [reply("OK")]
    assert (await api.post(API + f"/providers/{rows[1]['id']}/test")).json()["ok"]
    assert len((await api.get(API + "/providers")).json()) == 1
    checks = (await api.post(API + "/settings/test-connections")).json()
    assert len(checks) == 4 and all(v["ok"] for v in checks.values())
    assert (await api.get(API + "/dashboard", headers={"authorization": ""})).status_code == 401
    assert (await api.post("/webhooks/jivo", json=event("CLIENT_MESSAGE"))).status_code == 401
    assert (await api.put(API + "/settings", json={"history_limit": 0})).status_code == 422
    assert (await api.put(API + "/settings", json={"bot_enabled": False})).status_code == 200
    await provider(api)
    ext.llm = [call("search_catalog", query="Образец"), reply("Образец в наличии")]
    assert (await playground(api))["reply"] == "Образец в наличии"


async def test_settings_stale_form_and_integration_host_change(env):
    api, _, _, _ = env
    initial = (await api.get(API + "/settings")).json()
    await api.patch(API + "/settings", json={"bot_enabled": False})
    legacy = {key: initial[key] for key in (
        "bot_enabled", "jivo_endpoint_url", "cscart_url", "retailcrm_url", "cdek_url", "escalation_enabled",
    )}
    assert (await api.put(API + "/settings", json=legacy)).status_code == 409
    result = await api.patch(API + "/settings", json={"cscart_url": "https://new-shop.invalid",
        "cscart_api_key": "****masked", "retailcrm_api_key": "****another"})
    assert result.status_code == 200
    assert result.json()["cscart_api_key"] == "" and result.json()["retailcrm_api_key"] == "********"
    result = await api.patch(API + "/settings", json={"retailcrm_url": "https://new-crm.invalid",
        "retailcrm_api_key": token_urlsafe()})
    assert result.status_code == 200 and result.json()["retailcrm_api_key"] == "********"
    assert result.json()["bot_enabled"] is False


async def test_production_closed_and_retention(tmp_path):
    from datetime import timedelta
    from backend.app.models import now

    app = create_app(Config(_env_file=None, database_path=tmp_path / "prod.db", admin_api_token=""))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=HOST) as api:
            assert (await api.get(API + "/providers")).status_code == 401
        async with app.state.db.session() as db:
            assert await db.scalar(text("pragma journal_mode")) == "wal"
            assert await db.scalar(text("pragma busy_timeout")) == 30000
            db.add_all([SystemLog(event="old", level="info", created_at=now()-timedelta(days=31)) for _ in range(505)])
            db.add(SystemLog(event="new", level="info"))
            await db.commit()
        await app.state.db.rotate(30)
        async with app.state.db.session() as db:
            assert list(await db.scalars(select(SystemLog.event))) == ["new"]


async def test_settings_read_write_and_token_conflict(env):
    api, _, clients, app = env
    current = (await api.get(API + "/settings")).json()
    assert (await api.put(API + "/settings", json=current)).json() == current
    async with app.state.db.session() as db:
        assert (await db.get(Settings, 1)).jivo_bot_token == clients.jivo.s.jivo_bot_token
    token = app.state.config.jivo_webhook_token.get_secret_value()
    assert (await api.post("/webhooks/jivo/" + token, params={"token": "wrong"}, json={})).status_code == 401


async def test_invalid_completion_fails_over(env):
    api, ext, _, _ = env
    await provider(api, ("openai_compatible", "qwen"))
    malformed = call("track_cdek", track_number="test-track")
    malformed["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = "?"
    ext.llm = [malformed, call("track_cdek", track_number="test-track"), reply("В пути")]
    result = await playground(api)
    assert result["tool_calls"][0]["result"]["status"] == "В пути"
    assert result["reply"] == "В пути"


@pytest.mark.parametrize("kind", ["openai", "anthropic"])
async def test_provider_retries_same_model_without_temperature(env, kind):
    api, ext, _, _ = env
    rows = await provider(api, (kind, "glm"))
    success = {"content": [{"type": "text", "text": "OK"}]} if kind == "anthropic" else reply("OK")
    ext.llm = [httpx.Response(400, json={"error": {"message": "Unsupported parameter: temperature"}}), success]
    assert (await api.post(API + f"/providers/{rows[0]['id']}/test")).json() == {"ok": True}
    first, second = ext.requests
    body = json.loads(first.content)
    assert body.pop("temperature") == 0
    assert json.loads(second.content) == body
    assert first.url == second.url
    auth_header = "x-api-key" if kind == "anthropic" else "authorization"
    assert first.headers[auth_header] == second.headers[auth_header]


async def test_iteration_limit_and_escalation_switch(env):
    api, ext, _, _ = env
    await provider(api)
    await api.put(API + "/settings", json={"escalation_enabled": False})
    ext.llm = [call("search_catalog", query="Образец") for _ in range(5)]
    result = await playground(api)
    assert len(result["tool_calls"]) == 6 and result["status"] == "active"
    assert result["tool_calls"][-1]["result"] == {"transferred": False}
    assert not ext.llm and not ext.sent


async def test_fast_ack_and_ordered_background_delivery(env):
    api, ext, _, app = env
    await provider(api)
    ext.waiting, ext.release = asyncio.Event(), asyncio.Event()
    ext.llm = [call("search_catalog", query="Образец"), reply("Первый ответ"),
               call("search_catalog", query="Образец"), reply("Второй ответ")]
    url = "/webhooks/jivo/" + app.state.config.jivo_webhook_token.get_secret_value()
    first = event("CLIENT_MESSAGE")
    first["message"]["id"] = "first"
    async with asyncio.timeout(2):
        response = await api.post(url, json=first)
    assert response.status_code == 200 and response.json() == {"ok": True}
    await asyncio.wait_for(ext.waiting.wait(), 3)
    assert app.state.background_tasks and not ext.sent
    first["id"] = "retry"
    await api.post(url, json=first)
    second = event("CLIENT_MESSAGE")
    second["message"]["id"] = "second"
    await api.post(url, json=second)
    assert len(app.state.chat_locks) == 1
    ext.release.set()
    await wait_until(lambda: len(ext.sent) == 2)
    assert [m["message"]["text"] for m in ext.sent] == ["Первый ответ", "Второй ответ"]
    await wait_until(lambda: not app.state.background_tasks)


async def test_jivo_debounce_groups_quick_messages(env):
    api, ext, _, app = env
    await provider(api)
    app.state.config.jivo_debounce_seconds = 0.25
    ext.llm = [call("transfer_to_operator", reason="Доставка")]
    url = "/webhooks/jivo/" + app.state.config.jivo_webhook_token.get_secret_value()
    for mid, text_value in [("question", "Можно добавить доставку?"), ("order", "Номер заказа demo")]:
        payload = event("CLIENT_MESSAGE", mid)
        payload["message"]["text"] = text_value
        assert (await api.post(url, json=payload)).status_code == 200
        assert not ext.requests
    await wait_until(lambda: len(ext.sent) == 2 and not app.state.background_tasks)
    llm_requests = [req for req in ext.requests if req.url.path.endswith("/chat/completions")]
    assert len(llm_requests) == 1
    assert json.loads(llm_requests[0].content)["messages"][-1]["content"] == (
        "Можно добавить доставку?\nНомер заказа demo")
    chat = (await api.get(API + "/conversations?source=jivo")).json()[0]
    messages = (await api.get(API + f"/conversations/{chat['id']}")).json()["messages"]
    assert [m["role"] for m in messages] == ["user", "user", "assistant"]
    assert messages[-1]["reply_to"] == messages[1]["id"]


async def test_jivo_memory_loads_only_recent_history_for_same_client(env):
    api, ext, _, app = env
    await provider(api)
    async with app.state.db.session() as db:
        for index, (client, offset, contents) in enumerate([
                ("client", 10, ["Старейшая реплика", "Реплика 2", "Реплика 3", "Реплика 4", "Капли Барс"]),
                ("client", 130, ["За пределами двух часов"]),
                ("another", 5, ["Сообщение другого клиента"]),
        ]):
            at = now() - timedelta(minutes=offset)
            chat = Conversation(source="jivo", jivo_chat_id=f"history-{index}", client_id=client, created_at=at, status="closed")
            db.add(chat)
            await db.flush()
            db.add_all(Message(conversation_id=chat.id, role="user", content=body, created_at=at) for body in contents)
        await db.commit()
    ext.llm = [call("transfer_to_operator", reason="Нужен оператор")]
    payload = event("CLIENT_MESSAGE")
    payload["message"]["text"] = "Можно заказать семь пачек?"
    url = "/webhooks/jivo/" + app.state.config.jivo_webhook_token.get_secret_value()
    assert (await api.post(url, json=payload)).status_code == 200
    await wait_until(lambda: len(ext.sent) == 2 and not app.state.background_tasks)
    body = json.loads(ext.requests[0].content)
    system = body["messages"][0]["content"]
    assert "Предыдущий недавний диалог этого клиента" in system
    assert "Капли Барс" in system and "Реплика 2" in system
    assert all(x not in system for x in ("Сообщение другого клиента", "За пределами двух часов", "Старейшая реплика"))


async def test_jivo_start_when_paused_invites_operator(env):
    api, ext, _, app = env
    await api.put(API + "/settings", json={"bot_enabled": False})
    app.state.config.jivo_debounce_seconds = 2.5
    payload = event("CLIENT_MESSAGE")
    payload["message"]["text"] = "/start abc123"
    url = "/webhooks/jivo/" + app.state.config.jivo_webhook_token.get_secret_value()
    assert (await api.post(url, json=payload)).status_code == 200
    await wait_until(lambda: len(ext.sent) == 1 and not app.state.background_tasks)
    assert [item["event"] for item in ext.sent] == ["INVITE_AGENT"]
    assert all(req.url.path.startswith("/bot/") for req in ext.requests)


async def test_knowledge_base_saved_audited_and_passed_to_agent(env):
    api, ext, _, _ = env
    await provider(api)
    faq = "Самовывоз доступен с 10:00 до 19:00."
    assert (await api.put(API + "/settings", json={"knowledge_base": faq})).json()["knowledge_base"] == faq
    assert (await api.get(API + "/settings")).json()["knowledge_base"] == faq
    logs = (await api.get(API + "/logs?event=settings.updated")).json()
    assert logs[0]["details"] == {"fields": ["knowledge_base"]}
    ext.llm = [reply(faq)]
    response = await playground(api, "Когда открыт самовывоз?")
    assert response["reply"] == faq and not response["tool_calls"]
    assert faq in json.loads(ext.requests[-1].content)["messages"][0]["content"]


async def test_settings_migration_preserves_paused_bot(env):
    api, _, _, app = env
    await api.put(API + "/settings", json={"bot_enabled": False})
    async with app.state.db.engine.begin() as conn:
        await conn.exec_driver_sql("ALTER TABLE settings DROP COLUMN knowledge_base")
        await conn.exec_driver_sql("ALTER TABLE settings DROP COLUMN ignored_message_patterns")
        await conn.exec_driver_sql("ALTER TABLE settings DROP COLUMN max_bot_replies_per_session")
    await app.state.db.initialize()
    settings = (await api.get(API + "/settings")).json()
    assert settings["knowledge_base"] == "" and settings["bot_enabled"] is False
    assert settings["ignored_message_patterns"] == [] and settings["max_bot_replies_per_session"] == 5


async def test_truncated_reply_falls_back_without_sending_partial_text(env):
    api, ext, _, _ = env
    await provider(api, ("anthropic", "openai"))
    ext.llm = [
        {"content": [{"type": "tool_use", "id": "catalog", "name": "search_catalog", "input": {"query": "Образец"}}]},
        {"content": [{"type": "text", "text": "Незаконченный ответ"}], "stop_reason": "max_tokens"},
        reply("Образец есть в наличии."),
    ]
    result = await playground(api)
    assert result["provider_used"] == "openai" and result["reply"] == "Образец есть в наличии."


async def test_tool_calls_run_in_parallel_and_keep_order(env, monkeypatch):
    api, ext, _, _ = env
    await provider(api)
    names = ["get_product_instruction", "find_product_analogs"]
    batch = [call(name, product_id=7)["choices"][0]["message"]["tool_calls"][0] for name in names]
    ext.llm = [{"choices": [{"message": {"tool_calls": batch}}]}, reply("Инструкция из карточки")]
    second_finished = asyncio.Event()
    completion_order = []

    async def execute(clients, name, args, settings):
        assert args == {"product_id": 7}
        if name == names[1]:
            completion_order.append(name)
            second_finished.set()
            raise RuntimeError("Simulated tool failure")
        await asyncio.wait_for(second_finished.wait(), timeout=2)
        completion_order.append(name)
        return {"instruction": "Инструкция из карточки"}

    monkeypatch.setattr(agent_service, "execute", execute)
    result = await playground(api)
    assert result["reply"] == "Инструкция из карточки"
    assert completion_order == names[::-1]
    assert [item["name"] for item in result["tool_calls"]] == names
    tool_messages = json.loads(ext.requests[-1].content)["messages"][-2:]
    assert [item["tool_call_id"] for item in tool_messages] == names
    assert [json.loads(item["content"]) for item in tool_messages] == [
        {"instruction": "Инструкция из карточки"},
        {"error": "tool_unavailable_or_invalid_arguments"},
    ]


async def test_default_provider_model_presets(env):
    api, _, _, _ = env
    rows = (await api.get(API + "/providers")).json()
    assert {row["provider_type"]: row["model"] for row in rows} == {
        "openai": "gpt-6-luna", "anthropic": "claude-haiku-5-5", "glm": "glm-5.3-flash",
        "deepseek": "deepseek-flash", "qwen": "qwen3.7-flash",
    }
    assert all(not row["enabled"] for row in rows)


def test_sanitize_chat_text():
    text = "### **Наличие**\n* __20 таблеток__ за `120 ₽`\n[Карточка](https://shop.invalid/a_(20))"
    cleaned = "Наличие\n20 таблеток за 120 ₽\nКарточка (https://shop.invalid/a_(20))"
    assert sanitize_chat_text(text) == cleaned
    assert sanitize_chat_text(cleaned) == cleaned
    assert sanitize_chat_text("[https://shop.invalid/a](https://shop.invalid/a)") == "https://shop.invalid/a"
    url = "https://shop.invalid/a__b__c"
    assert sanitize_chat_text(f"**Товар**\n\n\n{url}\n`{url}`") == f"Товар\n\n{url}\n{url}"


START_PATTERN = r"^/start(?: [0-9a-fA-F]{64}| )?$"


@pytest.mark.parametrize("enabled", [True, False])
async def test_jivo_ignores_configured_auto_messages(env, enabled):
    api, ext, _, app = env
    await provider(api)
    assert (await api.put(API + "/settings", json={
        "bot_enabled": enabled, "ignored_message_patterns": [START_PATTERN],
    })).status_code == 200
    token = app.state.config.jivo_webhook_token.get_secret_value()
    for index, message in enumerate(("/start", "/start ", "/start " + "aB" * 32)):
        payload = event("CLIENT_MESSAGE", f"ignored-{index}")
        payload["message"]["text"] = message
        response = await api.post("/jivo/webhook", params={"secret": token}, json=payload)
        assert response.status_code == 200 and response.json() == {"ok": True}
    assert (await api.get(API + "/conversations")).json() == []
    assert not ext.requests and not ext.sent
    logs = (await api.get(API + "/logs", params={"event": "jivo.ignored_auto_message"})).json()
    assert len(logs) == 3 and all(log["level"] == "info" and log["details"] == {} for log in logs)


async def test_jivo_processes_customer_question_after_start(env):
    api, ext, _, app = env
    await provider(api)
    assert (await api.put(API + "/settings", json={"knowledge_base": "Тестовые условия магазина."})).status_code == 200
    async with app.state.db.session() as db:
        settings = await db.get(Settings, 1)
        settings.ignored_message_patterns = ["(", START_PATTERN]
        await db.commit()
    ext.llm = [reply("Уточню цену.")]
    token = app.state.config.jivo_webhook_token.get_secret_value()
    payload = event("CLIENT_MESSAGE")
    payload["message"]["text"] = "/start подскажите цену Апоквела"
    assert (await api.post("/jivo/webhook", params={"secret": token}, json=payload)).status_code == 200
    await wait_until(lambda: ext.sent and not app.state.background_tasks)
    body = json.loads(ext.requests[0].content)
    assert body["messages"][-1]["content"] == payload["message"]["text"]
    assert [(m["event"], m["message"]["text"]) for m in ext.sent] == [("BOT_MESSAGE", "Уточню цену.")]


async def test_playground_cleanup_preserves_jivo(env):
    api, ext, _, app = env
    await api.put(API + "/settings", json={"bot_enabled": False})
    token = app.state.config.jivo_webhook_token.get_secret_value()
    assert (await api.post("/jivo/webhook", params={"secret": token}, json=event("CLIENT_MESSAGE"))).status_code == 200
    await wait_until(lambda: len(ext.sent) == 1 and not app.state.background_tasks)
    jivo = (await api.get(API + "/conversations", params={"source": "jivo"})).json()[0]
    result = await playground(api)
    assert (await api.delete(API + "/playground/conversations", headers={"Authorization": ""})).status_code == 401
    assert (await api.delete(API + "/playground/conversations")).json() == {"deleted": 1}
    assert (await api.get(API + f"/conversations/{result['conversation_id']}")).status_code == 404
    retained = (await api.get(API + f"/conversations/{jivo['id']}")).json()
    assert [message["role"] for message in retained["messages"]] == ["user"] and retained["status"] == "escalated"
    assert (await api.delete(API + "/playground/conversations")).json() == {"deleted": 0}


@pytest.mark.parametrize("limit", [0, 2, 5])
async def test_playground_session_reply_limit(env, limit):
    api, ext, _, _ = env
    await provider(api)
    settings = await api.put(API + "/settings", json={
        "bot_enabled": False, "max_bot_replies_per_session": limit, "knowledge_base": "Условия магазина.",
        "history_limit": 1,
    })
    assert settings.json()["max_bot_replies_per_session"] == limit
    count = limit or 6
    ext.llm = [reply("Ответ")] * count
    for _ in range(count):
        result = (await api.post(API + "/playground/chat", json={"message": "Вопрос", "session_id": "one"})).json()
        assert result["reply"] == "Ответ" and result["status"] == "active"
    if limit:
        result = (await api.post(API + "/playground/chat", json={"message": "Вопрос", "session_id": "one"})).json()
        assert result["reply"] == REPLY_LIMIT_MESSAGE and result["status"] == "escalated"
        assert result["model_used"] is None
        assert result["tool_calls"] == [{"name": "transfer_to_operator",
                                         "arguments": {"reason": "reply_limit_reached"},
                                         "result": {"transferred": True}}]
    assert len(ext.requests) == count
    ext.llm = [reply("Новая сессия")]
    assert (await playground(api))["reply"] == "Новая сессия"


@pytest.mark.parametrize("escalation", [True, False])
async def test_jivo_session_reply_limit_respects_escalation_setting(env, escalation):
    api, ext, _, app = env
    await provider(api)
    await api.put(API + "/settings", json={
        "max_bot_replies_per_session": 2, "knowledge_base": "Условия магазина.", "escalation_enabled": escalation,
    })
    ext.llm = [reply("Ответ")] * 2
    token = app.state.config.jivo_webhook_token.get_secret_value()
    for index, expected in enumerate((1, 2, 4 if escalation else 3)):
        response = await api.post("/jivo/webhook", params={"secret": token}, json=event("CLIENT_MESSAGE", str(index)))
        assert response.status_code == 200
        await wait_until(lambda: len(ext.sent) == expected and not app.state.background_tasks)
    events = ["BOT_MESSAGE"] * 3
    if escalation:
        events.append("INVITE_AGENT")
    assert [item["event"] for item in ext.sent] == events
    assert ext.sent[2]["message"]["text"] == (REPLY_LIMIT_MESSAGE if escalation else REPLY_LIMIT_NO_HANDOFF_MESSAGE)
    assert sum(req.url.path.endswith("/chat/completions") for req in ext.requests) == 2
    chat = (await api.get(API + "/conversations")).json()[0]
    assert chat["status"] == ("escalated" if escalation else "active")
    assert chat["handed_off"] is escalation
    messages = (await api.get(API + f"/conversations/{chat['id']}")).json()["messages"]
    assert messages[-1]["escalated"] is escalation
    assert messages[-1]["tool_calls_json"] == [{
        "name": "transfer_to_operator", "arguments": {"reason": "reply_limit_reached"},
        "result": {"transferred": escalation},
    }]


@pytest.mark.parametrize("patterns", [
    ["a"] * 51, [""], ["a" * 501], ["(a+)+$"], ["(?:a*){2,}$"], ["(?:a{1,3})+$"],
])
async def test_ignored_message_pattern_limits_return_422(env, patterns):
    api, _, _, _ = env
    response = await api.put(API + "/settings", json={"ignored_message_patterns": patterns})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][:2] == ["body", "ignored_message_patterns"]
    assert (await api.get(API + "/settings")).json()["ignored_message_patterns"] == []


async def test_ignored_message_pattern_boundaries_are_accepted(env):
    api, _, _, _ = env
    patterns = ["a" * 500, " ", START_PATTERN] + ["a"] * 47
    response = await api.put(API + "/settings", json={"ignored_message_patterns": patterns})
    assert response.status_code == 200 and response.json()["ignored_message_patterns"] == patterns


def test_ignores_message_bounds_matching_for_legacy_settings():
    assert ignores_message(["a+"], "a" * 1000)
    assert not ignores_message(["a+"], "a" * 1001)
    assert not ignores_message(["(a+)+$"], "a" * 10)
    assert not ignores_message(["a" * 501], "a" * 501)
    assert not ignores_message(["b"] * 50 + ["a"], "a")


async def test_reply_controls_validate_and_audit(env):
    api, _, _, _ = env
    defaults = (await api.get(API + "/settings")).json()
    assert defaults["max_bot_replies_per_session"] == 5 and defaults["ignored_message_patterns"] == []
    for body in ({"ignored_message_patterns": ["("]}, {"max_bot_replies_per_session": -1},
                 {"max_bot_replies_per_session": 51}):
        assert (await api.put(API + "/settings", json=body)).status_code == 422
    changes = {"ignored_message_patterns": ["/start "], "max_bot_replies_per_session": 2}
    saved = (await api.put(API + "/settings", json=changes)).json()
    assert {key: saved[key] for key in changes} == changes
    log = (await api.get(API + "/logs", params={"event": "settings.updated"})).json()[0]
    assert set(log["details"]["fields"]) == changes.keys()


async def test_empty_catalog_can_answer_without_knowledge_base(env, monkeypatch):
    api, ext, clients, _ = env
    await provider(api)

    async def no_products(query):
        return []

    monkeypatch.setattr(clients.cscart, "search_products", no_products)
    ext.llm = [call("search_catalog", query="Образец 5"), call("search_catalog", query="Образец"),
               reply("Этого товара сейчас нет в каталоге. Могу связать вас с оператором.")]
    result = await playground(api, "Есть Образец 5 мг?")
    assert result["reply"] == "Этого товара сейчас нет в каталоге. Могу связать вас с оператором."
    assert result["status"] == "active" and len(result["tool_calls"]) == 2


@pytest.mark.parametrize("model", ["gpt-6-luna", "gpt-6.1-terra"])
async def test_gpt6_tool_cycle(env, model):
    api, ext, _, _ = env
    rows = await provider(api)
    rows[0]["model"] = model
    assert (await api.put(API + "/providers", json=rows)).status_code == 200
    reasoning = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "opaque"}
    function = {"type": "function_call", "id": "fc_1", "call_id": "call_1",
                "name": "search_catalog", "arguments": '{"query":"Образец"}'}
    text = "### **Образец**\n[Карточка](https://shop.invalid/a)"
    if model == "gpt-6-luna":
        ext.llm = [call("search_catalog", query="Образец"), reply(text)]
    else:
        ext.llm = [{"output": [reasoning, function]},
                   {"output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}]
    result = await playground(api)
    assert result["reply"] == "Образец\nКарточка (https://shop.invalid/a)"
    assert result["model_used"] == model and result["tool_calls"][0]["name"] == "search_catalog"
    first, last = ext.requests[0], ext.requests[-1]
    bodies = [json.loads(req.content) for req in (first, last)]
    assert all("temperature" not in body and "max_tokens" not in body and body["store"] is False for body in bodies)
    if model == "gpt-6-luna":
        assert first.url.path.endswith("/chat/completions")
        assert bodies[0]["reasoning_effort"] == "none" and bodies[0]["max_completion_tokens"] == 100
        assert bodies[1]["messages"][-1]["tool_call_id"] == "search_catalog"
        assert "_responses" not in bodies[1]["messages"][-2]
    else:
        assert first.url.path.endswith("/responses")
        assert bodies[0]["tools"][0]["strict"] is False and bodies[0]["max_output_tokens"] == 100
        assert bodies[1]["input"][-3:-1] == [reasoning, function]
        assert bodies[1]["input"][-1]["call_id"] == "call_1"


@pytest.mark.parametrize("model", ["claude-haiku-5-5", "claude-sonnet-5-5"])
async def test_claude_55_omits_temperature(env, model):
    api, ext, _, _ = env
    rows = await provider(api, ("anthropic",))
    rows[0]["model"] = model
    assert (await api.put(API + "/providers", json=rows)).status_code == 200
    ext.llm = [{"content": [{"type": "text", "text": "OK"}]}]
    assert (await api.post(API + f"/providers/{rows[0]['id']}/test")).json() == {"ok": True}
    assert len(ext.requests) == 1 and "temperature" not in json.loads(ext.requests[0].content)


async def test_provider_model_catalog(env):
    api, ext, _, _ = env
    rows = await provider(api, ("anthropic", "glm", "openai_compatible"))
    for row in rows:
        row["base_url"] = HOST
    assert (await api.put(API + "/providers", json=rows)).status_code == 200
    ext.llm = [{"data": [{"id": "z"}], "has_more": True, "last_id": "z"},
               {"data": [{"id": "a"}, {"id": "z"}]}, {"data": [{"id": "glm-5.3-flash"}]}, 403]
    catalog = API + "/providers/{}/models"
    assert (await api.get(catalog.format(rows[0]["id"]))).json() == ["a", "z"]
    first, second = ext.requests
    assert first.method == "GET" and first.url.path == "/v1/models"
    assert "x-api-key" in first.headers and "anthropic-version" in first.headers
    assert second.url.params["after_id"] == "z"
    assert (await api.get(catalog.format(rows[1]["id"]))).json() == ["glm-5.3-flash"]
    assert ext.requests[-1].url.path == "/api/paas/v4/models" and "authorization" in ext.requests[-1].headers
    assert (await api.get(catalog.format(rows[2]["id"]))).status_code == 424
    assert (await api.get(catalog.format(999))).status_code == 404


async def test_production_surface_and_utc(env):
    api, _, _, _ = env
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert (await api.get(path)).status_code == 404
    health = await api.get("/health", headers={"Origin": "http://localhost:5173"})
    assert health.json() == {"ok": True} and "access-control-allow-origin" not in health.headers
    assert (await api.get(API + "/logs")).json()[0]["created_at"].endswith(("+00:00", "Z"))
