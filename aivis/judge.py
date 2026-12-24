"""The analyst: one LLM call per answer that extracts what string matching cannot.

For every answer it returns
  sentiment   – positive / neutral / negative for each tracked brand that is mentioned
  perception  – up to three short phrases describing how the answer portrays each tracked brand
  discovered  – every other company, product or brand the answer names (competitor discovery)
  objections  – arguments the answer makes against each tracked brand
  facts       – for the target brand's configured facts: does the answer support or contradict them

Use a cheap, fast model for this; it reads every answer in a run.
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional

from .config import AnalysisConfig
from .providers.base import Provider
from .sentiment import VALID

ROLES = ("top_pick", "recommended", "mentioned", "advised_against")
ANALYSIS_VERSION = 2  # 2: top_pick tier, not_the_brand, info_gaps
RECOMMENDING = ("top_pick", "recommended")

_PROMPT = """You are analysing an AI assistant's answer for a brand-visibility report.

Question the user asked:
\"\"\"{question}\"\"\"

Answer to analyse:
\"\"\"
{answer}
\"\"\"

Tracked brands mentioned in the answer: {mentioned}
All tracked brands (do not list these under other_brands): {tracked}

Return ONLY a JSON object with this shape:
{{
  "brands": {{
    "<tracked brand that is mentioned>": {{
      "role": "top_pick" | "recommended" | "mentioned" | "advised_against",
      "sentiment": "positive" | "neutral" | "negative",
      "descriptors": ["<2-5 word phrase>", "..."],
      "objections": [{{"text": "<3-8 word point>", "kind": "drawback" | "missing_information"}}]
    }}
  }},
  "not_the_brand": ["<mentioned tracked brand whose name here refers to something else>"],
  "missed_brands": [{{"brand": "<tracked brand>", "quote": "<the exact words the answer uses for it>"}}],
  "other_brands": ["<name>", "..."],
  "fact_checks": [{{"fact": <number>, "verdict": "supported" | "contradicted", "claim": "<what the answer says>"}}]
}}

Rules:
- "brands": only the tracked brands listed as mentioned. sentiment = how the answer portrays that brand:
  positive (recommended, praised, ranked top), neutral (listed or described factually), negative (criticised,
  warned against). descriptors = up to 3 short phrases capturing what the answer says about it
  (e.g. "easy to set up", "premium price", "strong in enterprise", "slow support").
- "role": "top_pick" if the answer singles the brand out as its best or first choice, or as one of at most three
  options it clearly favours over the rest. "recommended" if it is put forward as one option among others
  (an item in a list of suggestions). "mentioned" if it only appears in passing: as background, an example,
  a partner or customer, a comparison point, or with the note that it does not fit what was asked.
  "advised_against" if the answer tells the reader not to choose it.
- "not_the_brand": tracked brands from the mentioned list whose name in this answer means something else:
  a common word, a person, a place or another company with the same name (e.g. "apple" the fruit, "notion"
  the idea). Empty list when every mention is the brand itself. When unsure, leave it out.
- "missed_brands": tracked brands that the answer refers to but that are NOT in the mentioned list above,
  because the answer uses another spelling, an abbreviation or a former name. "quote" must be copied
  character for character from the answer. Empty list if there are none. Never guess.
- "other_brands": the direct alternatives to {target_desc} that the answer names or recommends: organisations
  or products of the same kind, which the person asking could choose instead. Use each one's common name,
  most prominent first, at most 15. Do NOT include their customers or portfolio companies, people, places,
  media, directories, data providers, tools or anything only cited as a source.
- "objections": up to 3 points the answer makes against choosing that brand. kind "drawback" for a real
  weakness ("expensive for small teams", "no EU data centre"); kind "missing_information" when the answer
  says something is unknown, unclear, unpublished or could not be verified ("pricing not public",
  "no customer references found"). Empty list if the answer states none.
