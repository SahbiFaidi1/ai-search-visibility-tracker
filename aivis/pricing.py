"""Estimated cost of a call for APIs that report tokens but no price (OpenAI, Anthropic, Gemini, Perplexity,
Mistral called directly). Without it a dollar budget could never stop a run on those keys.

Token prices come from OpenRouter's public model list (list prices, no key or account needed), kept for a week
in ~/.aivis/prices.json. A model that is not listed gets a deliberately high price, so that a budget stops too
early rather than too late."""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Optional

AUTHORS = {"openai": "openai", "anthropic": "anthropic", "gemini": "google", "perplexity": "perplexity", "mistral": "mistralai"}
SEARCH_FEE = {"openai": 0.01, "anthropic": 0.01, "gemini": 0.014, "perplexity": 0.012, "mistral": 0.03}  # dollars per search
UNKNOWN = (15.0, 75.0)          # dollars per million input / output tokens
MAX_AGE = 7 * 86400
_lock = threading.Lock()
_prices: Optional[dict[str, list[float]]] = None


def cache_path() -> Path:
    return Path.home() / ".aivis" / "prices.json"


def openrouter_models(timeout: int = 15) -> list[dict[str, Any]]:
    req = urllib.request.Request("https://openrouter.ai/api/v1/models", headers={"User-Agent": "aivis"})
    return json.load(urllib.request.urlopen(req, timeout=timeout)).get("data") or []


def _norm(model: str) -> str:
    """claude-sonnet-5-5-20260901 and claude-sonnet-5.5 are the same model."""
    return re.sub(r"-(\d{8}|\d{4}-\d{2}-\d{2}|latest)$", "", model.lower()).replace(".", "-")


def _load() -> dict[str, list[float]]:
    path = cache_path()
    try:
        cached = json.loads(path.read_text())
        if time.time() - cached["at"] < MAX_AGE:
            return cached["prices"]
    except (OSError, ValueError, KeyError, TypeError):
        cached = {}
    try:
        prices = {}
        for m in openrouter_models():
            p = m.get("pricing") or {}
            author, _, name = str(m.get("id") or "").partition("/")
            try:
                prices[f"{author}/{_norm(name)}"] = [float(p["prompt"]) * 1e6, float(p["completion"]) * 1e6]
            except (KeyError, TypeError, ValueError):
                continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"at": time.time(), "prices": prices}))
        return prices
    except Exception:            # offline: an old list is better than none
        return cached.get("prices") or {}


def price(type_name: str, model: str) -> tuple[float, float]:
    """Dollars per million (input, output) tokens."""
    global _prices
    with _lock:
        if _prices is None:
            _prices = _load()
    hit = _prices.get(f"{AUTHORS.get(type_name, type_name)}/{_norm(model or '')}")
    return (hit[0], hit[1]) if hit and min(hit) >= 0 else UNKNOWN


def estimate_cost(type_name: str, model: str, usage: dict[str, Any]) -> float:
    inp, out = price(type_name, model)
    tokens = (usage.get("input_tokens") or 0) * inp + (usage.get("output_tokens") or 0) * out
    return round(tokens / 1e6 + (usage.get("searches") or 0) * SEARCH_FEE.get(type_name, 0.01), 6)
