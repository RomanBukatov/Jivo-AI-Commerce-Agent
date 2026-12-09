import re
from urllib.parse import quote

from .base import Client, values
from .cdek import tracking_url


def normalize_phone(value):
    digits = re.sub(r"\D", "", value or "")
    if len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    if len(digits) == 10:
        digits = "7" + digits
    return digits


class RetailCRMClient(Client):
    async def _get(self, path, params=None):
        response = await self.request("GET", self.s.retailcrm_url.rstrip("/") + "/api/v5/" + path,
                                      headers={"X-API-KEY": self.s.retailcrm_api_key}, params=params)
        return response.json()

    async def reference(self, name):
        async def fetch():
            return (await self._get("reference/" + name))[name]
        return await self.cached(name, fetch)

    async def check_connection(self):
        await self._get("reference/statuses")
        return True

    async def find_orders(self, order_number=None, phone=None, site=None):
        digits = normalize_phone(phone)
        if not order_number and not digits:
            return []
        params = {"limit": 20}
        if order_number:
            params["filter[numbers][]"] = order_number
        if digits:
            params["filter[customer]"] = digits
        if site:
            params["filter[sites][]"] = site
        orders = (await self._get("orders", params))["orders"]
        statuses = await self.reference("statuses")
        result = []
        for order in orders:
            if order_number and str(order.get("number")) != order_number:
                continue
            if digits and digits not in {normalize_phone(order.get(k)) for k in ("phone", "additionalPhone")}:
                continue
            delivery = order.get("delivery") or {}
            data = delivery.get("data") or {}
            method = delivery.get("code") or ""
            carrier = " ".join(str(part or "") for part in (method, delivery.get("name"), delivery.get("integrationCode"),
                                                               data.get("deliveryService"))).casefold()
            track = data.get("trackNumber") or data.get("track_number")
            kind, link = "Курьер", None
            if any(x in carrier for x in ("сдэк", "cdek", "sdek")):
                kind = "СДЭК"
                if track:
                    link = tracking_url(track)
            elif any(x in carrier for x in ("почт", "post", "pochta")):
                kind = "Почта"
                if track:
                    link = "https://www.pochta.ru/tracking#" + quote(str(track), safe="")
            status = next((s.get("name") for s in values(statuses) if s.get("code") == order.get("status")), order.get("status"))
            courier = None
            cid = data.get("courierId") or delivery.get("courierId")
            if cid:
                couriers = await self.reference("couriers")
                person = next((c for c in values(couriers) if str(c.get("id")) == str(cid)), {})
                courier = {"name": person.get("name") or " ".join(filter(None, (person.get("firstName"), person.get("lastName")))),
                           "phone": person.get("phone")}
            items = [{"name": i.get("productName") or (i.get("offer") or {}).get("name"), "quantity": i.get("quantity")}
                     for i in order.get("items", [])]
            result.append({"id": order.get("id"), "number": order.get("number"), "status": status, "items": items, "delivery_method": method,
                           "delivery_type": kind, "city": (delivery.get("address") or {}).get("city"),
                           "courier": courier, "track_number": track, "tracking_url": link})
        return result
