import re
from html.parser import HTMLParser
from itertools import takewhile
from urllib.parse import quote, urlsplit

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


SEARCH_WORD = re.compile(r"\d+(?:\.\d+)+|[^\W_]+(?:[-_/][^\W_]+)*")
SKU = re.compile(r"(?=[A-Za-z0-9_/-]*[0-9_/-])[A-Za-z0-9]+(?:[-_/][A-Za-z0-9]+)*")
SEARCH_NOISE = {"мг", "мл", "таб", "таблетки", "таблеток", "шт", "уп", "упаковка"}
QUERY_STOP_WORDS = SEARCH_NOISE | set(
    "оригинал оригинальный оригинальная оригинальное оригинальные подделка подделки капли от для "
    "собак собаки кошек кошки клещей блох глистов купить наличие наличии цена упаковку пачка пачек "
    "подскажите есть ли можно пожалуйста здравствуйте".split()
)
FEATURE_BASES = {
    "мнн": "active_ingredient", "действующее вещество": "active_ingredient", "активное вещество": "active_ingredient",
    "состав": "composition", "назначение": "indication", "показания": "indication",
    "показания к применению": "indication",
}
ANALOG_PRIORITY = ("active_ingredient", "composition", "indication", "related", "category", "same_product_variant")


def search_words(text):
    return SEARCH_WORD.findall(re.sub(r"(?<=\d),(?=\d)", ".", text))


def available(product):
    try:
        return float(product.get("amount") or 0) > 0
    except (TypeError, ValueError):
        return False


def product_family(name):
    title = takewhile(lambda word: not word[0].isdigit(), search_words(name.casefold()))
    return tuple(word for word in title if word not in SEARCH_NOISE)[:2]


def related_ids(product):
    ids = []
    for key in ("similar_product_ids", "related_product_ids"):
        data = product.get(key)
        entries = re.split(r"[,\s]+", data) if isinstance(data, str) else values(data)
        for entry in entries:
            identifier = str(entry.get("product_id") if isinstance(entry, dict) else entry)
            if identifier.isdecimal() and int(identifier) > 0:
                ids.append(int(identifier))
    return list(dict.fromkeys(ids))


