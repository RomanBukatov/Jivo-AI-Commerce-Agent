from html.parser import HTMLParser

import httpx

from .base import Client, UpstreamError, values


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden = True

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = False

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def clean(value):
    parser = PlainText()
    parser.feed(str(value or ""))
    return " ".join(" ".join(parser.parts).split())


class CSCartClient(Client):
    async def _get(self, path, **params):
        url = httpx.URL(self.s.cscart_url.rstrip("/") + "/api/" + path)
        if params:
            url = url.copy_merge_params(params)
        auth = (self.s.cscart_email, self.s.cscart_api_key)
        redirects = (301, 302)
        for _ in range(4):
            response = await self.request("GET", str(url), auth=auth, follow_redirects=False, accept_statuses=redirects)
            if response.status_code not in redirects:
                return response.json()
            location = response.headers.get("location")
            if not location:
                break
            try:
                target = url.join(location)
            except (httpx.InvalidURL, ValueError):
                break
            if target.scheme != "https" or target.host != url.host or target.port != url.port or target.userinfo:
                break
            url = target
        raise UpstreamError(type(self).__name__, response.status_code)

    async def check_connection(self):
        await self._get("products/", items_per_page=1)
        return True

    def summary(self, p):
        pid = int(p["product_id"])
        return {"id": pid, "code": p.get("product_code"), "name": clean(p.get("product")),
                "price": p.get("price"), "amount": p.get("amount"), "status": p.get("status"),
                "url": p.get("url") or f"{self.s.cscart_url.rstrip('/')}/index.php?dispatch=products.view&product_id={pid}"}

    async def search_products(self, query: str, limit: int = 8):
        async def fetch():
            data = await self._get("products/", q=query, pname="Y", pcode_from_q="Y", status="A", items_per_page=limit)
            return [self.summary(p) for p in data["products"][:limit]]
        return await self.cached(("search", query, limit), fetch)

    async def get_product(self, product_id: int):
        async def fetch():
            p = await self._get(f"products/{product_id}")
            features = []
            for f in values(p.get("product_features")):
                selected = next((v.get("variant") for v in values(f.get("variants"))
                                 if str(v.get("variant_id")) == str(f.get("variant_id"))), None)
                features.append({"name": clean(f.get("description")), "value": clean(f.get("variant") or selected or f.get("value") or f.get("value_int")),
                                 "variant_id": f.get("variant_id")})
            composition = next((f["value"] for f in features if f["name"].lower() == "состав"), "")
            return {**self.summary(p), "description": clean(p.get("full_description")),
                    "instruction": clean(p.get("instruction") or p.get("full_description")),
                    "composition": clean(p.get("composition")) or composition, "product_features": features,
                    "categories": p.get("category_ids") or ([p["main_category"]] if p.get("main_category") else []),
                    "related_ids": p.get("related_product_ids") or []}
        return await self.cached(("card", product_id), fetch)

    async def get_product_analogs(self, product_id: int, limit: int = 5):
        card = await self.get_product(product_id)
        results = {}

        def add(item, basis):
            if item["id"] != product_id and item["status"] == "A" and float(item["amount"] or 0) > 0:
                results.setdefault(item["id"], {**item, "match_basis": basis})

        for pid in card["related_ids"][:limit]:
            add(await self.get_product(int(pid)), "related")
        filters = []
        for feature in card["product_features"]:
            if feature["name"].lower() in {"мнн", "действующее вещество", "активное вещество"} and feature["variant_id"]:
                filters.append(({"features_hash": str(feature["variant_id"])}, feature["name"]))
        if card["categories"]:
            filters.append(({"cid": card["categories"][0]}, "category"))
        for params, basis in filters:
            if len(results) >= limit:
                break
            data = await self._get("products/", **params, status="A", amount_from=1, items_per_page=limit + 1)
            for p in data["products"]:
                if "features_hash" in params:
                    if int(p["product_id"]) == product_id:
                        continue
                    candidate = await self.get_product(int(p["product_id"]))
                    if not any(str(f["variant_id"]) == params["features_hash"] for f in candidate["product_features"]):
                        continue
                add(self.summary(p), basis)
        return list(results.values())[:limit]
