import re
from datetime import datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo

from .base import Client, UpstreamError, values
from .cdek import tracking_url


DELIVERY_TYPES = {
    "self-delivery": ("self_delivery", "Самовывоз"),
    "pickup": ("self_delivery", "Самовывоз"),
    "sdek": ("cdek", "СДЭК"),
    "cdek": ("cdek", "СДЭК"),
    "russian-post": ("russian_post", "Почта России"),
    "pochta": ("russian_post", "Почта России"),
    "post": ("russian_post", "Почта России"),
    "courier": ("courier", "Курьерская доставка"),
}
DELIVERY_NAMES = (
    (r"\b(?:сдэк|cdek|sdek)\b", "cdek"),
    (r"\bсамовывоз\w*\b", "self-delivery"),
    (r"\bпочта\b", "russian-post"),
    (r"\bкурьер\w*\b", "courier"),
)


def classify_delivery(method, delivery, reference, data):
    codes = (delivery.get("integrationCode"), reference.get("integrationCode"), data.get("deliveryService"), method)
    known = [DELIVERY_TYPES[code] for raw in codes if (code := str(raw).strip().casefold()) in DELIVERY_TYPES]
    if DELIVERY_TYPES["cdek"] in known:
        return DELIVERY_TYPES["cdek"]
    name = reference.get("name") or delivery.get("name") or "Способ доставки не указан"
    normalized = " ".join(name.casefold().split())
    for pattern, code in DELIVERY_NAMES:
        if re.search(pattern, normalized):
            return DELIVERY_TYPES[code]
    return known[0] if known else ("other", name)


def normalize_phone(value):
    digits = re.sub(r"\D", "", value or "")
    if len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    if len(digits) == 10:
        digits = "7" + digits
    return digits


def primary_courier_phone(person):
    phones = person.get("phones") or []
    if isinstance(phones, str):
        phones = [phones]
    for value in (person.get("phone"), *values(phones)):
        if isinstance(value, dict):
            value = value.get("number") or value.get("phone")
        first = re.split(r"[,;/|?\r\n]|\bи\b", value or "", maxsplit=1, flags=re.IGNORECASE)[0].strip()
        if first:
            if len(normalize_phone(first)) > 11:
                number = re.match(r"\+?\(?\d(?:[\s().-]*\d){10}\)?", first)
                return number.group() if number else None
            return first
    return None


class RetailCRMClient(Client):
    def __init__(self, http, settings, app_timezone="Europe/Moscow"):
        super().__init__(http, settings)
        self.timezone = ZoneInfo(app_timezone)

    async def _get(self, path, params=None):
        response = await self.request("GET", self.s.retailcrm_url.rstrip("/") + "/api/v5/" + path,
                                      headers={"X-API-KEY": self.s.retailcrm_api_key}, params=params)
        return response.json()

    async def reference(self, name):
        async def fetch():
            key = "deliveryTypes" if name == "delivery-types" else name
            payload = await self._get("reference/" + name)
            return payload[key] if key in payload else payload[name]
        return await self.cached(name, fetch)

    async def check_connection(self):
        await self._get("reference/statuses")
        return True

    async def find_orders(self, order_number=None, phone=None, site=None, email: str | None = None):
        digits = normalize_phone(phone)
        email = email.strip().lower() if email and not order_number else ""
        if not order_number and not digits and not email:
            return []
        params = {"limit": 20}
        if order_number:
            params["filter[numbers][]"] = order_number
        if digits:
            params["filter[customer]"] = digits
        if email:
            params["filter[email]"] = email
        if site:
            params["filter[sites][]"] = site
        payload = await self._get("orders", params)
        orders = payload["orders"]
        contact_lookup = not order_number and (digits or email)
        if contact_lookup:
            page_count = (payload.get("pagination") or {}).get("totalPageCount", 1)
            for page in range(2, page_count + 1):
                orders.extend((await self._get("orders", {**params, "page": page}))["orders"])
        orders = [order for order in orders
                  if (not order_number or str(order.get("number")) == order_number)
                  and (not email or email in {(value or "").strip().lower() for value in
                                              (order.get("email"), (order.get("customer") or {}).get("email"))})
                  and (not digits or digits in {normalize_phone(part) for key in ("phone", "additionalPhone")
                                                for part in re.split(r"[,;/?|\n]+", order.get(key) or "")})]
        statuses = {status["code"]: status for status in values(await self.reference("statuses"))}
        if contact_lookup and orders:
            closed = {"complete", "cancel"}
            active = [order for order in orders if order.get("status") not in closed
                      and statuses.get(order.get("status"), {}).get("group") not in closed]
            orders = active or [max(orders, key=lambda order: (order.get("createdAt") or "", int(order.get("id") or 0)))]
        try:
            types = {item["code"]: item for item in values(await self.reference("delivery-types"))}
        except (UpstreamError, KeyError):
            types = {}
        today = datetime.now(self.timezone).date().isoformat()
        result = []
        for order in orders:
            delivery = order.get("delivery") or {}
            delivery_date = delivery.get("date") or None
            time = delivery.get("time") or {}
            start, end = time.get("from"), time.get("to")
            delivery_time = f"{start}–{end}" if start and end else time.get("custom") or start or end or None
            data = delivery.get("data") or {}
            method = delivery.get("code") or ""
            reference = types.get(method, {})
            category, kind = classify_delivery(method, delivery, reference, data)
            track = data.get("trackNumber") or data.get("track_number")
            link = None
            if track and category == "cdek":
                link = tracking_url(track)
            elif track and category == "russian_post":
                link = "https://www.pochta.ru/tracking#" + quote(str(track), safe="")
            status = statuses.get(order.get("status"), {}).get("name", order.get("status"))
            courier = None
            cid = data.get("courierId") or delivery.get("courierId")
            if cid and category == "courier":
                try:
                    couriers = await self.reference("couriers")
                except UpstreamError:
                    pass
                else:
                    person = next((c for c in values(couriers) if str(c.get("id")) == str(cid)), {})
                    if person:
                        full_name = (person.get("name") or "").split()
                        name = (person.get("firstName") or "").strip() or next(iter(full_name), None)
                        courier = {"name": name, "phone": primary_courier_phone(person)}
            items = [{"name": i.get("productName") or (i.get("offer") or {}).get("name"), "quantity": i.get("quantity")}
                     for i in order.get("items", [])]
            result.append({"id": order.get("id"), "number": order.get("number"), "status": status, "items": items, "delivery_method": method,
                           "delivery_type": kind, "delivery_category": category, "total": order.get("totalSumm"),
                           "delivery_date": delivery_date, "delivery_time": delivery_time, "is_delivery_today": delivery_date == today,
                           "city": (delivery.get("address") or {}).get("city") if category in {"cdek", "russian_post"} else None,
                           "courier": courier, "track_number": track if link else None, "tracking_url": link})
        return result