class CSCartClient(Client):
    async def get_order_shipments(self, order_number: str):
        for path in ("shipments/", "shipments"):
            try:
                payload = await self._get(path, order_id=order_number)
            except (UpstreamError, ValueError):
                continue
            rows = values(payload.get("shipments")) if isinstance(payload, dict) else []
            shipments = [row for row in rows if isinstance(row, dict)
                         and str(row.get("order_id", order_number)) == order_number
                         and (row.get("tracking_number") or row.get("shipment_id"))]
            if shipments:
                return shipments
            break
        try:
            order = await self._get("orders/" + quote(order_number, safe=""))
        except (UpstreamError, ValueError):
            return []
        ids = order.get("shipment_ids") if isinstance(order, dict) else None
        return [{"shipment_id": identifier} for identifier in ids if str(identifier).isdecimal()] if isinstance(ids, list) else []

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
        base = self.s.cscart_url.rstrip("/")
        slug = str(p.get("seo_name") or "").strip().strip("/")
        url = f"{base}/{quote(slug, safe='')}/" if slug and slug not in (".", "..") else (
            f"{base}/index.php?dispatch=products.view&product_id={pid}")
        if slug and p.get("url"):
            storefront_url = str(p["url"])
            target = urlsplit(storefront_url)
            if target.scheme == "https" and target.netloc == urlsplit(base).netloc and not target.query:
                url = storefront_url
        return {"id": pid, "code": p.get("product_code"), "name": clean(p.get("product")),
                "price": p.get("price"), "amount": p.get("amount"), "status": p.get("status"),
                "in_stock": p.get("status") == "A" and available(p), "url": url}

    async def search_products(self, query: str, limit: int = 8):
        sku = query.strip() if SKU.fullmatch(query.strip()) else None
        original = search_words(query.casefold())
        significant = [word for word in original if word not in QUERY_STOP_WORDS]
        if not significant or limit <= 0:
            return []
        reduced = " ".join(significant)
        numeric = {word for word in significant if word.replace(".", "").isdecimal()}
        keywords = sorted(dict.fromkeys(word for word in significant if word not in numeric), key=len, reverse=True)

        def product_words(product):
            return set(search_words((product["name"] + " " + str(product["code"] or "")).casefold()))

        def rank(product):
            matched = len(set(original) & product_words(product))
            return -matched, not product["in_stock"], str(product["code"] or "").casefold() != reduced

        async def fetch():
            common = {"status": "A", "get_frontend_urls": "Y", "items_per_page": max(50, limit)}

            async def lookup(**filters):
                data = await self._get("products/", **common, **filters)
                return [self.summary(p) for p in data["products"] if p.get("status") == "A"]

            if sku:
                products = await lookup(pcode=sku)
                exact = [p for p in products if str(p["code"] or "").casefold() == sku.casefold()]
                if exact:
                    return sorted(exact, key=rank)[:limit]

            text_filters = {"pname": "Y", "pkeywords": "Y", "pcode_from_q": "Y", "match": "all"}
            products = await lookup(q=reduced, **text_filters)
            products = [p for p in products if numeric <= product_words(p)]
            if products:
                return sorted(products, key=rank)[:limit]

            candidates = {}
            for keyword in (keywords or significant)[:4]:
                if keyword == reduced:
                    continue
                for product in await lookup(q=keyword, **text_filters):
                    if numeric | {keyword} <= product_words(product):
                        candidates[product["id"]] = product
            return sorted(candidates.values(), key=rank)[:limit]
        return await self.cached(("search", tuple(original), sku, limit), fetch)

    async def get_product(self, product_id: int):
        async def fetch():
            p = await self._get(f"products/{product_id}")
            if p.get("seo_name") and not p.get("url"):
                try:
                    data = await self._get("products/", pid=product_id, get_frontend_urls="Y", items_per_page=1)
                except UpstreamError:
                    data = {}
                row = next((item for item in data.get("products", []) if str(item.get("product_id")) == str(product_id)), {})
                p = {**p, "url": row.get("url")}
            features = []
            for f in values(p.get("product_features")):
                selected = next((v.get("variant") for v in values(f.get("variants"))
                                 if str(v.get("variant_id")) == str(f.get("variant_id"))), None)
                features.append({"name": clean(f.get("description")), "value": clean(f.get("variant") or selected or f.get("value") or f.get("value_int")),
                                 "variant_id": f.get("variant_id")})
            composition = next((f["value"] for f in features if FEATURE_BASES.get(f["name"].casefold())
                                in {"active_ingredient", "composition"} and f["value"]), "")
            description = clean(p.get("full_description"))
            return {**self.summary(p), "description": description,
                    "instruction": clean(p.get("instruction")),
                    "composition": clean(p.get("composition")) or composition, "product_features": features,
                    "categories": p.get("category_ids") or ([p["main_category"]] if p.get("main_category") else []),
                    "related_ids": related_ids(p)}
        return await self.cached(("card", product_id), fetch)

    async def get_product_analogs(self, product_id: int, limit: int = 5):
        card = await self.get_product(product_id)
        results = {}
        family = product_family(card["name"])

        def add(item, basis):
            if item["id"] == product_id or item["status"] != "A" or not available(item):
                return
            if family and product_family(item["name"]) == family:
                basis = "same_product_variant"
            results.setdefault(item["id"], {**self.summary_from_card(item), "match_basis": basis})

        def evidence(candidate, fallback):
            candidate_values = {(FEATURE_BASES.get(f["name"].casefold()), f["value"].casefold())
                                for f in candidate["product_features"] if f["value"]}
            for basis in ANALOG_PRIORITY[:3]:
                if any(match[0] == basis for match in feature_values & candidate_values):
                    return basis
            return fallback

        qualified = [(FEATURE_BASES.get(f["name"].casefold()), f) for f in card["product_features"]]
        feature_values = {(basis, feature["value"].casefold()) for basis, feature in qualified if basis and feature["value"]}
        for pid in card["related_ids"]:
            if len(results) >= limit:
                break
            if pid == product_id:
                continue
            try:
                candidate = await self.get_product(pid)
            except UpstreamError as exc:
                if exc.status != 404:
                    raise
                continue
            add(candidate, evidence(candidate, "related"))
        filters = [({"features_hash": str(f["variant_id"])}, basis) for basis, f in qualified if basis and f["variant_id"]]
        if card["categories"]:
            filters.append(({"cid": next(iter(values(card["categories"])))}, "category"))
        for params, basis in filters:
            data = await self._get("products/", **params, status="A", amount_from=1, get_frontend_urls="Y",
                                   items_per_page=max(25, limit + 1))
            for p in data["products"]:
                item = self.summary(p)
                if item["id"] == product_id or item["id"] in results or not available(item):
                    continue
                if "features_hash" in params:
                    candidate = await self.get_product(item["id"])
                    verified = evidence(candidate, None)
                    if not verified:
                        continue
                    add(item, verified)
                else:
                    add(item, basis)
        return sorted(results.values(), key=lambda p: ANALOG_PRIORITY.index(p["match_basis"]))[:limit]

    @staticmethod
    def summary_from_card(item):
        return {key: item[key] for key in ("id", "code", "name", "price", "amount", "status", "in_stock", "url")}
