"""OpenAI Responses API with the built-in web_search tool (this is what ChatGPT search does)."""
from __future__ import annotations

from typing import Any

from ..models import Citation
from .base import Provider, clean_queries, getattr_path, make_citation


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


class OpenAIProvider(Provider):
    label = "ChatGPT"
    supports_web_search = True
    default_model = "gpt-6.2-sol"
    sdk_package = "openai"

    def __init__(self, cfg, run):
        super().__init__(cfg, run)
        openai = self._import("openai", "openai")
        self.client = openai.OpenAI(api_key=cfg.api_key, base_url=cfg.base_url or None,
                                    timeout=run.timeout_seconds, max_retries=0)

    def _tools(self) -> list[dict[str, Any]]:
        if not self.web_search:
            return []
        tool: dict[str, Any] = {"type": "web_search"}
        if self.run.country:
            tool["user_location"] = {"type": "approximate", "country": self.run.country}
        return [tool]

    def _query(self, prompt: str):
        kwargs: dict[str, Any] = dict(model=self.model, input=prompt)
        if self.run.system_prompt:
            kwargs["instructions"] = self.run.system_prompt
        tools = self._tools()
        if tools:
            kwargs["tools"] = tools
        resp = self.client.responses.create(**kwargs)
        text, citations = parse_responses_output(resp)
        return text, citations, {"id": getattr_path(resp, "id")}, responses_usage(resp)

    def _complete(self, prompt: str) -> str:
        resp = self.client.responses.create(model=self.model, input=prompt)
        return getattr_path(resp, "output_text", default="") or ""
