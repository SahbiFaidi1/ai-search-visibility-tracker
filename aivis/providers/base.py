"""Provider interface. Every AI engine adapter implements `_query` (ask like a user would, with
web search when the engine supports it) and, if it can act as the analyst, `_complete`."""
from __future__ import annotations

import threading
import time
from abc import ABC, abstractmethod
from typing import Any, Optional

from ..config import ProviderConfig, RunConfig
from ..models import Answer, Citation


class ProviderError(Exception):
    """Raised for configuration problems (missing key, missing SDK, unsupported operation)."""


QueryResult = tuple[str, list[Citation], Optional[dict[str, Any]], dict[str, Any]]


class Provider(ABC):
    #: human-friendly engine label, e.g. "ChatGPT"
    label: str = "Provider"
    #: whether this adapter can turn web search on
    supports_web_search: bool = False
    #: "api" = model API with search; "ui" = answer captured from the consumer product / SERP
    surface: str = "api"
    #: whether `complete()` works, i.e. this provider can be the analyst
    can_judge: bool = True
    #: default model when config omits one
    default_model: Optional[str] = None
    #: the product people know this engine as; labels read "<product_name> (<model>)"
    product_name: Optional[str] = None
    #: how a call is paid for: "reported" (the API returns its cost), "estimated" (worked out from tokens and list
    #: prices), "plan" (the user's own subscription: no dollar cost, counts against its usage limits) or "free"
    billing: str = "free"
    #: python package required (for a friendly install hint)
    sdk_package: Optional[str] = None
    #: does the adapter need cfg.api_key to be set
    needs_api_key: bool = True

    def __init__(self, cfg: ProviderConfig, run: RunConfig):
        self.cfg = cfg
        self.run = run
        self.model = cfg.model or self.default_model or ""
        self.web_search = bool(cfg.web_search and self.supports_web_search)
        if cfg.label:
            self.label = cfg.label
        elif self.product_name and self.model:
            self.label = f"{self.product_name} ({self.model})"
        if self.needs_api_key and not cfg.api_key:
            raise ProviderError(
                f"Provider '{cfg.id}' ({cfg.type}) needs an API key. "
                f"Set {cfg.key_env_name or 'api_key_env'} in .env")

    # -- public API ---------------------------------------------------------
    def query(self, prompt: str, *, country: Optional[str] = None, language: Optional[str] = None) -> Answer:
        """Ask the engine like a user would. Returns text + citations + usage. `country` and `language`
        override run.country / run.language for this call (a prompt that targets another market)."""
        started = time.perf_counter()
        Provider._where.value = (country or None, language or None)
        try:
            text, citations, raw, usage = self._query(prompt)
        finally:
            Provider._where.value = (None, None)
        usage = dict(usage or {})
        if self.billing == "estimated" and usage.get("cost_usd") is None:
            usage["cost_usd"] = self._price(usage)
            usage["cost_estimated"] = True
        latency = int((time.perf_counter() - started) * 1000)
        return Answer(provider_id=self.cfg.id, model=self.model, prompt_id="", prompt_text=prompt,
                      category="", repeat_index=0, text=text or "", citations=citations,
                      latency_ms=latency, raw=raw, usage={k: v for k, v in (usage or {}).items() if v is not None})

    def complete(self, prompt: str) -> str:
        """Plain completion without web search (used by the analyst and prompt suggestions)."""
        if not self.can_judge:
            raise ProviderError(f"Provider '{self.cfg.id}' ({self.cfg.type}) cannot be used for plain completions")
        self._note_cost(None)
        return self._complete(prompt)

    # Market of the current query() in this thread (queries for several markets run in parallel).
    _where = threading.local()

    @property
    def country(self) -> Optional[str]:
        return (getattr(Provider._where, "value", None) or (None, None))[0] or self.run.country

    @property
    def language(self) -> str:
        return (getattr(Provider._where, "value", None) or (None, None))[1] or self.run.language

    # Cost of the last complete() call in this thread, when the provider reports it (the analyst runs in many threads).
    _cost_local = threading.local()

    def _note_cost(self, value: Any) -> None:
        try:
            Provider._cost_local.value = float(value) if value is not None else None
        except (TypeError, ValueError):
            Provider._cost_local.value = None

    def _price(self, usage: dict[str, Any]) -> float:
        from ..pricing import estimate_cost
        return estimate_cost(self.cfg.type, self.model, usage)

    def _note_tokens(self, usage: dict[str, Any]) -> None:
        """Cost of a complete() call for providers that report tokens but no price."""
        self._note_cost(self._price(usage))

    def last_cost(self) -> Optional[float]:
        return getattr(Provider._cost_local, "value", None)

    def ping(self) -> str:
        """Minimal live call used by `aivis check`. Returns a short status string."""
        text = self._complete("Reply with the single word OK.")
        return (text or "").strip()[:40] or "(empty reply)"

    # -- to implement -------------------------------------------------------
    @abstractmethod
    def _query(self, prompt: str) -> QueryResult: ...

    def _complete(self, prompt: str) -> str:
        raise ProviderError(f"Provider '{self.cfg.id}' does not support plain completions")

    # -- helpers ------------------------------------------------------------
    def _messages(self, prompt: str) -> list[dict[str, str]]:
        msgs: list[dict[str, str]] = []
        if self.run.system_prompt:
            msgs.append({"role": "system", "content": self.run.system_prompt})
        msgs.append({"role": "user", "content": prompt})
        return msgs

    @staticmethod
    def _import(module: str, package: str):
        try:
            return __import__(module, fromlist=["*"])
        except ImportError as e:
            raise ProviderError(f"Missing SDK: pip install {package}") from e


def make_citation(url: Optional[str], title: Optional[str] = None, kind: str = "cited",
                  domain: Optional[str] = None) -> Optional[Citation]:
    from ..analysis import domain_of
    if not url or not str(url).lower().startswith(("http://", "https://")):
        return None  # only web links; never javascript:, data:, file: ...
    dom = (domain or domain_of(url) or "").lower().removeprefix("www.")
    if not dom:
        return None
    return Citation(url=url, domain=dom, title=title or "", kind=kind)


def clean_queries(values: Any, limit: int = 20) -> list[str]:
    """Search queries an engine ran while answering ("query fan-out"): trimmed, de-duplicated."""
    out: list[str] = []
    for v in values or []:
        q = " ".join(str(v or "").split())[:200]
        if q and q.lower() not in {x.lower() for x in out}:
            out.append(q)
    return out[:limit]


def product(title: Any, *, price: Any = None, currency: Any = None, url: Any = None, merchant: Any = None,
            rating: Any = None, reviews: Any = None) -> Optional[dict[str, Any]]:
    """One product card shown in an answer. Only http(s) links are kept."""
    title = " ".join(str(title or "").split())[:160]
    if not title:
        return None
    url = str(url) if url and str(url).lower().startswith(("http://", "https://")) else None
    return {"title": title, "price": price, "currency": currency, "url": url,
            "merchant": (str(merchant)[:80] if merchant else None), "rating": rating, "reviews": reviews}


def getattr_path(obj: Any, *names: str, default: Any = None) -> Any:
    """getattr/dict access that tolerates SDK objects, dicts and missing fields."""
    cur = obj
    for n in names:
        if cur is None:
            return default
        cur = cur.get(n) if isinstance(cur, dict) else getattr(cur, n, None)
    return default if cur is None else cur
