"""Answers captured from the real consumer surfaces rather than a model API.

SerpApi   – Google AI Mode (engine=google_ai_mode) and Google AI Overviews (engine=google -> ai_overview)
DataForSEO – ChatGPT and Gemini UI scrapers, and Google AI Mode

These are what people actually see, so they are the closest match to Peec / Profound's
"UI scraping" data. They cannot act as the analyst (no plain completions).
"""
from __future__ import annotations

import base64
import json
import urllib.parse
import urllib.request
from typing import Any, Optional

from ..models import Citation
from ..secrets import get_secret
from .base import Provider, ProviderError, clean_queries, make_citation, product

NO_OVERVIEW = "[No AI Overview was shown for this query]"

# ISO country -> DataForSEO location_name (extend with `location_name:` in config)
COUNTRY_NAMES = {
    "US": "United States", "GB": "United Kingdom", "DE": "Germany", "AT": "Austria", "CH": "Switzerland",
    "FR": "France", "NL": "Netherlands", "ES": "Spain", "IT": "Italy", "SE": "Sweden", "DK": "Denmark",
    "IE": "Ireland", "BE": "Belgium", "PL": "Poland", "CA": "Canada", "AU": "Australia", "IN": "India",
}


def _http_json(url: str, *, method: str = "GET", body: Any = None, headers: Optional[dict[str, str]] = None,
               timeout: int = 120) -> Any:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", "User-Agent": "aivis", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        raise RuntimeError(f"HTTP {e.code}: {detail}") from e


# --------------------------------------------------------------------------- SerpApi

def flatten_text_blocks(blocks: list[dict[str, Any]] | None, depth: int = 0) -> list[str]:
    """Turn SerpApi text_blocks (paragraph, heading, list, expandable, table, comparison) into markdown lines."""
    out: list[str] = []
    for b in blocks or []:
        t = b.get("type")
        snip = (b.get("snippet") or "").strip()
        if t == "heading" and snip:
            out.append(f"\n## {snip}")
        elif snip:
            out.append(snip)
        for item in b.get("list") or []:
            title = (item.get("title") or "").strip()
            s = (item.get("snippet") or "").strip()
            line = f"{'  ' * depth}- " + (f"**{title}** {s}" if title else s)
            out.append(line.rstrip())
            for sub in item.get("list") or []:
                if sub.get("snippet"):
                    out.append(f"{'  ' * (depth + 1)}- {sub['snippet'].strip()}")
        if b.get("text_blocks"):
            out.extend(flatten_text_blocks(b["text_blocks"], depth + 1))
        for row in b.get("table") or []:
            if isinstance(row, list):
                out.append("| " + " | ".join(str(c) for c in row) + " |")
        for comp in b.get("comparison") or []:
            vals = comp.get("values") or []
            out.append(f"- {comp.get('feature', '')}: " + "; ".join(str(v) for v in vals))
    return out


def serp_references(refs: list[dict[str, Any]] | None) -> list[Citation]:
    out = []
    for r in refs or []:
        c = make_citation(r.get("link") or r.get("url"), r.get("title") or r.get("source"), "cited")
        if c:
            out.append(c)
    return out


