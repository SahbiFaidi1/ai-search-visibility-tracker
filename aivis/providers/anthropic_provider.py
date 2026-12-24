"""Anthropic Messages API with the web_search server tool."""
from __future__ import annotations

from typing import Any

from ..models import Citation
from .base import clean_queries, Provider, getattr_path, make_citation


class AnthropicProvider(Provider):
    label = product_name = "Claude"
    billing = "estimated"
    supports_web_search = True
    default_model = "claude-sonnet-5-5"
    sdk_package = "anthropic"

    def __init__(self, cfg, run):
        super().__init__(cfg, run)
        anthropic = self._import("anthropic", "anthropic")
        self.client = anthropic.Anthropic(api_key=cfg.api_key, base_url=cfg.base_url or None,
                                          timeout=run.timeout_seconds, max_retries=0)
        self.tool_version = cfg.options.get("tool_version", "web_search_20250305")
        self.max_uses = cfg.options.get("max_searches")   # no cap unless asked for
        self.max_tokens = int(cfg.options.get("max_output_tokens", 16000))

    def _tools(self) -> list[dict[str, Any]]:
        if not self.web_search:
            return []
        tool: dict[str, Any] = {"type": self.tool_version, "name": "web_search"}
        if self.max_uses:
            tool["max_uses"] = int(self.max_uses)
        if self.country:
            tool["user_location"] = {"type": "approximate", "country": self.country}
        return [tool]

    def _query(self, prompt: str):
        kwargs: dict[str, Any] = dict(model=self.model, max_tokens=self.max_tokens,
                                      messages=[{"role": "user", "content": prompt}])
        if self.run.system_prompt:
            kwargs["system"] = self.run.system_prompt
        tools = self._tools()
        if tools:
            kwargs["tools"] = tools
        resp = self.client.messages.create(**kwargs)
        blocks, usages = list(resp.content), [getattr(resp, "usage", None)]
        for _ in range(5):                       # a long search turn is paused and has to be continued
            if getattr(resp, "stop_reason", None) != "pause_turn":
                break
            kwargs["messages"] = [kwargs["messages"][0], {"role": "assistant", "content": blocks}]
            resp = self.client.messages.create(**kwargs)
            blocks += list(resp.content)
            usages.append(getattr(resp, "usage", None))

        text_parts: list[str] = []
        citations: list[Citation] = []
        queries: list[Any] = []
        for block in blocks:
            btype = getattr(block, "type", "")
            if btype == "server_tool_use" and getattr(block, "name", "") == "web_search":
                queries.append(getattr_path(getattr(block, "input", None), "query"))
            if btype == "text":
                text_parts.append(block.text)
                for cit in getattr(block, "citations", None) or []:
                    if getattr(cit, "type", "") == "web_search_result_location":
                        c = make_citation(getattr(cit, "url", None), getattr(cit, "title", None), "cited")
                        if c:
                            citations.append(c)
            elif btype == "web_search_tool_result":
                content = getattr(block, "content", None)
                if isinstance(content, list):
                    for r in content:
                        if getattr(r, "type", "") == "web_search_result":
                            c = make_citation(getattr(r, "url", None), getattr(r, "title", None), "retrieved")
                            if c:
                                citations.append(c)
        def total(*path: str) -> int:
            return sum(getattr_path(u, *path, default=0) for u in usages)
        usage = {"input_tokens": total("input_tokens"), "output_tokens": total("output_tokens"),
                 "searches": total("server_tool_use", "web_search_requests"),
                 "queries": clean_queries(queries)}
        return "".join(text_parts), citations, {"id": resp.id, "stop_reason": resp.stop_reason}, usage

    def _complete(self, prompt: str) -> str:
        resp = self.client.messages.create(model=self.model, max_tokens=8000,
                                           messages=[{"role": "user", "content": prompt}])
        u = getattr(resp, "usage", None)
        self._note_tokens({"input_tokens": getattr_path(u, "input_tokens"), "output_tokens": getattr_path(u, "output_tokens")})
        return "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text")