- "fact_checks": {facts}
- {skip}"""


def _skip_note(cfg: AnalysisConfig) -> str:
    notes = []
    if not cfg.sentiment:
        notes.append("You may set every sentiment to \"neutral\".")
    if not cfg.perception:
        notes.append("You may return empty descriptor lists.")
    if not cfg.discover_brands:
        notes.append("Return an empty other_brands list.")
    if not getattr(cfg, "objections", True):
        notes.append("Return empty objections lists.")
    return " ".join(notes) or "Be concise."


def _facts_note(target: Optional[str], facts: list[str]) -> str:
    if not target or not facts:
        return "return an empty list."
    listed = "\n".join(f"    {i}. {f}" for i, f in enumerate(facts, start=1))
    return (f"these are verified facts about {target}:\n{listed}\n"
            f"  For each fact the answer makes a claim about, add one entry: \"supported\" if the answer agrees, "
            f"\"contradicted\" if it states something incompatible (wrong number, wrong place, wrong product, "
            f"outdated status). Quote the claim in at most 20 words. Skip facts the answer does not address.")


def analyse_answer(judge: Provider, cfg: AnalysisConfig, question: str, answer_text: str,
                   mentioned: list[str], tracked: list[str], *, target: Optional[str] = None,
                   facts: Optional[list[str]] = None, description: str = "") -> dict[str, Any]:
    if not answer_text.strip():
        return {}
    if not mentioned and not cfg.discover_brands:
        return {}
    facts = list(facts or []) if (getattr(cfg, "fact_check", True) and target in mentioned) else []
    prompt = _PROMPT.format(question=question[:500], answer=answer_text[:24000],
                            mentioned=", ".join(mentioned) or "(none)", tracked=", ".join(tracked),
                            facts=_facts_note(target, facts), skip=_skip_note(cfg),
                            target_desc=(f"{target} ({description[:200]})" if description else (target or "the tracked brands")))
    return parse_analysis(judge.complete(prompt), mentioned, tracked, cfg, facts=facts)


def _json_block(raw: str) -> Optional[dict[str, Any]]:
    m = re.search(r"\{.*\}", raw or "", re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def parse_analysis(raw: Optional[str], mentioned: list[str], tracked: list[str],
                   cfg: Optional[AnalysisConfig] = None, facts: Optional[list[str]] = None) -> dict[str, Any]:
    cfg = cfg or AnalysisConfig()
    data = _json_block(raw or "")
    if data is None:
        return {}
    lower_mentioned = {b.lower(): b for b in mentioned}
    tracked_lower = {t.lower() for t in tracked}

    sentiment: dict[str, str] = {}
    perception: dict[str, list[str]] = {}
    objections: dict[str, list[str]] = {}
    roles: dict[str, str] = {}
    info_gaps: dict[str, list[str]] = {}
    not_brand = sorted({lower_mentioned[str(n).strip().lower()] for n in (data.get("not_the_brand") or [])
                        if str(n).strip().lower() in lower_mentioned})
    tracked_names = {t.lower(): t for t in tracked}
    missed = []
    for item in data.get("missed_brands") or []:
        if isinstance(item, dict):
            name = tracked_names.get(str(item.get("brand", "")).strip().lower())
            quote = str(item.get("quote") or "").strip()
            if name and name not in mentioned and 2 <= len(quote) <= 80:
                missed.append({"brand": name, "quote": quote})
    for key, val in (data.get("brands") or {}).items():
        brand = lower_mentioned.get(str(key).strip().lower())
        if not brand or not isinstance(val, dict):
            continue
        role = str(val.get("role", "")).strip().lower().replace(" ", "_").replace("-", "_")
        if role in ROLES:
            roles[brand] = role
        label = str(val.get("sentiment", "")).strip().lower()
        if cfg.sentiment and label in VALID:
            sentiment[brand] = label
        if cfg.perception:
            phrases = [str(p).strip()[:60] for p in (val.get("descriptors") or []) if str(p).strip()]
            if phrases:
                perception[brand] = phrases[:3]
        if getattr(cfg, "objections", True):
            objs, gaps = [], []
            for item in val.get("objections") or []:
                text = str(item.get("text") if isinstance(item, dict) else item).strip(" .")[:80]
                if not text or text == "None":
                    continue
                kind = str(item.get("kind", "")).lower() if isinstance(item, dict) else ""
                (gaps if "missing" in kind else objs).append(text)
            if objs:
                objections[brand] = objs[:3]
            if gaps:
                info_gaps[brand] = gaps[:3]

    for b in not_brand:  # those mentions are dropped, so nothing is recorded for them
        for d in (sentiment, perception, objections, info_gaps, roles):
            d.pop(b, None)

    checks: list[dict[str, Any]] = []
    seen: set[int] = set()
    for item in (data.get("fact_checks") or []) if facts else []:
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item.get("fact"))
        except (TypeError, ValueError):
            continue
        verdict = str(item.get("verdict", "")).strip().lower()
        if 1 <= idx <= len(facts) and verdict in ("supported", "contradicted") and idx not in seen:
            seen.add(idx)
            checks.append({"fact": facts[idx - 1], "verdict": verdict, "claim": str(item.get("claim") or "").strip()[:200]})

    discovered: list[str] = []
    if cfg.discover_brands:
        for name in data.get("other_brands") or []:
            n = re.sub(r"\s+", " ", str(name)).strip(" .,*\"'")
            if 1 < len(n) <= 60 and n.lower() not in tracked_lower and n not in discovered:
                discovered.append(n)
    return {"v": ANALYSIS_VERSION, "sentiment": sentiment, "perception": perception, "discovered": discovered[:15],
            "objections": objections, "info_gaps": info_gaps, "facts": checks, "roles": roles,
            "missed": missed[:10], "not_the_brand": not_brand}
