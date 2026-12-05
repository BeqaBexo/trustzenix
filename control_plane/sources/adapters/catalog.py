"""A product catalogue reached over a plain JSON API, described entirely by configuration (ADR-0028 §A).

DummyJSON is the first such catalogue. The next one is a new database row, not new code. The row's
`config_json` says:
- which host to ask, the paths and the field names;
- which categories feed the industry;
- how a product becomes the journal's attributes.

The configuration is validated here (`CatalogConfig`) before it is used. When a company adds a catalogue
itself, the host must be a public domain name; `guard_public_host` refuses private and loopback addresses.

Only typed facts leave this module: numbers, codes and a capped title. Review texts, reviewer names and
e-mails are never read.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from control_plane.sources.domain import Offer, Query, SourceError, currency, to_minor
from control_plane.sources.http import SafeHttp
from control_plane.sources.ports import Provider
from control_plane.sources.text import clean

HOST = re.compile(r"^(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
PATH = re.compile(r"^/[A-Za-z0-9/_.{}-]{0,200}$")
KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,60}$")
PROVIDER = Provider(
    code="json_catalog",
    environments=("live",),
    docs_url="https://dummyjson.com/docs/products",
    test_environments=frozenset({"live"}),
    configurable=True,
)
FACTS = ("stock", "rating", "discount", "min_order", "reviews")  # numbers the analyst may weigh
POLICIES = ("warranty", "shipping", "returns", "availability")  # short policy texts (quarantined later)


class CatalogConfig(BaseModel):
    """What an operator or a company writes to connect a catalogue. Unknown keys are refused."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    host: str
    category_path: str = "/products/category/{category}"
    item_path: str = "/products/{id}"
    items_key: str = "products"
    limit_param: str = "limit"
    page_limit: int = Field(default=100, ge=1, le=200)
    currency: str = "USD"
    ref_prefix: str = Field(default="CAT", pattern=r"^[A-Z]{2,6}$")
    fields: dict[str, str] = Field(default_factory=dict)  # our name → the catalogue's key (dotted path)
    categories: dict[str, dict[str, Any]] = Field(min_length=1, max_length=30)  # slug → attribute overrides
    attrs: dict[str, str] = Field(min_length=1)  # journal field → our name (title, brand, price …)
    defaults: dict[str, Any] = Field(default_factory=dict)  # journal field → fixed value
    items: dict[str, dict[str, Any]] = Field(default_factory=dict, max_length=500)  # id → facts it lacks

    @field_validator("host")
    @classmethod
    def _host(cls, v: str) -> str:
        v = v.strip().lower()
        if not HOST.fullmatch(v):
            raise ValueError("host must be a public domain name")
        return v

    @field_validator("category_path", "item_path")
    @classmethod
    def _path(cls, v: str) -> str:
        if not PATH.fullmatch(v) or ".." in v or "//" in v:
            raise ValueError("bad path")
        return v

    @field_validator("fields", "attrs")
    @classmethod
    def _keys(cls, v: dict[str, str]) -> dict[str, str]:
        if not all(KEY.fullmatch(k) and KEY.fullmatch(x) for k, x in v.items()):
            raise ValueError("bad key")
        return v

    @field_validator("categories")
    @classmethod
    def _slugs(cls, v: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        if not all(re.fullmatch(r"[a-z0-9-]{1,40}", k) for k in v):
            raise ValueError("bad category")
        return v

    def key(self, name: str) -> str:
        return self.fields.get(name, name)


ROW_KEYS = frozenset({"auto_connect", "compare_currency"})  # read by the sources service, not here


def parse(config: dict[str, Any] | None) -> CatalogConfig:
    try:
        return CatalogConfig.model_validate({k: v for k, v in (config or {}).items() if k not in ROW_KEYS})
    except ValidationError as exc:
        raise SourceError("invalid_settings", "catalogue configuration") from exc


async def guard_public_host(host: str) -> None:
    """A company-entered host must resolve only to public addresses (no SSRF into our own network)."""
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise SourceError("unavailable", "host does not resolve") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise SourceError("blocked_host", host)


class JsonCatalog:
    def __init__(
        self,
        environment: str,
        settings: dict[str, str],
        transport: Any = None,
        config: dict[str, Any] | None = None,
    ) -> None:
        self.cfg = parse(config)
        self.http = SafeHttp(frozenset({self.cfg.host}), transport)
        self._cache: list[dict[str, Any]] | None = None

    def _url(self, path: str, **values: str) -> str:
        return f"https://{self.cfg.host}{path.format(**values)}"

    async def _category(self, slug: str) -> list[dict[str, Any]]:
        body = await self.http.request(
            "GET", self._url(self.cfg.category_path, category=slug),
            params={self.cfg.limit_param: self.cfg.page_limit},
        )  # fmt: skip
        items = _get(body, self.cfg.items_key) if isinstance(body, dict) else body
        if not isinstance(items, list):
            raise SourceError("bad_response", "no item list")
        return [i | {"__category": slug} for i in items if isinstance(i, dict)]

    async def _all(self) -> list[dict[str, Any]]:
        if self._cache is None:
            found: list[dict[str, Any]] = []
            for slug in self.cfg.categories:
                found += await self._category(slug)
            self._cache = found
        return self._cache

    async def search(self, query: Query) -> list[Offer]:
        words = _words(query)
        hits = []
        for item in await self._all():
            score = _relevance(item, words, self.cfg)
            if score is not None:
                hits.append((score, item))
        hits.sort(key=lambda h: -h[0])
        offers = (offer(item, self.cfg) for _, item in hits[: max(1, query.limit)])
        return [o for o in offers if o is not None]

    async def fetch(self, external_ref: str) -> Offer | None:
        ident = external_ref.removeprefix(f"{self.cfg.ref_prefix}-")
        if not ident.isdigit():
            return None
        try:
            item = await self.http.request("GET", self._url(self.cfg.item_path, id=ident))
        except SourceError as exc:
            if exc.code == "bad_request":  # 404: the product is gone
                return None
            raise
        if not isinstance(item, dict):
            return None
        slug = str(_get(item, self.cfg.key("category")) or "")
        if slug not in self.cfg.categories:
            return None
        return offer(item | {"__category": slug}, self.cfg)

    async def check(self) -> None:
        await self._category(next(iter(self.cfg.categories)))


def _get(item: Any, path: str) -> Any:
    for part in path.split("."):
        if not isinstance(item, dict):
            return None
        item = item.get(part)
    return item


def _words(query: Query) -> list[str]:
    raw = " ".join(x for x in (query.text, query.brand or "", query.make or "", *query.models) if x)
    return [w for w in re.split(r"[^a-z0-9]+", raw.lower()) if len(w) > 1]


def _relevance(item: dict[str, Any], words: list[str], cfg: CatalogConfig) -> int | None:
    """How many of the wanted words the product carries; None = none at all (an empty query takes all)."""
    if not words:
        return 0
    tags = _get(item, cfg.key("tags"))
    hay = " ".join(
        str(x or "")
        for x in (
            _get(item, cfg.key("title")),
            _get(item, cfg.key("brand")),
            item["__category"],
            " ".join(map(str, tags)) if isinstance(tags, list) else "",
        )
    ).lower()
    score = sum(1 for w in words if w in hay)
    return score or None


def offer(item: dict[str, Any], cfg: CatalogConfig) -> Offer | None:
    """One product → one offer in the journal's field keys; None when it cannot be bought."""
    ident, price = _get(item, cfg.key("id")), _get(item, cfg.key("price"))
    stock = _number(_get(item, cfg.key("stock")))
    if ident is None or price is None or (stock is not None and stock <= 0):
        return None
    try:
        price_minor = to_minor(price)
    except SourceError:
        return None
    if price_minor <= 0:
        return None
    named: dict[str, Any] = {
        "title": clean(_get(item, cfg.key("title"))),
        "brand": clean(_get(item, cfg.key("brand")), 60),
        "price": str(Decimal(str(price))),
        "category": item["__category"],
    }
    attrs = {field: named.get(source) for field, source in cfg.attrs.items()}
    attrs |= cfg.defaults | cfg.categories.get(item["__category"], {}) | cfg.items.get(str(ident), {})
    facts: dict[str, Any] = {
        k: str(v) if isinstance(v, Decimal) else v
        for k in FACTS
        if (v := _number(_get(item, cfg.key(k)))) is not None
    }
    if isinstance(reviews := _get(item, "reviews"), list) and "reviews" not in facts:
        facts["reviews"] = len(reviews)  # only the count; the review texts never leave this module
    policies = {k: clean(v, 80) for k in POLICIES if (v := _get(item, cfg.key(k)))}
    attrs["_facts"] = facts | {"policies": policies} if policies else facts
    return Offer(
        external_ref=f"{cfg.ref_prefix}-{ident}",
        title=named["title"],
        price_minor=price_minor,
        currency=currency(cfg.currency),
        attrs={k: v for k, v in attrs.items() if v not in ("", [], None, {})},
        url=None,
    )


def _number(value: Any) -> Decimal | int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    try:
        return Decimal(str(value))
    except ArithmeticError:
        return None