def serpapi_products(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Product cards: `shopping_results` in AI Mode, `ai_overview.products` in AI Overviews."""
    block = payload.get("ai_overview") if isinstance(payload.get("ai_overview"), dict) else payload
    out = []
    for p in [*(payload.get("shopping_results") or []), *(block.get("products") or [])]:
        if not isinstance(p, dict):
            continue
        item = product(p.get("title"), price=p.get("extracted_price", p.get("price")), url=p.get("product_link") or p.get("link"),
                       merchant=p.get("source"), rating=p.get("rating"), reviews=p.get("reviews"))
        if item:
            out.append(item)
    return out[:30]


def parse_serpapi_ai(payload: dict[str, Any]) -> tuple[str, list[Citation]]:
    """Works for engine=google_ai_mode (top-level), google_ai_overview (top-level or under ai_overview)
    and the ai_overview object of a normal engine=google search."""
    block = payload.get("ai_overview") if isinstance(payload.get("ai_overview"), dict) else payload
    text = (block.get("reconstructed_markdown") or "").strip()
    if not text:
        text = "\n".join(flatten_text_blocks(block.get("text_blocks"))).strip()
    refs = block.get("references") or payload.get("references")
    return text, serp_references(refs)


class SerpApiProvider(Provider):
    """type: serpapi, engine: google_ai_mode | google_ai_overview"""
    label = "Google AI Mode"
    supports_web_search = True
    surface = "ui"
    can_judge = False
    default_model = "google_ai_mode"
    base_url = "https://serpapi.com"

    def __init__(self, cfg, run):
        super().__init__(cfg, run)
        self.engine = str(cfg.options.get("engine") or cfg.model or "google_ai_mode")
        if self.engine not in ("google_ai_mode", "google_ai_overview"):
            raise ProviderError(f"serpapi engine must be google_ai_mode or google_ai_overview, not {self.engine!r}")
        self.model = self.engine
        if not cfg.label:
            self.label = "Google AI Mode" if self.engine == "google_ai_mode" else "Google AI Overviews"

    def _params(self, **extra: Any) -> dict[str, Any]:
        p: dict[str, Any] = {"api_key": self.cfg.api_key, **extra}
        if self.run.country:
            p["gl"] = self.run.country.lower()
        p["hl"] = self.run.language
        if self.cfg.options.get("location"):
            p["location"] = self.cfg.options["location"]
        if self.cfg.options.get("no_cache"):
            p["no_cache"] = "true"
        return p

    def _get(self, params: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.cfg.base_url or self.base_url}/search.json?" + urllib.parse.urlencode(params)
        data = _http_json(url, timeout=self.run.timeout_seconds)
        if data.get("error") and not data.get("ai_overview") and not data.get("text_blocks"):
            raise RuntimeError(f"SerpApi: {data['error']}")
        return data

    def _query(self, prompt: str):
        if self.engine == "google_ai_mode":
            data = self._get(self._params(engine="google_ai_mode", q=prompt))
            text, cites = parse_serpapi_ai(data)
            return (text, cites, {"search_id": (data.get("search_metadata") or {}).get("id")},
                    {"searches": 1, "products": serpapi_products(data)})
        data = self._get(self._params(engine="google", q=prompt))
        ao = data.get("ai_overview")
        calls = 1
        if isinstance(ao, dict) and ao.get("page_token") and not ao.get("text_blocks"):
            data = self._get({"api_key": self.cfg.api_key, "engine": "google_ai_overview", "page_token": ao["page_token"]})
            calls += 1
            ao = data.get("ai_overview") or data
        if not isinstance(ao, dict) or not (ao.get("text_blocks") or ao.get("reconstructed_markdown")):
            return NO_OVERVIEW, [], {"ai_overview": False}, {"searches": calls}
        text, cites = parse_serpapi_ai({"ai_overview": ao, "references": data.get("references")})
        return (text, cites, {"ai_overview": True},  # empty text here is a parse failure
                {"searches": calls, "products": serpapi_products({"ai_overview": ao})})

    def ping(self) -> str:
        data = _http_json(f"{self.base_url}/account.json?" + urllib.parse.urlencode({"api_key": self.cfg.api_key}))
        left = data.get("total_searches_left", data.get("plan_searches_left"))
        return f"account ok, {left} searches left" if left is not None else "account ok"


# --------------------------------------------------------------------------- DataForSEO

def parse_dataforseo(payload: dict[str, Any]) -> tuple[str, list[Citation], dict[str, Any]]:
    if payload.get("status_code") not in (20000, None):
        raise RuntimeError(f"DataForSEO {payload.get('status_code')}: {payload.get('status_message')}")
    task = (payload.get("tasks") or [{}])[0]
    if task.get("status_code") not in (20000, None):
        raise RuntimeError(f"DataForSEO task {task.get('status_code')}: {task.get('status_message')}")
    result = (task.get("result") or [{}])[0] or {}
    cites: list[Citation] = []
    text = (result.get("markdown") or "").strip()

    def add_sources(items: list[dict[str, Any]] | None, kind: str) -> None:
        for s in items or []:
            c = make_citation(s.get("url"), s.get("title") or s.get("source_name") or s.get("source"), kind, s.get("domain"))
            if c:
                cites.append(c)

    add_sources(result.get("sources"), "cited")
    add_sources(result.get("search_results"), "retrieved")
    parts: list[str] = []
    products: list[dict[str, Any]] = []
    ads: list[dict[str, Any]] = []
    for item in result.get("items") or []:
        add_sources(item.get("sources"), "cited")
        if item.get("type") == "chat_gpt_products":
            for el in item.get("items") or []:
                merchants = el.get("merchants")
                merchant = merchants if isinstance(merchants, str) else el.get("domain")
                rating = el.get("rating") if isinstance(el.get("rating"), dict) else {}
                p = product(el.get("title"), price=el.get("price"), currency=el.get("currency"), url=el.get("url"),
                            merchant=merchant, rating=rating.get("value"), reviews=rating.get("votes_count"))
                if p:
                    products.append(p)
        elif item.get("type") == "chat_gpt_ad":
            adv = item.get("advertiser") if isinstance(item.get("advertiser"), dict) else {}
            ad = product(item.get("title"), url=item.get("url"), merchant=adv.get("name") or item.get("domain"))
            if ad:
                ads.append(ad)
        if item.get("type") == "ai_overview":
            if item.get("markdown"):
                parts.append(item["markdown"])
            for el in item.get("items") or []:
                add_sources(el.get("references"), "cited")
                if not item.get("markdown") and (el.get("markdown") or el.get("text")):
                    parts.append(el.get("markdown") or el.get("text"))
        elif not text and item.get("markdown"):
            parts.append(item["markdown"])
    if not text:
        text = "\n\n".join(p.strip() for p in parts if p and p.strip())
    usage = {"cost_usd": task.get("cost") or payload.get("cost"), "searches": 1,
             "queries": clean_queries(result.get("fan_out_queries")), "products": products[:30], "ads": ads[:10]}
    return text, cites, {"model": result.get("model"), "check_url": result.get("check_url"), "usage": usage}


class DataForSEOProvider(Provider):
    """type: dataforseo, engine: chat_gpt | gemini | ai_mode. Needs DATAFORSEO_LOGIN and DATAFORSEO_PASSWORD."""
    label = "ChatGPT (UI)"
    supports_web_search = True
    surface = "ui"
    can_judge = False
    default_model = "chat_gpt"
    base_url = "https://api.dataforseo.com/v3"
    PATHS = {
        "chat_gpt": "/ai_optimization/chat_gpt/llm_scraper/live/advanced",
        "gemini": "/ai_optimization/gemini/llm_scraper/live/advanced",
        "ai_mode": "/serp/google/ai_mode/live/advanced",
    }
    LABELS = {"chat_gpt": "ChatGPT (UI)", "gemini": "Gemini (UI)", "ai_mode": "Google AI Mode"}

    def __init__(self, cfg, run):
        super().__init__(cfg, run)
        self.engine = str(cfg.options.get("engine") or cfg.model or "chat_gpt")
        if self.engine not in self.PATHS:
            raise ProviderError(f"dataforseo engine must be one of {sorted(self.PATHS)}, not {self.engine!r}")
        self.model = self.engine
        pw_env = cfg.options.get("password_env") or "DATAFORSEO_PASSWORD"
        password = get_secret(pw_env)
        if not password:
            raise ProviderError(f"Provider '{cfg.id}' (dataforseo) needs {pw_env} in .env as well as the login")
        self._auth = "Basic " + base64.b64encode(f"{cfg.api_key}:{password}".encode()).decode()
        if not cfg.label:
            self.label = self.LABELS[self.engine]

    def _task(self, prompt: str) -> dict[str, Any]:
        t: dict[str, Any] = {"keyword": prompt[:700 if self.engine == "ai_mode" else 2000],
                             "language_code": self.run.language}
        opts = self.cfg.options
        if opts.get("location_code"):
            t["location_code"] = int(opts["location_code"])
        else:
            t["location_name"] = opts.get("location_name") or COUNTRY_NAMES.get(self.run.country or "US", "United States")
        if self.engine == "chat_gpt":
            t["force_web_search"] = bool(self.web_search)
        return t

    def _query(self, prompt: str):
        url = (self.cfg.base_url or self.base_url) + self.PATHS[self.engine]
        payload = _http_json(url, method="POST", body=[self._task(prompt)], headers={"Authorization": self._auth},
                             timeout=max(self.run.timeout_seconds, 150))
        text, cites, raw = parse_dataforseo(payload)
        usage = raw.pop("usage", {})
        return text, cites, raw, usage  # an empty answer is stored as an error, not as a result

    def ping(self) -> str:
        data = _http_json(f"{self.base_url}/appendix/user_data", headers={"Authorization": self._auth})
        if data.get("status_code") != 20000:
            raise RuntimeError(f"DataForSEO {data.get('status_code')}: {data.get('status_message')}")
        money = (((data.get("tasks") or [{}])[0].get("result") or [{}])[0].get("money") or {})
        return f"account ok, balance ${money.get('balance', '?')}"
