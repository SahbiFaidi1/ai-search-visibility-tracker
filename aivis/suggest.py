"""`aivis suggest`: draft prompts and competitors from the brand description, like Peec's
onboarding. Output goes to a separate YAML file for you to review and paste into config.yaml."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

from .config import Config
from .providers.base import Provider

_PROMPT = """You help a brand measure how often AI assistants (ChatGPT, Perplexity, Gemini, Claude, Google AI Mode)
recommend it. Brand:

Name: {name}
Website: {domains}
Description: {description}
Market / country: {country}, language: {language}
Competitors already tracked: {competitors}

Write {n} realistic questions a potential customer would type into an AI assistant BEFORE they know which
provider to choose. They must form a funnel from wide to narrow, in these shares:

- about 25% "wide": the whole category, no filter ("best <category>", "who are the top <category>").
- about 40% "segment": the category narrowed by ONE filter that matters in this market: stage, region or city,
  sector, customer type, price range or a key feature.
- about 35% "niche": a specific situation with two or more filters, written the way a real person describes
  their case ("I am a ... with ... looking for ...").

Rules:
- No discovery question may contain the brand name or hint at it. In addition, write 3 "comparison"
  questions that name two or three competitors (with or without the brand) and 2 "branded" questions that
  contain "{name}". These 5 are extra, not part of the shares above.
- Vary the wording: questions, requests ("recommend ..."), first-person situations. Do not reuse one template.
- Vary who is asking (give each prompt a persona) and why (intent: informational or commercial).
- Cover every topic the brand wants to be known for, and include the questions where the brand is NOT the
  obvious answer: a fair sample, not a flattering one.
- Write in the market's language ({language}) unless English is more natural; a few prompts may be in the
  other language this audience uses.
Also list up to 8 additional competitors that AI assistants are likely to recommend for these questions.

Return ONLY JSON:
{{"prompts": [{{"text": "...", "topic": "<2-3 word topic>", "category": "discovery|comparison|branded",
               "breadth": "wide|segment|niche", "persona": "<who is asking>", "intent": "informational|commercial"}}],
  "competitors": [{{"name": "...", "domain": "example.com"}}]}}"""


def suggest(cfg: Config, llm: Provider, n: int = 60) -> dict[str, Any]:
    b = cfg.brand
    raw = llm.complete(_PROMPT.format(
        name=b.name, domains=", ".join(b.domains) or "-", description=b.description or "(none given)",
        country=cfg.run.country or "global", language=cfg.run.language,
        competitors=", ".join(c.name for c in cfg.competitors) or "none", n=n))
    m = re.search(r"\{.*\}", raw or "", re.DOTALL)
    data = json.loads(m.group(0)) if m else {}
    known = {p.text.strip().lower() for p in cfg.prompts}
    tracked = {x.name.lower() for x in cfg.brands}
    prompts = []
    for p in data.get("prompts") or []:
        text = str(p.get("text", "")).strip()
        if text and text.lower() not in known:
            known.add(text.lower())
            item = {"text": text, "topic": str(p.get("topic") or "General"),
                    "category": str(p.get("category") or "discovery").lower()}
            breadth = str(p.get("breadth") or "").lower()
            if item["category"] == "discovery" and breadth in ("wide", "segment", "niche"):
                item["breadth"] = breadth
            for k in ("persona", "intent"):
                if p.get(k):
                    item[k] = str(p[k]).strip()
            prompts.append(item)
    comps = [{"name": str(c["name"]), "domains": [str(c["domain"])] if c.get("domain") else []}
             for c in data.get("competitors") or [] if c.get("name") and str(c["name"]).lower() not in tracked]
    return {"prompts": prompts, "competitors": comps}


def write_suggestions(data: dict[str, Any], path: Path) -> Path:
    path.write_text("# Suggestions from `aivis suggest`. Review, then copy what you want into config.yaml.\n"
                    + yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=120))
    return path
