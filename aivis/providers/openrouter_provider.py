"""OpenRouter: one key, hundreds of models (OpenAI, Anthropic, Google, xAI Grok, Perplexity,
DeepSeek, Meta, Mistral, Qwen, Kimi, GLM...).

Uses OpenRouter's Responses API with the `openrouter:web_search` server tool. With engine "auto",
OpenAI, Anthropic, xAI and Perplexity models use their own native search, so answers are close to
what each vendor's product would say; other models fall back to Exa. Google models default to
engine "native" (Google Search grounding) because "auto" would route them to Exa.

Config:
  - id: or
    type: openrouter
    models: [openai/gpt-6.2-sol, anthropic/claude-sonnet-5.5, x-ai/grok-4.7, ...]
    search_engine: auto        # auto | native | exa | parallel | perplexity | firecrawl
    max_results: 5             # results per search (ignored by native search)
    # Optional limits. Unset by default, so each model searches and reasons as it normally does:
    max_searches: 6            # cap on web searches per answer (OpenRouter allows up to 30)
    max_output_tokens: 6000    # cap on reasoning + answer tokens per call
    reasoning_effort: low      # low | medium | high (default: the model's own default)
"""
from __future__ import annotations

from typing import Any

from ..models import Citation
from .base import Provider, clean_queries, getattr_path, make_citation

OPENROUTER_URL = "https://openrouter.ai/api/v1"


def parse_responses_output(resp: Any) -> tuple[str, list[Citation]]:
    """Text + url_citation annotations from a Responses-API object (OpenAI and OpenRouter share it)."""
    text = getattr_path(resp, "output_text", default="") or ""
    parts: list[str] = []
    citations: list[Citation] = []
    for item in getattr_path(resp, "output", default=[]) or []:
        if getattr_path(item, "type") != "message":
            continue
        for part in getattr_path(item, "content", default=[]) or []:
            t = getattr_path(part, "text")
            if t:
                parts.append(t)
            for ann in getattr_path(part, "annotations", default=[]) or []:
                if getattr_path(ann, "type") != "url_citation":
                    continue
                kind = "retrieved" if getattr_path(ann, "uncited") else "cited"
                c = make_citation(getattr_path(ann, "url"), getattr_path(ann, "title"), kind)
                if c:
                    citations.append(c)
    return (text or "\n".join(parts)), citations


def responses_queries(resp: Any) -> list[str]:
    """Queries from web_search_call items (`action.query`, or `action.queries` for batched searches)."""
    found: list[Any] = []
    for item in getattr_path(resp, "output", default=[]) or []:
        if getattr_path(item, "type") != "web_search_call":
            continue
        action = getattr_path(item, "action")
        found.append(getattr_path(action, "query"))
        found.extend(getattr_path(action, "queries", default=[]) or [])
    return clean_queries(found)


def responses_usage(resp: Any) -> dict[str, Any]:
    u = getattr_path(resp, "usage")
    if u is None:
        return {"queries": responses_queries(resp)} if responses_queries(resp) else {}
    searches = getattr_path(u, "server_tool_use_details", "web_search_requests")
    if searches is None:
        searches = sum(1 for it in (getattr_path(resp, "output", default=[]) or [])
                       if getattr_path(it, "type") == "web_search_call") or None
    return {
        "input_tokens": getattr_path(u, "input_tokens"),
        "output_tokens": getattr_path(u, "output_tokens"),
        "searches": searches,
        "cost_usd": getattr_path(u, "cost"),
        "queries": responses_queries(resp),
    }

# Model author prefix -> the consumer product people know it as.
ENGINE_LABELS = {
    "openai": "ChatGPT", "anthropic": "Claude", "google": "Gemini", "x-ai": "Grok", "spacexsi": "Grok",
    "perplexity": "Perplexity", "deepseek": "DeepSeek", "meta": "Meta AI", "meta-llama": "Meta AI",
    "mistralai": "Mistral", "qwen": "Qwen", "moonshotai": "Kimi", "z-ai": "GLM", "amazon": "Amazon Nova",
    "microsoft": "Copilot", "minimax": "MiniMax", "tencent": "Hunyuan", "cohere": "Cohere",
}


def label_for_model(model: str) -> str:
    author, _, name = model.partition("/")
    base = ENGINE_LABELS.get(author.lstrip("~"), author.lstrip("~").title() or "Model")
    return f"{base} ({name})" if name else base


class OpenRouterProvider(Provider):
    label = "OpenRouter"
    billing = "reported"
    supports_web_search = True
    default_model = "openai/gpt-6.2-sol"
    sdk_package = "openai"

    def __init__(self, cfg, run):
        super().__init__(cfg, run)
        openai = self._import("openai", "openai")
        self.client = openai.OpenAI(
            api_key=cfg.api_key, base_url=cfg.base_url or OPENROUTER_URL, timeout=run.timeout_seconds,
            max_retries=0, default_headers={"HTTP-Referer": "https://github.com/SahbiFaidi1/ai-search-visibility-tracker",
                                            "X-Title": "aivis"})
        if not cfg.label:
            self.label = label_for_model(self.model)
        is_google = self.model.split("/")[0] == "google"
        self.search_engine = str(cfg.options.get("search_engine") or ("native" if is_google else "auto"))
        self.max_results = cfg.options.get("max_results")
        # Perplexity models always search and reject the web-search tool ("No endpoints found that support tool use").
        self.native_search = self.model.startswith("perplexity/")
        # Optional limits; none by default, because a cap changes what the model would have answered.
        self.max_searches = int(cfg.options["max_searches"]) if cfg.options.get("max_searches") else None
        self.max_output_tokens = int(cfg.options["max_output_tokens"]) if cfg.options.get("max_output_tokens") else None
        self.reasoning_effort = str(cfg.options["reasoning_effort"]) if cfg.options.get("reasoning_effort") else None

    def _tool(self) -> dict[str, Any]:
        params: dict[str, Any] = {"engine": self.search_engine}
        if self.max_results:
            params["max_results"] = int(self.max_results)
        if self.country:
            params["user_location"] = {"type": "approximate", "country": self.country}
        if self.max_searches:
            params["max_uses"] = self.max_searches
        return {"type": "openrouter:web_search", "parameters": params}

    def _query(self, prompt: str):
        kwargs: dict[str, Any] = dict(model=self.model, input=prompt)
        if self.max_output_tokens:
            kwargs["max_output_tokens"] = self.max_output_tokens
        if self.reasoning_effort:
            kwargs["reasoning"] = {"effort": self.reasoning_effort}
        if self.web_search and self.max_searches and not self.native_search:
            kwargs["extra_body"] = {"max_tool_calls": self.max_searches}
        if self.run.system_prompt:
            kwargs["instructions"] = self.run.system_prompt
        if self.web_search and not self.native_search:
            kwargs["tools"] = [self._tool()]
        resp = self.client.responses.create(**kwargs)
        text, citations = parse_responses_output(resp)
        return text, citations, {"id": getattr_path(resp, "id"), "model": getattr_path(resp, "model")}, responses_usage(resp)

    def _complete(self, prompt: str) -> str:
        # Without a cap OpenRouter reserves the model's full output limit (64k+ tokens) against the balance,
        # so a low balance refuses even small calls. Analyses and drafts need a few thousand tokens.
        cap = int(self.cfg.options.get("max_completion_tokens") or 8000)
        resp = self.client.chat.completions.create(model=self.model, max_tokens=cap,
                                                   messages=[{"role": "user", "content": prompt}])
        self._note_cost(getattr_path(resp, "usage", "cost"))
        return resp.choices[0].message.content or ""
