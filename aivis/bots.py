"""Known AI crawlers and agents, by what they do with a page.

training   collects pages to train models (blocking it does not remove you from live answers)
search     builds the index an assistant searches when it answers (blocking it hides you from answers)
user       fetches a page live because a person asked about it (blocking it breaks cited links)

Matching is by user-agent substring. User agents can be spoofed; verifying source IP ranges is
left to the CDN or WAF.
"""
from __future__ import annotations

from typing import Optional

# (user-agent token, operator, kind)
AI_BOTS: list[tuple[str, str, str]] = [
    ("OAI-SearchBot", "OpenAI", "search"),
    ("ChatGPT-User", "OpenAI", "user"),
    ("GPTBot", "OpenAI", "training"),
    ("Claude-SearchBot", "Anthropic", "search"),
    ("Claude-User", "Anthropic", "user"),
    ("ClaudeBot", "Anthropic", "training"),
    ("anthropic-ai", "Anthropic", "training"),
    ("Perplexity-User", "Perplexity", "user"),
    ("PerplexityBot", "Perplexity", "search"),
    ("Google-Extended", "Google", "training"),
    ("GoogleOther", "Google", "training"),
    ("Googlebot", "Google", "search"),
    ("bingbot", "Microsoft", "search"),
    ("Applebot-Extended", "Apple", "training"),
    ("Applebot", "Apple", "search"),
    ("Meta-ExternalFetcher", "Meta", "user"),
    ("Meta-ExternalAgent", "Meta", "training"),
    ("MistralAI-User", "Mistral", "user"),
    ("DuckAssistBot", "DuckDuckGo", "user"),
    ("Amazonbot", "Amazon", "training"),
    ("Bytespider", "ByteDance", "training"),
    ("CCBot", "Common Crawl", "training"),
    ("cohere-ai", "Cohere", "training"),
    ("YouBot", "You.com", "search"),
    ("Diffbot", "Diffbot", "training"),
]

KINDS = ("search", "user", "training")


def classify(user_agent: str) -> Optional[tuple[str, str, str]]:
    """Return (bot, operator, kind) for an AI bot user agent, else None. Longest token wins,
    so `Applebot-Extended` is not reported as `Applebot`."""
    ua = (user_agent or "").lower()
    best = None
    for bot in AI_BOTS:
        if bot[0].lower() in ua and (best is None or len(bot[0]) > len(best[0])):
            best = bot
    return best
