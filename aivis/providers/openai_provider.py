"""OpenAI Responses API with the built-in web_search tool (this is what ChatGPT search does)."""
from __future__ import annotations

from typing import Any

from .base import Provider, getattr_path
from .openrouter_provider import parse_responses_output, responses_usage


class OpenAIProvider(Provider):
    label = product_name = "ChatGPT"
    billing = "estimated"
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
        if self.country:
            tool["user_location"] = {"type": "approximate", "country": self.country}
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
        self._note_tokens(responses_usage(resp))
        return getattr_path(resp, "output_text", default="") or ""
