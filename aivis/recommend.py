"""Turn metrics into a prioritised action list, split the way GEO teams work:

  owned    – things you change on your own site and content
  earned   – third-party sources to get onto (press, reviews, communities, reference sites)
  tracking – changes to what you monitor (new competitors, prompts)

Rules are deliberately transparent; each action carries the evidence it was derived from.
"""
from __future__ import annotations

from typing import Any

PLAYBOOK = {
    "news": "Pitch a story, contribute expert commentary or get included in roundups on {d}.",
    "editorial": "Get featured on {d}: guest article, expert quote, or inclusion in its lists and comparisons.",
    "ugc": "Join the conversation on {d}: answer the threads where competitors are recommended, with genuine, disclosed participation.",
    "review": "Build out your profile and collect reviews on {d}.",
    "reference": "Make sure {d} has a complete, accurate entry for you (what you offer, for whom, where, key numbers, links).",
    "video": "Publish or get featured in videos on {d} covering these questions.",
    "social": "Post on {d} about these topics so engines find first-party commentary from your team.",
    "institutional": "Look for listings, programmes or partner pages on {d}.",
}


def _a(kind: str, priority: str, title: str, detail: str, evidence: list[str], impact: float) -> dict[str, Any]:
    return {"type": kind, "priority": priority, "title": title, "detail": detail, "evidence": evidence[:6],
            "impact": round(impact, 2)}


def _prio(score: float, hi: float, mid: float) -> str:
    return "high" if score >= hi else "medium" if score >= mid else "low"


