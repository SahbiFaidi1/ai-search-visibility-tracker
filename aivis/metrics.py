"""Aggregate stored answers into GEO (generative engine optimisation) metrics.

Definitions (in line with Peec, Profound and Otterly):
  visibility      % of eligible answers in which the brand is mentioned
  share_of_voice  brand's mentioning answers / all tracked brands' mentioning answers
  avg_position    mean order of first mention among tracked brands (1 = mentioned first)
  first_rate      % of eligible answers where the brand is the first tracked brand mentioned
  sentiment       0-100 = (positive + 0.5 * neutral) / graded mentions
  citation_share  % of all cited/retrieved URLs that point at the brand's own domains
  visibility_ci   95% Wilson interval for visibility; `low_sample` is set under 10 answers
  citation position  average rank of a domain / URL among the sources of each answer (1 = first)

"Eligible" = successful answers to non-branded prompts. Branded prompts (category `branded`,
or prompts whose text names the brand the report is centred on) are stored and shown, but
excluded from the competitive ranking. Google queries that showed no AI Overview are counted
per engine (`no_overview`) but are not answers, so they do not dilute visibility.

Gap analysis (where competitors are visible and you are not):
  prompt gap   a prompt where >= 1 competitor is mentioned in some engine but you are not
  source gap   a domain cited in answers that mention competitors but not you.
               gap_score = sum over those answers of the number of competitors mentioned,
               so sources that feed many competitor recommendations rank first.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from statistics import mean
from typing import Any, Iterable, Optional

from urllib.parse import urlparse

from .analysis import _pattern
from .sentiment import sentiment_score

BRANDED = "branded"
NO_OVERVIEW_PREFIX = "[No AI Overview"


LOW_SAMPLE = 10


def _pct(num: float, den: float) -> Optional[float]:
    return round(100.0 * num / den, 1) if den else None


def wilson(hits: int, n: int, z: float = 1.96) -> Optional[list[float]]:
    """95% Wilson score interval for a proportion, in percent. Honest about small samples."""
    if not n:
        return None
    p = hits / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / denom
    return [round(100 * max(0.0, centre - half), 1), round(100 * min(1.0, centre + half), 1)]


def clustered_interval(hits_by_prompt: dict[str, list[int]]) -> tuple[Optional[list[float]], Optional[float]]:
    """95% interval for a share of answers, allowing for answers to the same prompt being alike.

    Four engines answering one prompt are not four independent samples: if the prompt is about Berlin, all
    four tend to name Berlin funds. Treating them as independent makes the range look narrower than it is.
    This takes each prompt as one cluster, estimates the variance between prompts (ratio estimator), turns
    it into an effective sample size between the number of prompts and the number of answers, and feeds
    that to the Wilson interval. Returns (interval, effective_n)."""
    sizes = [n for _, n in hits_by_prompt.values() if n]
    n, k = sum(sizes), len(sizes)
    if not n:
        return None, None
    hits = sum(h for h, m in hits_by_prompt.values() if m)
    p = hits / n
    eff = float(n)
    if k >= 2:
        if 0 < p < 1:
            mbar = n / k
            var = sum(((m / mbar) ** 2) * ((h / m) - p) ** 2 for h, m in hits_by_prompt.values() if m) / (k * (k - 1))
            eff = p * (1 - p) / var if var > 0 else float(n)
        else:
            eff = float(k)  # no variation seen: be as careful as one answer per prompt
        eff = max(float(k), min(float(n), eff))
    return wilson(p * eff, eff), round(eff, 1)


def _no_overview(a: dict[str, Any]) -> bool:
    return (a.get("text") or "").startswith(NO_OVERVIEW_PREFIX)


# URL shapes that identify a channel on a social / community platform.
_SOCIAL = [
    ("Reddit", "reddit.com", r"^/(r/[^/]+)"),
    ("YouTube", "youtube.com", r"^/(@[^/]+|channel/[^/]+|c/[^/]+|user/[^/]+)"),
    ("LinkedIn", "linkedin.com", r"^/((?:company|in|school|showcase)/[^/]+)"),
    ("X", "x.com", r"^/([A-Za-z0-9_]{1,15})(?:/|$)"),
    ("X", "twitter.com", r"^/([A-Za-z0-9_]{1,15})(?:/|$)"),
    ("Medium", "medium.com", r"^/(@[^/]+|[a-z0-9\-]+)(?:/|$)"),
    ("Quora", "quora.com", r"^/(profile/[^/]+|topic/[^/]+)"),
    ("GitHub", "github.com", r"^/([^/]+)(?:/|$)"),
    ("Instagram", "instagram.com", r"^/([A-Za-z0-9_.]+)(?:/|$)"),
    ("TikTok", "tiktok.com", r"^/(@[^/]+)"),
    ("Facebook", "facebook.com", r"^/([A-Za-z0-9.\-]+)(?:/|$)"),
    ("Substack", "substack.com", r"^/(@[^/]+)"),
]
_SOCIAL_SKIP = {"watch", "results", "search", "home", "explore", "hashtag", "i", "p", "posts", "feed", "pulse",
                "shorts", "playlist", "tag", "topics", "login", "share", "intent", "reel", "reels"}


def social_channel(url: str) -> Optional[tuple[str, str]]:
    """(platform, channel) for a URL on a social or community site, e.g. ("Reddit", "r/startups")."""
    import re
    try:
        p = urlparse(url)
    except ValueError:
        return None
    host = (p.netloc or "").lower().removeprefix("www.")
    for platform, domain, pattern in _SOCIAL:
        if host == domain or host.endswith("." + domain):
            if platform == "Substack" and host != domain:
                return platform, host.split(".")[0]
            if platform == "Medium" and host != domain:
                return platform, host.split(".")[0]
            m = re.match(pattern, p.path or "")
            if m and m.group(1).lower() not in _SOCIAL_SKIP:
                return platform, m.group(1)
            return platform, "(other)"
    return None


def grounded(a: dict[str, Any]) -> bool:
    """The answer used live web search (it cites sources or reports searches), as opposed to answering from
    what the model learned in training. The two have different fixes: content and sources vs. long-term
    brand presence."""
    return bool(a["citations"]) or bool((a.get("usage") or {}).get("searches"))


SEGMENT_MIN = 12  # fewer answers than this in a segment: shown, but marked as too few to rely on


def _role(a: dict[str, Any], brand: str) -> Optional[str]:
    return (a["analysis"].get("roles") or {}).get(brand)


def _mentioned(a: dict[str, Any], brand: str) -> Optional[dict[str, Any]]:
    return next((m for m in a["mentions"] if m["brand"] == brand), None)


def _brand_stats(brand: str, answers: list[dict[str, Any]], total_citations: int) -> dict[str, Any]:
    n = len(answers)
    hits = [(a, _mentioned(a, brand)) for a in answers]
    hits = [(a, m) for a, m in hits if m]
    positions = [m["position"] for _, m in hits]
    labels = [a["sentiment"].get(brand) for a, _ in hits if a["sentiment"].get(brand)]
    own_cites = sum(1 for a in answers for c in a["citations"] if c.get("owner") == brand)
    by_prompt: dict[str, list[int]] = {}
    for a in answers:
        row = by_prompt.setdefault(a["prompt_id"], [0, 0])
        row[1] += 1
    for a, _ in hits:
        by_prompt[a["prompt_id"]][0] += 1
    ci, eff = clustered_interval(by_prompt)
    labelled = any(brand in (a["analysis"].get("roles") or {}) for a in answers)
    tiered = labelled and any((a["analysis"].get("v") or 1) >= 2 for a in answers)
    searched = [a for a in answers if grounded(a)]
    return {
        "answers": n,
        "mentioned": len(hits),
        "occurrences": sum(m["count"] for _, m in hits),
        "visibility": _pct(len(hits), n),
        "visibility_ci": ci,
        "effective_n": eff,
        "prompts": len(by_prompt),
        "low_sample": n < LOW_SAMPLE or 1 < len(by_prompt) < LOW_SAMPLE,
        "avg_position": round(mean(positions), 2) if positions else None,
        "first_rate": _pct(sum(1 for p in positions if p == 1), n),
        # share of answers that put the brand forward as an option / single it out as a favourite (needs the
        # analyst). None when the analyst never labelled this brand, e.g. it was added to the config after the run.
        "recommended": sum(1 for a, _ in hits if _role(a, brand) in ("top_pick", "recommended")),
        "recommendation_rate": (_pct(sum(1 for a, _ in hits if _role(a, brand) in ("top_pick", "recommended")), n)
                                if labelled else None),
        "top_picks": sum(1 for a, _ in hits if _role(a, brand) == "top_pick"),
        "top_pick_rate": _pct(sum(1 for a, _ in hits if _role(a, brand) == "top_pick"), n) if tiered else None,
        "advised_against": sum(1 for a, _ in hits if _role(a, brand) == "advised_against"),
        # from live search vs. from the model's training data
        "visibility_search": _pct(sum(1 for a, _ in hits if grounded(a)), len(searched)) if searched else None,
        "visibility_memory": _pct(sum(1 for a, _ in hits if not grounded(a)), n - len(searched)) if n > len(searched) else None,
        "sentiment": sentiment_score(labels),
        "sentiment_counts": {k: labels.count(k) for k in ("positive", "neutral", "negative")},
        "own_citations": own_cites,
        "citation_share": _pct(own_cites, total_citations),
        "share_of_voice": None,
    }


def _table(brands: list[str], answers: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    cites = sum(len(a["citations"]) for a in answers)
    t = {b: _brand_stats(b, answers, cites) for b in brands}
    total = sum(s["mentioned"] for s in t.values())
    for s in t.values():
        s["share_of_voice"] = _pct(s["mentioned"], total)
    return t


def _rank(table: dict[str, dict[str, Any]]) -> list[str]:
    def key(name: str):
        s = table[name]
        return (-(s["visibility"] or 0), -(s["share_of_voice"] or 0), s["avg_position"] or 99, name.lower())
    return sorted(table, key=key)


def _sum(values: Iterable[Any]) -> Optional[float]:
    vals = [v for v in values if isinstance(v, (int, float))]
    return round(sum(vals), 6) if vals else None


def compute_metrics(run: dict[str, Any], answers: list[dict[str, Any]], *,
                    providers: Optional[list[str]] = None, topics: Optional[list[str]] = None,
                    target: Optional[str] = None) -> dict[str, Any]:
    """providers / topics filter the answers; target re-centres the report on another tracked brand."""
    cfg = run.get("config", {})
    brands_cfg = cfg.get("brands") or []
    brand_names = [b["name"] for b in brands_cfg]
    configured_target = next((b["name"] for b in brands_cfg if b.get("is_target")), run.get("brand"))
    target = target if target in brand_names else configured_target
    competitors = [b for b in brand_names if b != target]
    prompt_meta = {p["id"]: p for p in cfg.get("prompts", [])}
    prov_meta = {p["id"]: p for p in cfg.get("providers", [])}
    tb = next((b for b in brands_cfg if b["name"] == target), {"name": target})
    names_target = _pattern([tb["name"], *(tb.get("aliases") or [])]) if target else None
    branded_ids: dict[str, bool] = {}

    def is_branded(a: dict[str, Any]) -> bool:
        """Branded for this perspective: marked branded, or the prompt names the target brand."""
        pid = a["prompt_id"]
        if pid not in branded_ids:
            branded_ids[pid] = a["category"] == BRANDED or bool(
                names_target and names_target.search(a.get("prompt_text") or ""))
        return branded_ids[pid]

    def category(c: dict[str, Any]) -> str:
        """`you` / `competitor` follow the perspective; other categories are stored as-is."""
        owner = c.get("owner", "other")
        if owner == target:
            return "you"
        if owner in brand_names:
            return "competitor"
        cat = c.get("category", "editorial")
        return "editorial" if cat in ("you", "competitor") else cat

    for a in answers:
        a.setdefault("topic", prompt_meta.get(a["prompt_id"], {}).get("topic") or "General")
        a.setdefault("analysis", {})
        a.setdefault("usage", {})
    all_topics = sorted({a["topic"] for a in answers})
    all_provider_ids = list(dict.fromkeys(a["provider_id"] for a in answers))
    if providers:
        answers = [a for a in answers if a["provider_id"] in providers]
    if topics:
        answers = [a for a in answers if a["topic"] in topics]

    provider_ids = list(dict.fromkeys(a["provider_id"] for a in answers))
    ok = [a for a in answers if not a.get("error") and (a.get("text") or "").strip()]
    shown = [a for a in ok if not _no_overview(a)]
    eligible = [a for a in shown if not is_branded(a)]
    total_cites = sum(len(a["citations"]) for a in eligible)

    overall = _table(brand_names, eligible)
    ranking = _rank(overall)

    # -- per engine --------------------------------------------------------------------------
    by_provider: dict[str, dict[str, Any]] = {}
    providers_out: list[dict[str, Any]] = []
    for pid in provider_ids:
        p_all = [a for a in answers if a["provider_id"] == pid]
        table = _table(brand_names, [a for a in eligible if a["provider_id"] == pid])
        rk = _rank(table)
        by_provider[pid] = {"brands": table, "ranking": rk}
        lat = [a["latency_ms"] for a in p_all if a.get("latency_ms")]
        meta = prov_meta.get(pid, {})
        overviews = [a for a in p_all if _no_overview(a)]
        providers_out.append({
            "id": pid,
            "label": p_all[0]["provider_label"] if p_all else meta.get("label", pid),
            "model": p_all[0]["model"] if p_all else meta.get("model"),
            "type": meta.get("type"),
            "surface": meta.get("surface", "api"),
            "answers": len(p_all),
            "ok": sum(1 for a in p_all if not a.get("error")),
            "errors": sum(1 for a in p_all if a.get("error")),
            "no_overview": len(overviews),
            "avg_latency_ms": int(mean(lat)) if lat else None,
            "target_rank": (rk.index(target) + 1) if target in rk else None,
            "target_visibility": table.get(target, {}).get("visibility"),
            "grounded_pct": _pct(sum(1 for a in p_all if not a.get("error") and grounded(a)),
                                 sum(1 for a in p_all if not a.get("error"))),
            "input_tokens": _sum(a["usage"].get("input_tokens") for a in p_all),
            "output_tokens": _sum(a["usage"].get("output_tokens") for a in p_all),
            "searches": _sum(a["usage"].get("searches") for a in p_all),
            "cost_usd": _sum(a["usage"].get("cost_usd") for a in p_all),
        })

    # -- per topic ---------------------------------------------------------------------------
    by_topic = []
    for topic in sorted({a["topic"] for a in eligible}):
        t_ans = [a for a in eligible if a["topic"] == topic]
        table = _table(brand_names, t_ans)
        rk = _rank(table)
        by_topic.append({"topic": topic, "answers": len(t_ans), "brands": table, "ranking": rk,
                         "target_rank": rk.index(target) + 1 if target in rk else None,
                         "leader": rk[0] if rk else None})

    # -- prompt x engine matrix + prompt gaps ------------------------------------------------
    prompts: dict[str, dict[str, Any]] = {}
    for a in answers:
        meta = prompt_meta.get(a["prompt_id"], {})
        row = prompts.setdefault(a["prompt_id"], {
            "prompt_id": a["prompt_id"], "text": a["prompt_text"], "category": a["category"], "topic": a["topic"],
            "branded": is_branded(a),
            "tags": meta.get("tags", []), "cells": {}, "brand_counts": Counter(), "runs": 0, "target_hits": 0})
        cell = row["cells"].setdefault(a["provider_id"], {"answer_ids": [], "mentioned": 0, "runs": 0, "positions": [],
                                                          "brands": [], "errors": 0})
        cell["answer_ids"].append(a["id"])
        if a.get("error"):
            cell["errors"] += 1
            continue
        if _no_overview(a):
            cell["no_overview"] = cell.get("no_overview", 0) + 1
            continue
        cell["runs"] += 1
        row["runs"] += 1
        tm = _mentioned(a, target)
        if tm:
            cell["mentioned"] += 1
            row["target_hits"] += 1
            cell["positions"].append(tm["position"])
        for m in a["mentions"]:
            row["brand_counts"][m["brand"]] += 1
            if m["brand"] not in cell["brands"]:
                cell["brands"].append(m["brand"])
    prompt_gaps = []
    for row in prompts.values():
        for cell in row["cells"].values():
            cell["mention_rate"] = _pct(cell["mentioned"], cell["runs"])
            cell["position"] = round(mean(cell["positions"]), 1) if cell["positions"] else None
            cell.pop("positions", None)
        counts = row.pop("brand_counts")
        row["visibility"] = _pct(row.pop("target_hits"), row["runs"])
        row["competitors"] = [{"brand": b, "answers": n} for b, n in counts.most_common() if b != target]
        row["leader"] = counts.most_common(1)[0][0] if counts else None
        missing = [pid for pid, c in row["cells"].items()
                   if c["runs"] and not c["mentioned"] and any(b != target for b in c["brands"])]
        row["missing_engines"] = missing
        if not row["branded"] and missing:
            prompt_gaps.append({"prompt_id": row["prompt_id"], "text": row["text"], "topic": row["topic"],
                                "visibility": row["visibility"], "missing_engines": missing,
                                "competitors": row["competitors"][:5],
                                "score": len(missing) * max(1, len(row["competitors"]))})
    prompt_gaps.sort(key=lambda g: (-g["score"], g["visibility"] or 0))
    # why the gap: the sources the answers without you relied on
    for g in prompt_gaps:
        doms = Counter(c["domain"] for a in eligible if a["prompt_id"] == g["prompt_id"] and not _mentioned(a, target)
                       for c in {c["domain"]: c for c in a["citations"]}.values())
        g["sources"] = [d for d, _ in doms.most_common(4)]

    # -- sources -----------------------------------------------------------------------------
    src: dict[str, dict[str, Any]] = {}
    urls: dict[str, dict[str, Any]] = {}
    for a in eligible:
        has_target = bool(_mentioned(a, target))
        comps = [m["brand"] for m in a["mentions"] if m["brand"] != target]
        is_gap = bool(comps) and not has_target
        seen: set[str] = set()
        for rank, c in enumerate(a["citations"], start=1):
            d = c["domain"]
            s = src.setdefault(d, {"domain": d, "owner": c.get("owner", "other"), "category": category(c),
                                   "citations": 0, "answers": 0, "providers": set(), "kinds": Counter(),
                                   "with_target": 0, "with_competitors": 0, "gap_answers": 0, "gap_score": 0,
                                   "competitors": Counter(), "ranks": []})
            s["citations"] += 1
            s["kinds"][c.get("kind", "cited")] += 1
            s["providers"].add(a["provider_id"])
            u = urls.setdefault(c["url"], {"url": c["url"], "domain": d, "title": c.get("title", ""),
                                           "category": category(c), "owner": s["owner"], "citations": 0,
                                           "gap_answers": 0, "providers": set(), "competitors": Counter(),
                                           "ranks": [], "cited": 0, "retrieved": 0})
            u["citations"] += 1
            u["ranks"].append(rank)
            u["retrieved" if c.get("kind") == "retrieved" else "cited"] += 1
            u["providers"].add(a["provider_id"])
            if c.get("title") and not u["title"]:
                u["title"] = c["title"]
            if is_gap:
                u["gap_answers"] += 1
                u["competitors"].update(comps)
            if d in seen:
                continue
            seen.add(d)
            s["ranks"].append(rank)  # first appearance of the domain in this answer
            s["answers"] += 1
            s["with_target"] += has_target
            s["with_competitors"] += bool(comps)
            s["competitors"].update(comps)
            if is_gap:
                s["gap_answers"] += 1
                s["gap_score"] += len(set(comps))
    sources = []
    for s in src.values():
        s["providers"] = sorted(s["providers"])
        s["kinds"] = dict(s["kinds"])
        s["retrieved"] = s["kinds"].get("retrieved", 0)
        s["cited"] = s["citations"] - s["retrieved"]
        s["position"] = round(mean(s.pop("ranks")), 1)
        s["competitors"] = [b for b, _ in s["competitors"].most_common(5)]
        s["answer_pct"] = _pct(s["answers"], len(eligible))
        sources.append(s)
    sources.sort(key=lambda s: (-s["citations"], s["domain"]))
    earnable = [s for s in sources if s["category"] not in ("you", "competitor")]
    source_gaps = sorted([s for s in earnable if s["gap_answers"]], key=lambda s: (-s["gap_score"], -s["citations"]))
    url_list = []
    for u in urls.values():
        u["providers"] = sorted(u["providers"])
        u["position"] = round(mean(u.pop("ranks")), 1)
        u["competitors"] = [b for b, _ in u["competitors"].most_common(5)]
        url_list.append(u)
    url_list.sort(key=lambda u: (-u["citations"], u["url"]))
    url_gaps = sorted([u for u in url_list if u["gap_answers"] and u["category"] not in ("you", "competitor")],
                      key=lambda u: (-u["gap_answers"], -u["citations"]))

    cat_counts: Counter = Counter()
    for s in sources:
        cat_counts[s["category"]] += s["citations"]
    categories = [{"category": c, "citations": n, "share": _pct(n, total_cites)} for c, n in cat_counts.most_common()]

    # -- discovered competitors and perception ----------------------------------------------
    disc: dict[str, dict[str, Any]] = {}
    tracked_pat = _pattern([n for b in brands_cfg for n in [b["name"], *(b.get("aliases") or [])]])
    for a in eligible:
        for name in (a["analysis"].get("discovered") or []):
            if tracked_pat.fullmatch(name.strip()):
                continue  # tracked since the run was analysed
            key = name.lower()
            d = disc.setdefault(key, {"name": name, "answers": 0, "providers": set(), "prompts": set()})
            d["answers"] += 1
            d["providers"].add(a["provider_id"])
            d["prompts"].add(a["prompt_id"])
    discovered = sorted(({**d, "providers": sorted(d["providers"]), "prompts": len(d["prompts"]),
                          "visibility": _pct(d["answers"], len(eligible))} for d in disc.values()),
                        key=lambda d: (-d["answers"], d["name"].lower()))

    perception: dict[str, list[dict[str, Any]]] = {}
    for b in brand_names:
        c: Counter = Counter()
        for a in eligible:
            for phrase in (a["analysis"].get("perception") or {}).get(b, []):
                c[phrase.strip().lower()] += 1
        perception[b] = [{"phrase": p, "count": n} for p, n in c.most_common(12)]

    # -- social: which channels sit behind the cited social / community URLs ----------------------
    soc: dict[tuple[str, str], dict[str, Any]] = {}
    for a in eligible:
        has_target = bool(_mentioned(a, target))
        comps = [m["brand"] for m in a["mentions"] if m["brand"] != target]
        seen_ch: set[tuple[str, str]] = set()
        for c in a["citations"]:
            ch = social_channel(c["url"])
            if not ch:
                continue
            row = soc.setdefault(ch, {"platform": ch[0], "channel": ch[1], "citations": 0, "answers": 0,
                                      "with_target": 0, "gap_answers": 0, "providers": set(), "urls": []})
            row["citations"] += 1
            row["providers"].add(a["provider_id"])
            if c["url"] not in row["urls"] and len(row["urls"]) < 3:
                row["urls"].append(c["url"])
            if ch not in seen_ch:
                seen_ch.add(ch)
                row["answers"] += 1
                row["with_target"] += has_target
                row["gap_answers"] += bool(comps) and not has_target
    social = sorted(({**r, "providers": sorted(r["providers"])} for r in soc.values()),
                    key=lambda r: (-r["citations"], r["platform"], r["channel"]))
    platforms: Counter = Counter()
    for r in social:
        platforms[r["platform"]] += r["citations"]

    # -- query fan-out: the searches engines ran to answer the prompts ----------------------------
    fo: dict[str, dict[str, Any]] = {}
    for a in shown:
        own = any(c.get("owner") == target for c in a["citations"])
        for q in a["usage"].get("queries") or []:
            row = fo.setdefault(q.lower(), {"query": q, "count": 0, "providers": set(), "prompts": set(),
                                            "target_cited": 0, "target_mentioned": 0})
            row["count"] += 1
            row["providers"].add(a["provider_id"])
            row["prompts"].add(a["prompt_id"])
            row["target_cited"] += own
            row["target_mentioned"] += bool(_mentioned(a, target))
    fanout = sorted(({**r, "providers": sorted(r["providers"]), "prompts": len(r["prompts"]),
                      "names_target": bool(names_target and names_target.search(r["query"])),
                      "cited_pct": _pct(r["target_cited"], r["count"])} for r in fo.values()),
                    key=lambda r: (-r["count"], r["query"]))
    fanout_gaps = [r for r in fanout if not r["target_cited"] and not r["names_target"]]

    # -- shopping: product cards and ads shown in answers ----------------------------------------
    patterns = {b["name"]: _pattern([b["name"], *(b.get("aliases") or [])]) for b in brands_cfg}
    brand_domains = {b["name"]: [d.lower() for d in (b.get("domains") or [])] for b in brands_cfg}

    def owner_of(item: dict[str, Any]) -> str:
        host = (urlparse(item.get("url") or "").netloc or str(item.get("merchant") or "")).lower().removeprefix("www.")
        for name, doms in brand_domains.items():
            if any(host == d or host.endswith("." + d) for d in doms):
                return name
        for name, pat in patterns.items():
            if pat.search(item.get("title") or ""):
                return name
        return "other"

    def cards(key: str) -> tuple[list[dict[str, Any]], dict[str, int], int]:
        rows: dict[str, dict[str, Any]] = {}
        per_brand: Counter = Counter()
        answers_with = 0
        for a in shown:
            items = a["usage"].get(key) or []
            answers_with += bool(items)
            for pos, it in enumerate(items, start=1):
                owner = owner_of(it)
                per_brand[owner] += 1
                row = rows.setdefault((it.get("title") or "").lower(), {
                    "title": it.get("title"), "brand": owner, "count": 0, "providers": set(), "prompts": set(),
                    "positions": [], "merchant": it.get("merchant"), "price": it.get("price"),
                    "currency": it.get("currency"), "url": it.get("url"), "rating": it.get("rating")})
                row["count"] += 1
                row["providers"].add(a["provider_id"])
                row["prompts"].add(a["prompt_id"])
                row["positions"].append(pos)
        out = [{**r, "providers": sorted(r["providers"]), "prompts": len(r["prompts"]),
                "position": round(mean(r.pop("positions")), 1)} for r in rows.values()]
        out.sort(key=lambda r: (-r["count"], r["position"]))
        return out, dict(per_brand), answers_with

    products, product_brands, product_answers = cards("products")
    ads, ad_brands, ad_answers = cards("ads")
    shopping = {"products": products[:50], "by_brand": product_brands, "answers_with_products": product_answers,
                "target_products": product_brands.get(target, 0), "ads": ads[:30], "ads_by_brand": ad_brands,
                "answers_with_ads": ad_answers}

    # -- objections: arguments answers make against each brand ---------------------------------
    objections: dict[str, list[dict[str, Any]]] = {}
    for b in brand_names:
        oc: dict[str, dict[str, Any]] = {}
        for a in eligible:
            for text in (a["analysis"].get("objections") or {}).get(b, []):
                o = oc.setdefault(text.strip().lower(), {"objection": text.strip().lower(), "count": 0,
                                                         "providers": set(), "domains": Counter(), "answer_ids": []})
                o["count"] += 1
                o["providers"].add(a["provider_id"])
                o["answer_ids"].append(a["id"])
                o["domains"].update({c["domain"] for c in a["citations"]})
        objections[b] = [{**o, "providers": sorted(o["providers"]), "answer_ids": o["answer_ids"][:5],
                          "domains": [d for d, _ in o["domains"].most_common(3)]}
                         for o in sorted(oc.values(), key=lambda o: -o["count"])[:12]]

    # -- information gaps: what answers say they could not find or verify about each brand -------
    info_gaps: dict[str, list[dict[str, Any]]] = {}
    for b in brand_names:
        ic: dict[str, dict[str, Any]] = {}
        for a in eligible:
            for text in (a["analysis"].get("info_gaps") or {}).get(b, []):
                o = ic.setdefault(text.strip().lower(), {"gap": text.strip(), "count": 0, "providers": set(), "answer_ids": []})
                o["count"] += 1
                o["providers"].add(a["provider_id"])
                o["answer_ids"].append(a["id"])
        info_gaps[b] = [{**o, "providers": sorted(o["providers"]), "answer_ids": o["answer_ids"][:5]}
                        for o in sorted(ic.values(), key=lambda o: -o["count"])[:15]]

    # -- fact checks: answers measured against the configured brand's facts --------------------
    fact_rows: dict[str, dict[str, Any]] = {f: {"fact": f, "supported": 0, "contradicted": 0, "claims": [],
                                                "providers": set(), "domains": Counter()}
                                            for f in (next((b for b in brands_cfg if b.get("is_target")), {}).get("facts") or [])}
    for a in shown:
        for chk in a["analysis"].get("facts") or []:
            row = fact_rows.get(chk.get("fact"))
            if not row:
                continue
            row[chk["verdict"]] += 1
            if chk["verdict"] == "contradicted":
                row["providers"].add(a["provider_id"])
                row["domains"].update({c["domain"] for c in a["citations"]})
                if len(row["claims"]) < 5:
                    row["claims"].append({"claim": chk.get("claim", ""), "answer_id": a["id"],
                                          "provider": a["provider_label"]})
    facts = []
    for row in fact_rows.values():
        checked = row["supported"] + row["contradicted"]
        facts.append({**row, "checked": checked, "providers": sorted(row["providers"]),
                      "domains": [d for d, _ in row["domains"].most_common(5)],
                      "contradicted_pct": _pct(row["contradicted"], checked) if checked >= 5 else None})
    facts.sort(key=lambda f: -f["contradicted"])

    # -- segments: persona / intent / market / tag ----------------------------------------------
    segments: dict[str, list[dict[str, Any]]] = {}
    for dim in ("breadth", "persona", "intent", "market", "tags"):
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for a in eligible:
            val = prompt_meta.get(a["prompt_id"], {}).get(dim)
            for v in (val if isinstance(val, list) else [val]):
                if v:
                    groups[str(v)].append(a)
        rows = []
        order = {"wide": 0, "segment": 1, "niche": 2} if dim == "breadth" else {}
        for name, g in sorted(groups.items(), key=lambda kv: (order.get(kv[0], 9), kv[0])):
            table = _table(brand_names, g)
            rk = _rank(table)
            t = table.get(target, {})
            rows.append({"name": name, "answers": len(g), "prompts": len({a["prompt_id"] for a in g}),
                         "visibility": t.get("visibility"), "visibility_ci": t.get("visibility_ci"),
                         "share_of_voice": t.get("share_of_voice"), "sentiment": t.get("sentiment"),
                         "target_rank": rk.index(target) + 1 if target in rk else None, "leader": rk[0] if rk else None,
                         "low_sample": len(g) < SEGMENT_MIN})
        if rows:
            segments["tag" if dim == "tags" else dim] = rows

    # -- funnel: the same weight for each breadth level, however many prompts each one has --------
    levels = segments.get("breadth") or []
    vis = [r["visibility"] for r in levels if r["visibility"] is not None]
    funnel = {"levels": levels, "balanced_visibility": round(mean(vis), 1) if len(vis) >= 2 else None,
              "low_sample": any(r["low_sample"] for r in levels)}

    usage = {
        "input_tokens": _sum(p["input_tokens"] for p in providers_out),
        "output_tokens": _sum(p["output_tokens"] for p in providers_out),
        "searches": _sum(p["searches"] for p in providers_out),
        "cost_usd": _sum(p["cost_usd"] for p in providers_out),
        "analysis_cost_usd": _sum((a.get("analysis") or {}).get("cost_usd") for a in answers),
    }
    if usage["analysis_cost_usd"] is not None:
        usage["cost_usd"] = round((usage["cost_usd"] or 0) + usage["analysis_cost_usd"], 4)

    target_rank = ranking.index(target) + 1 if target in ranking else None
    result = {
        "run": {k: run.get(k) for k in ("id", "started_at", "finished_at", "status", "brand", "notes")},
        "target": target,
        "configured_target": configured_target,
        "competitors": competitors,
        "brands": brands_cfg,
        "filters": {"providers": providers or [], "topics": topics or [],
                    "all_providers": [{"id": pid, "label": next((a["provider_label"] for a in answers if a["provider_id"] == pid),
                                                                prov_meta.get(pid, {}).get("label", pid))}
                                      for pid in all_provider_ids],
                    "all_topics": all_topics},
        "providers": providers_out,
        "prompts": list(prompts.values()),
        "overall": overall,
        "by_provider": by_provider,
        "by_topic": by_topic,
        "ranking": ranking,
        "target_rank": target_rank,
        "leader": ranking[0] if ranking else None,
        "sources": sources,
        "source_categories": categories,
        "source_gaps": source_gaps[:50],
        "urls": url_list[:200],
        "url_gaps": url_gaps[:50],
        "prompt_gaps": prompt_gaps,
        "discovered": discovered[:40],
        "perception": perception,
        "objections": objections,
        "info_gaps": info_gaps,
        "facts": facts,
        "segments": segments,
        "funnel": funnel,
        "social": {"channels": social[:60], "platforms": [{"platform": p, "citations": n} for p, n in platforms.most_common()]},
        "fanout": {"queries": fanout[:80], "gaps": fanout_gaps[:30], "total": len(fanout)},
        "shopping": shopping,
        "usage": usage,
        "totals": {
            "answers": len(answers),
            "ok": len(ok),
            "errors": len(answers) - len(ok),
            "eligible": len(eligible),
            "grounded_pct": _pct(sum(1 for a in eligible if grounded(a)), len(eligible)),
            "branded_excluded": len(shown) - len(eligible),
            "no_overview": len(ok) - len(shown),
            "citations": total_cites,
            "prompts": len(prompts),
            "providers": len(provider_ids),
        },
    }
    from .recommend import recommendations
    result["actions"] = recommendations(result)
    return result


_DELTA_KEYS = ("visibility", "recommendation_rate", "share_of_voice", "avg_position", "sentiment", "citation_share", "first_rate")


def compare(cur: dict[str, Any], prev: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Change against an earlier run with the same filters: current minus previous, None when unknown.

    `significant` is true only when the two visibility intervals do not overlap, so a move inside
    the noise of a small sample is not reported as a win or a loss."""
    if not prev:
        return None

    def diff(a: Optional[float], b: Optional[float]) -> Optional[float]:
        return round(a - b, 2) if a is not None and b is not None else None

    brands = {}
    for name, s in cur["overall"].items():
        p = prev["overall"].get(name)
        if not p:
            continue
        d = {k: diff(s.get(k), p.get(k)) for k in _DELTA_KEYS}
        ci, pci = s.get("visibility_ci"), p.get("visibility_ci")
        d["significant"] = bool(ci and pci and (ci[0] > pci[1] or ci[1] < pci[0]))
        brands[name] = d
    prev_rank = prev.get("target_rank") if prev.get("target") == cur.get("target") else (
        prev["ranking"].index(cur["target"]) + 1 if cur["target"] in prev.get("ranking", []) else None)
    engines = {}
    prev_engines = {p["id"]: p for p in prev.get("providers", [])}
    for p in cur.get("providers", []):
        q = prev_engines.get(p["id"])
        if q:
            engines[p["id"]] = {"target_visibility": diff(p.get("target_visibility"), q.get("target_visibility")),
                                "target_rank": diff(p.get("target_rank"), q.get("target_rank"))}
    prev_prompts = {p["prompt_id"]: p for p in prev.get("prompts", [])}
    prompts = {p["prompt_id"]: diff(p.get("visibility"), prev_prompts[p["prompt_id"]].get("visibility"))
               for p in cur.get("prompts", []) if p["prompt_id"] in prev_prompts}
    prev_gaps = {g["prompt_id"] for g in prev.get("prompt_gaps", [])}
    cur_gaps = {g["prompt_id"] for g in cur.get("prompt_gaps", [])}
    prev_domains = {s["domain"] for s in prev.get("sources", [])}
    return {
        "previous_run": prev["run"],
        "brands": brands,
        "target_rank": diff(cur.get("target_rank"), prev_rank),  # negative = moved up
        "engines": engines,
        "prompts": prompts,
        "gaps_closed": sorted(prev_gaps - cur_gaps),
        "gaps_opened": sorted(cur_gaps - prev_gaps),
        "new_sources": [s["domain"] for s in cur.get("sources", []) if s["domain"] not in prev_domains][:20],
    }


def trend(runs_with_metrics: list[dict[str, Any]]) -> dict[str, Any]:
    """Visibility, share of voice and sentiment over time for every brand, oldest first."""
    ordered = sorted(runs_with_metrics, key=lambda m: m["run"]["started_at"] or "")
    brands = ordered[-1]["brands"] if ordered else []
    series = {b["name"]: [] for b in brands}
    sov = {b["name"]: [] for b in brands}
    sent = {b["name"]: [] for b in brands}
    points = []
    for m in ordered:
        points.append({"run_id": m["run"]["id"], "started_at": m["run"]["started_at"]})
        for b in series:
            s = m["overall"].get(b) or {}
            series[b].append(s.get("visibility"))
            sov[b].append(s.get("share_of_voice"))
            sent[b].append(s.get("sentiment"))
    return {"points": points, "series": series, "share_of_voice": sov, "sentiment": sent,
            "target": ordered[-1]["target"] if ordered else None}
