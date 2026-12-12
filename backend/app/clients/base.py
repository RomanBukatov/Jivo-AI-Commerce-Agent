import asyncio
import logging
from time import monotonic

import httpx


class UpstreamError(Exception):
    def __init__(self, service, status=0):
        super().__init__(service)
        self.status = status


class Client:
    def __init__(self, http, settings):
        self.http = http
        self.s = settings
        self.cache = {}

    async def cached(self, key, fetch):
        cached = self.cache.get(key)
        if cached and cached[0] > monotonic():
            return cached[1]
        value = await fetch()
        if len(self.cache) >= 512:
            self.cache.pop(next(iter(self.cache)))
        self.cache[key] = monotonic() + 420, value
        return value

    async def request(self, method, url, *, accept_statuses=(), attempts=3, **kwargs):
        service = type(self).__name__
        if not url.startswith("https://"):
            raise UpstreamError(service)
        for attempt in range(attempts):
            start = monotonic()
            try:
                response = await self.http.request(method, url, **kwargs)
                status = response.status_code
            except httpx.RequestError:
                status = 0
            logging.getLogger(__name__).info("integration.request", extra={
                "service": service, "status": status, "attempt": attempt + 1,
                "latency_ms": round((monotonic() - start) * 1000),
            })
            if 200 <= status < 300 or status in accept_statuses:
                return response
            if attempt == attempts - 1 or (status and status != 429 and status < 500):
                raise UpstreamError(service, status)
            await asyncio.sleep(0.15 * 2 ** attempt)


def values(rows):
    return rows.values() if isinstance(rows, dict) else rows or []