def recommendations(m: dict[str, Any]) -> list[dict[str, Any]]:
    target = m["target"]
    out: list[dict[str, Any]] = []
    overall = m["overall"]
    you = overall.get(target) or {}
    leader = m.get("leader")
    eligible = max(1, m["totals"]["eligible"])

    if not m["totals"]["eligible"]:
        return []

    # 1. Prompt gaps -> owned content answering those questions
    gaps = m.get("prompt_gaps") or []
    if gaps:
        top = gaps[:5]
        out.append(_a(
            "owned", _prio(len(gaps) / max(1, m["totals"]["prompts"]), 0.4, 0.15),
            f"Create content for {len(gaps)} question(s) where competitors appear and you do not",
            "Publish a page per question (or a strong FAQ/comparison section) that answers it directly, names "
            "your differentiators and links to proof. Engines quote pages that answer the exact question.",
            [f"“{g['text']}” — missing on {len(g['missing_engines'])} engine(s); "
             f"shown instead: {', '.join(c['brand'] for c in g['competitors'][:3]) or '-'}"
             + (f"; those answers relied on {', '.join(g['sources'][:3])}" if g.get("sources") else "") for g in top],
            sum(g["score"] for g in gaps)))

    # 2. Source gaps -> earned media, grouped by the top domains
    for s in (m.get("source_gaps") or [])[:5]:
        cat = s["category"]
        tmpl = PLAYBOOK.get(cat, PLAYBOOK["editorial"])
        urls = [u for u in (m.get("url_gaps") or []) if u["domain"] == s["domain"]][:3]
        out.append(_a(
            "earned", _prio(s["gap_answers"] / eligible, 0.2, 0.08),
            f"Get onto {s['domain']} ({cat})",
            tmpl.format(d=s["domain"]) + f" It was cited in {s['gap_answers']} answer(s) that recommended "
            f"{', '.join(s['competitors'][:3]) or 'competitors'} but not you.",
            [u["url"] for u in urls] or [f"cited {s['citations']}x across {len(s['providers'])} engine(s)"],
            s["gap_score"]))

    # 3. Weak engines
    vis = you.get("visibility") or 0
    for p in m.get("providers") or []:
        pv = p.get("target_visibility")
        if pv is None or p["ok"] == 0:
            continue
        if pv + 15 < vis or (pv == 0 and vis > 0):
            dom = [s["domain"] for s in m["sources"] if p["id"] in s["providers"] and s["category"] not in ("you", "competitor")][:5]
            out.append(_a(
                "earned", "medium", f"Close the gap on {p['label']}",
                f"Your visibility on {p['label']} is {pv}% against {vis}% overall. This engine leans on the sources "
                "listed; being present there is the fastest way to show up in its answers.",
                dom, (vis - pv) / 10))

    # 4. Own-site citability
    leader_share = (overall.get(leader) or {}).get("citation_share") or 0
    if (you.get("citation_share") or 0) < max(2.0, leader_share * 0.5):
        out.append(_a(
            "owned", "high" if (you.get("citation_share") or 0) == 0 else "medium",
            "Make your own site a source engines cite",
            "Your domain is rarely cited. Add crawlable pages with clear facts (what you do, for whom, numbers, "
            "proof), FAQ and comparison pages, structured data (Organization, FAQPage), an llms.txt, and make "
            "sure AI crawlers (GPTBot, ClaudeBot, PerplexityBot, Google-Extended) are not blocked in robots.txt.",
            [f"your citation share {you.get('citation_share') or 0}% vs {leader} {leader_share}%"],
            5 + leader_share))

    # 5. Sentiment and perception
    sent = you.get("sentiment")
    if sent is not None and sent < 55 and you.get("mentioned"):
        neg = (you.get("sentiment_counts") or {}).get("negative", 0)
        phrases = [p["phrase"] for p in (m.get("perception") or {}).get(target, [])][:6]
        out.append(_a(
            "owned", "high" if sent < 40 else "medium", "Fix how engines describe you",
            f"Sentiment is {sent}/100 ({neg} negative mention(s)). Address the recurring criticisms with "
            "first-party content and third-party proof (case studies, testimonials, press).",
            phrases, (60 - sent) / 5))

    # 6. Topic weakness: the three topics with the widest gap to the leader
    weak = []
    for t in m.get("by_topic") or []:
        tv = (t["brands"].get(target) or {}).get("visibility") or 0
        lv = (t["brands"].get(t["leader"]) or {}).get("visibility") or 0
        if t["leader"] and t["leader"] != target and lv - tv >= 30:
            weak.append((lv - tv, t, tv, lv))
    for gap, t, tv, lv in sorted(weak, key=lambda w: -w[0])[:3]:
        out.append(_a(
            "owned", "high" if gap >= 60 else "medium", f"Build authority on “{t['topic']}”",
            f"{t['leader']} is at {lv}% visibility on this topic, you are at {tv}%. Publish a cornerstone "
            "piece and supporting articles on the topic and get them cited by the sources engines use.",
            [f"rank {t['target_rank']} of {len(t['ranking'])} on this topic"], gap / 10))

    # 6b. Facts the engines get wrong
    for f in (m.get("facts") or [])[:5]:
        if not f["contradicted"]:
            continue
        out.append(_a(
            "owned", "high" if f["contradicted"] >= 3 else "medium",
            f"Correct a wrong fact: \"{f['fact'][:70]}\"",
            f"{f['contradicted']} answer(s) contradict this fact"
            + (f" (e.g. \"{f['claims'][0]['claim']}\")" if f["claims"] and f["claims"][0]["claim"] else "")
            + ". State the fact plainly on your own site (about page, FAQ, structured data), then get the "
            "sources below corrected: they are what the wrong answers cited.",
            f["domains"] or [f"seen on {', '.join(f['providers'])}"], 4 + f["contradicted"]))

    # 6c. Recurring objections
    for o in ((m.get("objections") or {}).get(target) or [])[:3]:
        if o["count"] < 2:
            continue
        out.append(_a(
            "owned", "medium" if o["count"] >= 4 else "low",
            f"Answer the objection \"{o['objection']}\"",
            f"{o['count']} answer(s) on {len(o['providers'])} engine(s) raise this against you. Publish a page "
            "that addresses it directly with evidence (numbers, customer proof, a comparison), and respond "
            "where the claim originates.",
            o["domains"] or [], o["count"] / 2))

    # 6c2. What the answers say they could not find about you
    gaps_info = (m.get("info_gaps") or {}).get(target) or []
    if sum(g["count"] for g in gaps_info) >= 2:
        n = sum(g["count"] for g in gaps_info)
        out.append(_a(
            "owned", "high" if n >= 5 else "medium", "Publish the facts engines say they cannot find",
            f"In {n} answer(s) the engine said something about you is unknown, unclear or unpublished. Engines "
            "fill such gaps with a competitor that states it. Put each fact on your own site in plain text (an "
            "FAQ or facts page, with numbers), and make sure the reference sites engines cite say the same.",
            [f"“{g['gap']}” — {g['count']}x on {len(g['providers'])} engine(s)" for g in gaps_info[:6]], 2 + n))

    # 6c3. Live search vs. training data
    vs, vm = you.get("visibility_search"), you.get("visibility_memory")
    if vs is not None and vm is not None and you.get("answers", 0) >= 20:
        if vm - vs >= 15:
            out.append(_a(
                "owned", "high", "Make live search find you",
                f"Engines name you in {vm}% of answers they write from memory but only {vs}% of answers based on a "
                "web search. The model knows you, but the pages it finds when it searches don't mention you. Get onto "
                "the pages that rank for these questions and publish pages that answer them.",
                [f"visibility from search {vs}%, from memory {vm}%"], (vm - vs) / 5))
        elif vs - vm >= 15:
            out.append(_a(
                "earned", "medium", "Build the long-term presence models learn from",
                f"When engines answer from memory they name you in {vm}% of answers, against {vs}% when they search. "
                "Models learn brands from widely published, consistent sources: reference sites, press, encyclopedias, "
                "directories and frequently linked articles. Keep those complete and consistent.",
                [f"visibility from search {vs}%, from memory {vm}%"], (vs - vm) / 8))

    # 6c4. Named, but rarely the first choice
    ldr = overall.get(leader) or {}
    tp, ltp = you.get("top_pick_rate"), ldr.get("top_pick_rate")
    if leader != target and tp is not None and ltp and you.get("mentioned", 0) >= 5 and ltp - tp >= 10:
        out.append(_a(
            "owned", "medium", "Become the first choice, not one of the list",
            f"{leader} is singled out as the best option in {ltp}% of answers, you in {tp}%. Engines pick a favourite "
            "when a source states a clear reason: who it is best for, proof, and comparisons that name the alternatives.",
            [f"top pick rate: you {tp}%, {leader} {ltp}%"], (ltp - tp) / 5))

    # 6c5. Reference and review sites the engines lean on most
    gap_domains = {s["domain"] for s in (m.get("source_gaps") or [])[:5]}
    for s in [s for s in (m.get("sources") or []) if s.get("category") in ("reference", "review")
              and s["domain"] not in gap_domains and s.get("answers", 0) >= max(3, 0.05 * eligible)][:3]:
        out.append(_a(
            "earned", "medium" if s["answers"] >= 0.1 * eligible else "low",
            f"Check your profile on {s['domain']}",
            PLAYBOOK[s["category"]].format(d=s["domain"]) + f" Engines cited it in {s['answers']} answer(s); "
            "what it says about you is what they repeat.",
            [f"cited in {s['answers']} answer(s) on {len(s['providers'])} engine(s)"], s["answers"] / 4))

    # 6d. Searches the engines run where you are never cited
    fgaps = ((m.get("fanout") or {}).get("gaps") or [])[:5]
    if len(fgaps) >= 2:
        out.append(_a(
            "owned", "medium", "Rank for the searches the engines actually run",
            "To answer your prompts, engines searched the web with these queries, and none of the answers "
            "cited your site. A page that ranks for them gets pulled into the answer.",
            [f"\"{g['query']}\" — {g['count']}x on {len(g['providers'])} engine(s)" for g in fgaps],
            sum(g["count"] for g in fgaps) / 3))

    # 6e. Social channels that recommend competitors
    schan = [c for c in ((m.get("social") or {}).get("channels") or [])
             if c["gap_answers"] and c["channel"] != "(other)"][:4]
    if schan:
        out.append(_a(
            "earned", "medium" if sum(c["gap_answers"] for c in schan) >= 3 else "low",
            "Take part in the communities engines quote",
            "These channels were cited in answers that recommend competitors but not you. Answer questions "
            "there, publish something worth linking, or get existing threads updated.",
            [f"{c['platform']} {c['channel']} — {c['gap_answers']} gap answer(s)" for c in schan],
            sum(c["gap_answers"] for c in schan) / 2))

    # 6f. Product cards without you
    shop = m.get("shopping") or {}
    if shop.get("answers_with_products") and not shop.get("target_products"):
        rivals = sorted(((b, n) for b, n in shop["by_brand"].items() if b != "other"), key=lambda x: -x[1])[:3]
        out.append(_a(
            "owned", "medium", "Get your products into AI shopping results",
            f"{shop['answers_with_products']} answer(s) showed product cards and none were yours. Publish Product "
            "structured data (name, price, availability, reviews) and keep your merchant feeds current.",
            [f"{b}: {n} card(s)" for b, n in rivals] or ["only untracked brands shown"], 3.0))

    # 7. Untracked competitors
    disc = [d for d in (m.get("discovered") or []) if d["answers"] >= max(2, 0.1 * eligible)][:5]
    if disc:
        out.append(_a(
            "tracking", "low", f"Track {len(disc)} competitor(s) the engines keep recommending",
            "These names appear in answers but are not in your competitor list, so they are not ranked. Add the "
            "relevant ones to config.yaml.",
            [f"{d['name']} — {d['answers']} answer(s), {len(d['providers'])} engine(s)" for d in disc],
            sum(d["answers"] for d in disc) / eligible))

    order = {"high": 0, "medium": 1, "low": 2}
    out.sort(key=lambda a: (order[a["priority"]], -a["impact"]))
    return out
