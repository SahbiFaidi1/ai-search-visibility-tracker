"""Prompt auditor: is the prompt set a fair, balanced sample of what buyers ask?

Visibility numbers are only as good as the prompts behind them. A set that names the brand, repeats one
question in different words, or covers a single topic produces a flattering or lopsided score. This module
needs no API: it reads the config and reports what to fix.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

from .analysis import _pattern
from .config import Config

_STOP = set("a an the of for to in on at and or with is are do does can i my we our you your what which who how "
            "that this it be as by from should would could best top good".split())
_LEADING = re.compile(r"\b(why (is|are|should)|what makes|how great|reasons to (choose|use|pick)|benefits of)\b", re.I)


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOP and len(w) > 1}


def _issue(level: str, issue: str, fix: str, prompt: Any = None) -> dict[str, Any]:
    return {"level": level, "prompt_id": getattr(prompt, "id", None), "text": getattr(prompt, "text", None),
            "issue": issue, "fix": fix}


def audit_prompts(cfg: Config) -> dict[str, Any]:
    prompts = cfg.prompts
    brand = _pattern([cfg.brand.name, *cfg.brand.aliases])
    rivals = {c.name: _pattern([c.name, *c.aliases]) for c in cfg.competitors}
    issues: list[dict[str, Any]] = []
    named_brand = 0

    for p in prompts:
        words = p.text.split()
        has_brand = bool(brand.search(p.text))
        named_brand += has_brand
        if has_brand and p.category not in ("branded", "comparison"):
            issues.append(_issue("fail", f"Names {cfg.brand.name} but is filed under '{p.category}'.",
                                 "Set category: branded (it is then left out of visibility), or reword it without "
                                 "the brand name so it tests whether engines bring you up unprompted.", p))
        if has_brand and _LEADING.search(p.text):
            issues.append(_issue("warn", "Leading wording: it asks the engine to argue for the brand.",
                                 "Ask neutrally, e.g. \"is X worth it\" or \"X vs Y for <use case>\".", p))
        if len(words) < 4:
            issues.append(_issue("warn", "Reads like a search keyword, not something a person asks an AI.",
                                 "Write it as a full question with the situation in it: who is asking, for what.", p))
        if len(words) > 60:
            issues.append(_issue("warn", f"Very long ({len(words)} words).",
                                 "Long prompts behave like one-off conversations. Keep the core question.", p))

    # near-duplicates inflate one question's weight
    toks = [(p, _tokens(p.text)) for p in prompts]
    for i, (a, ta) in enumerate(toks):
        for b, tb in toks[i + 1:]:
            if ta and tb and len(ta & tb) / len(ta | tb) >= 0.8:
                issues.append(_issue("warn", f"Near-duplicate of {b.id}: \"{b.text}\".",
                                     "Keep one, or make them differ in persona, intent or use case.", a))

    def spread(attr: str) -> dict[str, int]:
        c: Counter = Counter()
        for p in prompts:
            v = getattr(p, attr)
            for x in (v if isinstance(v, list) else [v]):
                if x:
                    c[x] += 1
        return dict(c.most_common())

    coverage = {"breadth": spread("breadth"), "topic": spread("topic"), "category": spread("category"), "persona": spread("persona"),
                "intent": spread("intent"), "market": spread("market"), "tag": spread("tags")}
    n = len(prompts)
    ranked = sum(1 for p in prompts if p.category != "branded" and not brand.search(p.text))
    per_run = ranked * max(1, cfg.run.repeats) * max(1, len([x for x in cfg.providers if x.enabled]))

    if ranked < 10:
        issues.append(_issue("warn", f"Only {ranked} unbranded prompt(s) feed the visibility score.",
                             "With so few prompts the 95% range is wide and changes between runs are mostly noise. "
                             "`aivis suggest` drafts a full set."))
    elif ranked < 30:
        issues.append(_issue("info", f"{ranked} unbranded prompts is a small sample of what buyers ask.",
                             "50 to 100 gives a score that holds from run to run. More prompts help more than "
                             "more repeats: the differences between prompts are the main source of noise."))
    disc = [p for p in prompts if p.category == "discovery"]
    levels = {p.breadth for p in disc}
    if not any(levels):
        issues.append(_issue("warn", "Prompts have no breadth, so the score mixes broad and narrow questions.",
                             "Mark each prompt `breadth: wide` (the whole category), `segment` (one filter such as "
                             "stage, region or sector) or `niche` (a specific situation). Visibility usually differs "
                             "a lot between them, and the report shows each level."))
    else:
        missing = [b for b in ("wide", "segment", "niche") if b not in levels]
        if missing:
            issues.append(_issue("warn", f"No {' or '.join(missing)} prompts.",
                                 "Cover all three levels: wide shows whether you are a category name, niche shows "
                                 "whether you win the questions that fit you exactly."))
        if "" in levels:
            issues.append(_issue("info", "Some discovery prompts have no breadth.", "Set `breadth:` on every discovery prompt."))
        counts = coverage["breadth"]
        biggest = max(counts.values())
        if len(counts) > 1 and biggest / sum(counts.values()) > 0.6:
            issues.append(_issue("info", f"One breadth level holds {biggest} of {sum(counts.values())} prompts.",
                                 "Aim for roughly 25% wide, 40% segment, 35% niche."))
    if n and named_brand / n > 0.3:
        issues.append(_issue("warn", f"{named_brand} of {n} prompts name your brand.",
                             "Branded prompts measure reputation, not discovery. Keep them under a third of the set."))
    topics = coverage["topic"]
    if len(topics) > 1:
        top_topic, top_n = next(iter(topics.items()))
        if top_n / n > 0.5:
            issues.append(_issue("warn", f"Topic '{top_topic}' holds {top_n} of {n} prompts.",
                                 "Spread prompts across the topics you want to be known for."))
        thin = [t for t, k in topics.items() if k == 1]
        if thin and len(thin) < len(topics):
            issues.append(_issue("info", f"Topics with a single prompt: {', '.join(thin[:6])}.",
                                 "One prompt cannot describe a topic. Add two or three more for each."))
    elif n >= 5:
        issues.append(_issue("info", "All prompts share one topic.", "Add `topic:` to group prompts and compare topics."))
    for dim in ("persona", "intent"):
        tagged = sum(1 for p in disc if getattr(p, dim))
        if 0 < tagged < len(disc):
            issues.append(_issue("info", f"{len(disc) - tagged} of {len(disc)} discovery prompts have no {dim}.",
                                 f"Set `{dim}:` on every prompt, or the breakdown by {dim} only covers part of the run."))
    if coverage["intent"] and "commercial" not in coverage["intent"] and "transactional" not in coverage["intent"]:
        issues.append(_issue("info", "No prompts with commercial intent.",
                             "Buying questions (\"best X for Y\", \"X alternatives\") are where recommendations happen."))
    if rivals and not any(pat.search(p.text) for p in prompts for pat in rivals.values()):
        issues.append(_issue("info", "No prompt names a competitor.",
                             "Add \"<competitor> alternatives\" and \"X vs Y\" prompts: buyers ask them constantly."))

    order = {"fail": 0, "warn": 1, "info": 2}
    issues.sort(key=lambda i: order[i["level"]])
    summary = {k: sum(1 for i in issues if i["level"] == k) for k in order}
    score = max(0, 100 - 15 * summary["fail"] - 6 * summary["warn"] - 2 * summary["info"])
    return {"score": score, "prompts": n, "ranked_prompts": ranked, "answers_per_run": per_run,
            "summary": summary, "issues": issues, "coverage": coverage}
