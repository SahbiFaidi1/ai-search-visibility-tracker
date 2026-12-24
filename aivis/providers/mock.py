"""Offline provider that fabricates plausible answers. Deterministic per prompt so repeated
runs are comparable. Used for tests and for trying the tool without keys. It also acts
as the analyst and as the prompt-suggestion model."""
from __future__ import annotations

import hashlib
import json
import random
import re

from ..models import Citation
from .base import Provider

_OPENERS = [
    "Here are the names that come up most often for that question:",
    "Based on recent reviews, community threads and press coverage, the standouts are:",
    "Several options are worth a look:",
]
_PRAISE = ["is widely praised for its track record", "has a strong reputation in this space", "offers strong value",
           "has an excellent network", "is often recommended first", "is known for hands-on support"]
_CRITIC = ["has drawn some criticism for slow responses", "is comparatively expensive"]
_UNTRACKED = ["Northwind Partners", "Contoso Capital", "Fabrikam Labs", "Globex", "Initech"]
_SOURCES = ["reddit.com", "en.wikipedia.org", "techcrunch.com", "g2.com", "youtube.com", "linkedin.com",
            "sifted.eu", "medium.com", "crunchbase.com", "forbes.com", "news.ycombinator.com", "trustpilot.com"]


class MockProvider(Provider):
    label = "Mock"
    supports_web_search = True
    default_model = "mock-1"
    needs_api_key = False

    def __init__(self, cfg, run):
        super().__init__(cfg, run)
        self._brands = list(cfg.options.get("brands") or [])
        self._brand_domains = dict(cfg.options.get("brand_domains") or {})

    def set_brands(self, names: list[str], domains: dict[str, str]) -> None:
        self._brands = names
        self._brand_domains = domains

    def _rng(self, prompt: str) -> random.Random:
        salt = self.cfg.options.get("seed", "")
        seed = int(hashlib.sha256(f"{self.cfg.id}|{salt}|{prompt}".encode()).hexdigest()[:12], 16)
        return random.Random(seed)

    def _query(self, prompt: str):
        rng = self._rng(prompt)
        brands = list(self._brands) or ["Alpha", "Beta", "Gamma"]
        named = [b for b in brands if re.search(rf"(?<!\w){re.escape(b)}(?!\w)", prompt, re.I)]
        hi = max(1, min(len(brands), 5))
        k = rng.randint(min(hi, max(1, len(brands) // 3)), hi)
        chosen = rng.sample(brands, k)
        if rng.random() > 0.4:
            chosen.insert(rng.randint(0, len(chosen)), rng.choice(_UNTRACKED))
        for b in named:
            if b not in chosen:
                chosen.insert(0, b)
        lines = [rng.choice(_OPENERS), ""]
        cites: list[Citation] = []
        for i, b in enumerate(chosen, start=1):
            tone = rng.choice(_PRAISE) if rng.random() > 0.2 else rng.choice(_CRITIC)
            lines.append(f"{i}. **{b}** {tone}.")
            dom = self._brand_domains.get(b)
            if dom and rng.random() > 0.5:
                cites.append(Citation(url=f"https://{dom}/about", domain=dom, title=f"{b} official site", kind="cited"))
        for dom in rng.sample(_SOURCES, 3):
            kind = "cited" if rng.random() > 0.3 else "retrieved"
            cites.append(Citation(url=f"https://{dom}/article-{rng.randint(1, 30)}", domain=dom, title=f"Article on {dom}", kind=kind))
        lines += ["", "The right choice depends on your stage and priorities."]
        text = "\n".join(lines)
        words = [w for w in re.findall(r"[a-zA-Z]{4,}", prompt.lower())][:5]
        queries = [" ".join(words[:4]) + " 2026", " ".join(words[:3]) + " reviews"] if words else []
        if rng.random() > 0.5 and chosen:
            queries.append(f"{chosen[0]} alternatives")
        products = [{"title": f"{b} Pro plan", "price": float(rng.choice([8, 10, 12, 16, 20])), "currency": "USD",
                     "url": f"https://{self._brand_domains[b]}/pricing" if self._brand_domains.get(b) else None,
                     "merchant": self._brand_domains.get(b), "rating": round(rng.uniform(3.8, 4.9), 1), "reviews": rng.randint(20, 900)}
                    for b in chosen[:3] if b in self._brands] if rng.random() > 0.7 else []
        usage = {"input_tokens": len(prompt) // 4 + 20, "output_tokens": len(text) // 4, "searches": 1, "cost_usd": 0.0,
                 "queries": queries, "products": products}
        return text, cites, {"mock": True}, usage

    def _complete(self, prompt: str) -> str:
        rng = self._rng(prompt[:300])
        if '"other_brands"' in prompt:  # analyst
            m = re.search(r"Tracked brands mentioned in the answer: (.+)", prompt)
            names = [n.strip() for n in (m.group(1) if m else "").split(",") if n.strip() and n.strip() != "(none)"]
            ans = prompt.split('Answer to analyse:', 1)[-1]
            other = [u for u in _UNTRACKED if u in ans]
            brands = {n: {"role": rng.choice(["top_pick", "recommended", "recommended", "recommended", "mentioned"]),
                          "sentiment": rng.choice(["positive", "positive", "neutral", "negative"]),
                          "descriptors": rng.sample(["easy to use", "good value", "strong integrations",
                                                     "slow support", "enterprise focus", "fast setup"], 2),
                          "objections": rng.sample([{"text": "expensive for small teams", "kind": "drawback"},
                                                    {"text": "limited integrations", "kind": "drawback"},
                                                    {"text": "slow to respond", "kind": "drawback"},
                                                    {"text": "pricing not published", "kind": "missing_information"},
                                                    {"text": "no customer references found", "kind": "missing_information"}],
                                                   rng.choice([0, 0, 1, 2]))}
                      for n in names}
            n_facts = len(re.findall(r"^    \d+\. ", prompt, re.M))
            checks = [{"fact": i, "verdict": rng.choice(["supported", "supported", "contradicted"]),
                       "claim": "the answer states this differently"}
                      for i in range(1, n_facts + 1) if rng.random() < 0.5]
            return json.dumps({"brands": brands, "other_brands": other, "fact_checks": checks})
        if '"prompts"' in prompt and '"competitors"' in prompt:  # suggestions
            return json.dumps({
                "prompts": [{"text": f"example question {i}", "topic": "Example", "category": "discovery"} for i in range(1, 6)],
                "competitors": [{"name": n, "domain": n.lower().split()[0] + ".com"} for n in _UNTRACKED[:3]],
            })
        return "OK"
