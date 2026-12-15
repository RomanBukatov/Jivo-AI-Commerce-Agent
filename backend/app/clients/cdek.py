import asyncio
import logging
from time import monotonic
from urllib.parse import quote

from .base import Client, UpstreamError


logger = logging.getLogger("uvicorn.error.cdek")


def tracking_url(cdek_number):
    return "https://www.cdek.ru/ru/tracking?order_id=" + quote(str(cdek_number), safe="")


def latest_order(entity, *, im_number=None):
    rows = entity if isinstance(entity, list) else [entity]
    candidates = []
    for index, order in enumerate(rows):
        if not isinstance(order, dict) or not order:
            continue
        if im_number is not None and (not order.get("cdek_number") or
                (order.get("number") is not None and str(order["number"]) != im_number)):
            continue
        history = sorted((status for status in order.get("statuses") or [] if isinstance(status, dict)),
                         key=lambda status: status.get("date_time") or "", reverse=True)
        current = history[0] if history else {}
        code = str(current.get("code") or "").upper()
        name = str(current.get("name") or "").casefold()
        if code in {"CANCELLED", "CANCELED", "INVALID", "INVALID_ORDER"} or "отмен" in name:
            continue
        date = order.get("date_created") or current.get("date_time") or ""
        candidates.append((date, index, order, history))
    return max(candidates, default=(None, None, {}, []))[2:]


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
        im_number = params.get("im_number") if path == "/orders" else None
        for attempt in range(2):
            token = await self._token()
            try:
                response = await self.request("GET", self.s.cdek_url.rstrip("/") + path,
                                              headers={"Authorization": "Bearer " + token}, params=params,
                                              accept_statuses=(400, 404) if im_number is not None else ())
                try:
                    payload = response.json()
                except ValueError:
                    if response.status_code not in (400, 404):
                        raise
                    payload = {}
                if im_number is not None:
                    requests = (payload.get("requests") or []) if isinstance(payload, dict) else []
                    errors = [error.get("code") for item in requests if isinstance(item, dict)
                              for error in item.get("errors") or [] if isinstance(error, dict)]
                    logger.info("cdek.im_number_lookup im_number=%r http_status=%s error_codes=%s",
                                im_number, response.status_code, errors)
                    if response.status_code in (400, 404):
                        return {}
                return payload
            except UpstreamError as exc:
                if im_number is not None:
                    logger.warning("cdek.im_number_lookup im_number=%r http_status=%s error_codes=[]",
                                   im_number, exc.status)
                if exc.status != 401 or attempt:
                    raise
                if self.token == token:
                    self.expires = 0

    async def get_order_tracking(self, cdek_number: str):
        payload = await self._get("/orders", {"cdek_number": cdek_number})
        order, history = latest_order(payload.get("entity"))
        if not order:
            return {}
        number = str(order.get("cdek_number") or cdek_number)
        return {"cdek_number": number, "tracking_url": tracking_url(number),
                **await self._tracking_details(order, history)}

    async def get_order_by_im_number(self, im_number: str):
        if not im_number.strip():
            return {}
        try:
            payload = await self._get("/orders", {"im_number": im_number})
        except UpstreamError as exc:
            if exc.status in (400, 404):
                return {}
            raise
        order, history = latest_order(payload.get("entity"), im_number=im_number)
        cdek_number = order.get("cdek_number")
        if not cdek_number:
            return {}
        return {"cdek_number": str(cdek_number), "tracking_url": tracking_url(cdek_number),
                **await self._tracking_details(order, history)}

    async def _tracking_details(self, order, history):
        location = order.get("to_location") or {}
        point = order.get("delivery_point")
        if point:
            try:
                points = await self._get("/deliverypoints", {"code": point})
            except UpstreamError:
                points = []
            if points:
                location = {**location, **(points[0].get("location") or {})}
        current = history[0] if history else {}
        return {"status": current.get("name"), "status_date": current.get("date_time"), "history": history,
                "delivery_point": point, "city": location.get("city"),
                "planned_delivery_date": order.get("planned_delivery_date") or order.get("planned_delivery_date_time") or order.get("delivery_date")}
