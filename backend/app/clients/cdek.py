import asyncio
from time import monotonic

from .base import Client, UpstreamError


class CDEKClient(Client):
    def __init__(self, http, settings):
        super().__init__(http, settings)
        self.lock = asyncio.Lock()
        self.token = ""
        self.expires = 0

    async def _token(self):
        async with self.lock:
            if self.token and monotonic() < self.expires:
                return self.token
            response = await self.request("POST", self.s.cdek_url.rstrip("/") + "/oauth/token", data={
                "grant_type": "client_credentials", "client_id": self.s.cdek_client_id,
                "client_secret": self.s.cdek_client_secret})
            data = response.json()
            self.token = data["access_token"]
            self.expires = monotonic() + max(0, int(data["expires_in"]) - 60)
            return self.token

    async def check_connection(self):
        return bool(await self._token())

    async def _get(self, path, params):
        for attempt in range(2):
            token = await self._token()
            try:
                response = await self.request("GET", self.s.cdek_url.rstrip("/") + path,
                                              headers={"Authorization": "Bearer " + token}, params=params)
                return response.json()
            except UpstreamError as exc:
                if exc.status != 401 or attempt:
                    raise
                if self.token == token:
                    self.expires = 0

    async def get_order_tracking(self, cdek_number: str):
        payload = await self._get("/orders", {"cdek_number": cdek_number})
        order = payload.get("entity")
        if not order:
            return {}
        history = sorted(order.get("statuses") or [], key=lambda s: s.get("date_time", ""), reverse=True)
        location = order.get("to_location") or {}
        point = order.get("delivery_point")
        if point:
            points = await self._get("/deliverypoints", {"code": point})
            if points:
                location = points[0].get("location") or location
        return {"status": history[0].get("name") if history else None, "history": history,
                "delivery_point": point, "city": location.get("city"), "address": location.get("address"),
                "planned_delivery_date": order.get("planned_delivery_date") or order.get("planned_delivery_date_time") or order.get("delivery_date")}
