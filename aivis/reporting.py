"""Run-over-run comparison, Markdown reports and alerts."""
from __future__ import annotations

import json
import urllib.request
from typing import Any, Optional

from .metrics import compare, compute_metrics
from .store import Store


def _scope(store: Store, run_id: str) -> tuple[set[str], set[str]]:
    rows = store.answers(run_id)
    return {a["prompt_id"] + "|" + a["prompt_text"] for a in rows}, {a["provider_id"] for a in rows}


def comparable(a: tuple[set[str], set[str]], b: tuple[set[str], set[str]], min_overlap: float = 0.8) -> bool:
    """Two runs can be compared when they asked mostly the same questions to mostly the same engines.
    A smoke test with 2 prompts, or a run on another prompt set, would show changes that are only a
    change of sample."""
    (pa, ea), (pb, eb) = a, b
    if not pa or not pb or not (ea & eb):
        return False
    return len(pa & pb) / max(len(pa), len(pb)) >= min_overlap and len(ea & eb) / max(len(ea), len(eb)) >= 0.5


def previous_run_id(store: Store, run: dict[str, Any]) -> Optional[str]:
    """The latest earlier finished run for the same brand that asked mostly the same prompts to mostly the
    same engines (see `comparable`)."""
    runs = store.list_runs()  # newest first
    idx = next((i for i, r in enumerate(runs) if r["id"] == run["id"]), None)
    if idx is None:
        return None
    here = _scope(store, run["id"])
    for r in runs[idx + 1:]:
        if r.get("brand") == run.get("brand") and r["status"] in ("done", "partial", "aborted") and comparable(here, _scope(store, r["id"])):
            return r["id"]
    return None


def metrics_with_delta(store: Store, run_id: str, **filters: Any) -> dict[str, Any]:
    run = store.get_run(run_id)
    if not run:
        raise LookupError("no such run")
    cur = compute_metrics(run, store.answers(run_id), **filters)
    prev_id = previous_run_id(store, run)
    prev = compute_metrics(store.get_run(prev_id), store.answers(prev_id), **filters) if prev_id else None
    cur["delta"] = compare(cur, prev)
    return cur


def _d(value: Optional[float], unit: str = "", invert: bool = False) -> str:
    """Format a change: +2.5 pts. `invert` is for metrics where lower is better (rank, position)."""
    if value is None or abs(value) < 0.05:
        return ""
    good = (value < 0) if invert else (value > 0)
    return f" ({'▲' if good else '▼'} {value:+g}{unit})"


def _v(value: Any, suffix: str = "") -> str:
    return "–" if value is None else f"{value}{suffix}"


def summary_lines(m: dict[str, Any], actions: int = 5) -> list[str]:
    """The report's opening in plain language: where you stand, what holds you back, what to do first.
    Every sentence is derived from a number in `m`; nothing is said when the data does not support it."""
    t, o = m["target"], m["overall"]
    you = o.get(t) or {}
    if not m["totals"]["eligible"] or not you:
        return ["No ranked answers in this run."]
    n_brands, rank = len(m["ranking"]), m.get("target_rank")
    leader = m.get("leader")
    ci = you.get("visibility_ci")
    lines = [f"**{t} ranks {rank} of {n_brands}.** It is named in {you.get('visibility')}% of "
             f"{m['totals']['eligible']} answers" + (f" (95% range {ci[0]}–{ci[1]}%)" if ci else "") + "."]
    if leader and leader != t:
        lv = (o.get(leader) or {}).get("visibility")
        lines.append(f"{leader} leads with {lv}%.")
    if you.get("recommendation_rate") is not None:
        lines.append(f"Engines put {t} forward as an option in {you['recommendation_rate']}% of answers"
                     + (f" and single it out as the best choice in {you['top_pick_rate']}%." if you.get("top_pick_rate") else "."))
    levels = [r for r in (m.get("funnel") or {}).get("levels", []) if r["visibility"] is not None]
    if len(levels) >= 2:
        lo, hi = min(levels, key=lambda r: r["visibility"]), max(levels, key=lambda r: r["visibility"])
        if hi["visibility"] - lo["visibility"] >= 10:
            lines.append(f"By question type it is strongest on {hi['name']} questions ({hi['visibility']}%) and weakest "
                         f"on {lo['name']} ones ({lo['visibility']}%).")
    eng = [p for p in m.get("providers") or [] if p.get("target_visibility") is not None and p.get("ok")]
    if len(eng) >= 2:
        best, worst = max(eng, key=lambda p: p["target_visibility"]), min(eng, key=lambda p: p["target_visibility"])
        if best["target_visibility"] - worst["target_visibility"] >= 10:
            lines.append(f"By engine: best on {best['label']} ({best['target_visibility']}%), weakest on "
                         f"{worst['label']} ({worst['target_visibility']}%).")
        memory = [p for p in eng if p.get("grounded_pct") is not None and p["grounded_pct"] < 70]
        if memory:
            lines.append("Note: " + ", ".join(f"{p['label']} searched the web in only {p['grounded_pct']}% of answers"
                                              for p in memory) + "; the rest come from what the model learned in training.")
    if you.get("low_sample"):
        lines.append("The sample is small, so treat these numbers as indicative.")
    lines = [" ".join(lines)]
    acts = (m.get("actions") or [])[:actions]
    if acts:
        lines += ["", "**What to do first:**", ""] + [f"{i}. {a['title']}" for i, a in enumerate(acts, start=1)]
    return lines


def markdown_report(m: dict[str, Any], top: int = 10) -> str:
    t = m["target"]
    you = m["overall"].get(t) or {}
    delta = m.get("delta") or {}
    dy = (delta.get("brands") or {}).get(t) or {}
    run = m["run"]
    out = [f"# AI visibility report: {t}", "",
           f"Run `{run['id']}` · {run.get('started_at', '')[:16].replace('T', ' ')} · "
           f"{m['totals']['eligible']} ranked answers from {m['totals']['providers']} engine(s), "
           f"{m['totals']['prompts']} prompt(s)."]
    if delta:
        out.append(f"Compared with run `{delta['previous_run']['id']}` ({(delta['previous_run'].get('started_at') or '')[:10]}).")
    out += ["", "## Summary", ""] + summary_lines(m)
    ci = you.get("visibility_ci")
    out += ["", "## Where you stand", "",
            "| Metric | Value |", "|---|---|",
            f"| Rank | {_v(m.get('target_rank'))} of {len(m['ranking'])}{_d(delta.get('target_rank'), '', invert=True)} |",
            f"| Recommended | {_v(you.get('recommendation_rate'), '%')}{_d(dy.get('recommendation_rate'), ' pts')} of answers put you forward as an option |",
            f"| Top pick | {_v(you.get('top_pick_rate'), '%')} of answers single you out as the best choice |",
            f"| From live search / from memory | {_v(you.get('visibility_search'), '%')} / {_v(you.get('visibility_memory'), '%')} |",
            f"| Visibility | {_v(you.get('visibility'), '%')}{_d(dy.get('visibility'), ' pts')}"
            + (f" · 95% range {ci[0]}–{ci[1]}%" if ci else "") + " |",
            f"| Share of voice | {_v(you.get('share_of_voice'), '%')}{_d(dy.get('share_of_voice'), ' pts')} |",
            f"| Average position | {_v(you.get('avg_position'))}{_d(dy.get('avg_position'), '', invert=True)} |",
            f"| Sentiment (0–100) | {_v(you.get('sentiment'))}{_d(dy.get('sentiment'))} |",
            f"| Citation share | {_v(you.get('citation_share'), '%')}{_d(dy.get('citation_share'), ' pts')} |"]
    if delta and dy.get("visibility") is not None and not dy.get("significant"):
        out.append("\nThe visibility change is within the margin of error of the two samples.")

    out += ["", "## Ranking", "", "| # | Brand | Visibility | Share of voice | Position | Sentiment |", "|---|---|---|---|---|---|"]
    for i, name in enumerate(m["ranking"][:top], start=1):
        s = m["overall"][name]
        d = (delta.get("brands") or {}).get(name) or {}
        mark = " **(you)**" if name == t else ""
        out.append(f"| {i} | {name}{mark} | {_v(s['visibility'], '%')}{_d(d.get('visibility'), ' pts')} | "
                   f"{_v(s['share_of_voice'], '%')} | {_v(s['avg_position'])} | {_v(s['sentiment'])} |")

    out += ["", "## Engines", "", "| Engine | Your visibility | Your rank | Answers | Errors |", "|---|---|---|---|---|"]
    for p in m["providers"]:
        d = (delta.get("engines") or {}).get(p["id"]) or {}
        out.append(f"| {p['label']} | {_v(p.get('target_visibility'), '%')}{_d(d.get('target_visibility'), ' pts')} | "
                   f"{_v(p.get('target_rank'))} | {p['ok']} | {p['errors']} |")

    for dim, rows in (m.get("segments") or {}).items():
        out += ["", f"## By {dim}", "", f"| {dim.title()} | Visibility | Rank | Leader | Answers |", "|---|---|---|---|---|"]
        for r in rows:
            out.append(f"| {r['name']} | {_v(r['visibility'], '%')} | {_v(r['target_rank'])} | {_v(r['leader'])} | {r['answers']} |")

    if m["prompt_gaps"]:
        out += ["", "## Prompt gaps", "", "Questions where competitors are recommended and you are not.", ""]
        for g in m["prompt_gaps"][:top]:
            comps = ", ".join(c["brand"] for c in g["competitors"][:3])
            out.append(f"- **{g['text']}** — missing on {len(g['missing_engines'])} engine(s); named instead: {comps}")
    if m["source_gaps"]:
        out += ["", "## Source gaps", "", "| Source | Type | Gap answers | Avg. citation position | Recommends |", "|---|---|---|---|---|"]
        for s in m["source_gaps"][:top]:
            out.append(f"| {s['domain']} | {s['category']} | {s['gap_answers']} | {_v(s.get('position'))} | {', '.join(s['competitors'][:3])} |")

    fan = (m.get("fanout") or {})
    if fan.get("queries"):
        out += ["", "## Searches the engines ran", "",
                f"{fan['total']} distinct web searches were run to answer your prompts.", "",
                "| Search query | Times | Engines | Your site cited |", "|---|---|---|---|"]
        for q in fan["queries"][:top]:
            out.append(f"| {q['query']} | {q['count']} | {len(q['providers'])} | {'yes' if q['target_cited'] else 'no'} |")
    social = (m.get("social") or {}).get("channels") or []
    if social:
        out += ["", "## Social and community channels cited", "", "| Platform | Channel | Citations | Gap answers |", "|---|---|---|---|"]
        for s in social[:top]:
            out.append(f"| {s['platform']} | {s['channel']} | {s['citations']} | {s['gap_answers']} |")
    shop = m.get("shopping") or {}
    if shop.get("products"):
        out += ["", "## Product cards shown in answers", "",
                f"{shop['answers_with_products']} answer(s) showed product cards; {shop['target_products']} card(s) were yours.", "",
                "| Product | Brand | Shown | Avg. slot | Price |", "|---|---|---|---|---|"]
        for p in shop["products"][:top]:
            price = f"{p['price']} {p['currency'] or ''}".strip() if p.get("price") is not None else "–"
            out.append(f"| {p['title']} | {p['brand']} | {p['count']} | {p['position']} | {price} |")
    if shop.get("ads"):
        out += ["", "Ads shown: " + ", ".join(f"{a['title']} ({a['merchant'] or a['brand']}, {a['count']}x)" for a in shop["ads"][:top])]

    objections = (m.get("objections") or {}).get(t) or []
    if objections:
        out += ["", "## Objections raised against you", ""]
        for o in objections[:top]:
            out.append(f"- \"{o['objection']}\" — {o['count']} answer(s), {len(o['providers'])} engine(s)")
    facts = [f for f in (m.get("facts") or []) if f["checked"]]
    if facts:
        out += ["", "## Fact check", "", "| Fact | Supported | Contradicted | Example of a wrong claim |", "|---|---|---|---|"]
        for f in facts:
            ex = f["claims"][0]["claim"] if f["claims"] else ""
            out.append(f"| {f['fact']} | {f['supported']} | {f['contradicted']} | {ex} |")

    if delta and (delta.get("gaps_closed") or delta.get("gaps_opened") or delta.get("new_sources")):
        names = {p["prompt_id"]: p["text"] for p in m["prompts"]}
        out += ["", "## What changed", ""]
        out += [f"- Gap closed: {names.get(g, g)}" for g in delta["gaps_closed"][:top]]
        out += [f"- New gap: {names.get(g, g)}" for g in delta["gaps_opened"][:top]]
        if delta["new_sources"]:
            out.append("- New sources cited: " + ", ".join(delta["new_sources"][:10]))

    if m["actions"]:
        out += ["", "## What to do next", ""]
        for i, a in enumerate(m["actions"][:top], start=1):
            out.append(f"{i}. **[{a['priority']}] {a['title']}** ({a['type']}). {a['detail']}")
    usage = m.get("usage") or {}
    if usage.get("cost_usd") is not None:
        out += ["", f"Run cost: ${usage['cost_usd']:.4f} (as reported by providers)."]
    return "\n".join(out) + "\n"


def check_alerts(m: dict[str, Any], *, visibility_drop: float = 5.0, rank_drop: int = 1,
                 sentiment_drop: float = 10.0) -> list[str]:
    """Reasons to alert, comparing a run with the previous one. Empty list = nothing to report.

    Visibility and rank changes only count when a brand's visibility moved by more than the
    margin of error, so a noisy small sample does not page anyone."""
    delta = m.get("delta")
    alerts: list[str] = []
    t = m["target"]
    if not delta:
        return alerts
    dy = (delta.get("brands") or {}).get(t) or {}
    v = dy.get("visibility")
    if v is not None and v <= -abs(visibility_drop) and dy.get("significant"):
        alerts.append(f"Visibility fell {abs(v):g} pts to {m['overall'][t]['visibility']}%.")
    r = delta.get("target_rank")
    moved = any(d.get("significant") for d in (delta.get("brands") or {}).values())
    if r is not None and r >= rank_drop and moved:  # rank shuffles inside the noise do not count
        alerts.append(f"Rank dropped {int(r)} place(s) to #{m.get('target_rank')}.")
    s = dy.get("sentiment")
    if s is not None and s <= -abs(sentiment_drop):
        alerts.append(f"Sentiment fell {abs(s):g} points to {m['overall'][t]['sentiment']}.")
    for name, d in (delta.get("brands") or {}).items():
        if name != t and d.get("significant") and (d.get("visibility") or 0) >= abs(visibility_drop) * 2:
            alerts.append(f"{name} gained {d['visibility']:g} pts of visibility.")
    wrong = [f for f in (m.get("facts") or []) if f["contradicted"] >= 3]
    if wrong:
        alerts.append(f"{len(wrong)} fact(s) are contradicted in 3 or more answers, e.g. \"{wrong[0]['fact'][:80]}\".")
    return alerts


def send_webhook(url: str, m: dict[str, Any], alerts: list[str]) -> int:
    """POST a small JSON summary (Slack-compatible `text` plus fields) to an https webhook."""
    if not url.lower().startswith("https://"):
        raise ValueError("webhook URL must be https")
    t = m["target"]
    you = m["overall"].get(t) or {}
    lines = [f"*AI visibility: {t}* — rank {m.get('target_rank')} of {len(m['ranking'])}, "
             f"visibility {you.get('visibility')}%"] + [f"• {a}" for a in alerts]
    body = json.dumps({"text": "\n".join(lines), "run_id": m["run"]["id"], "target": t,
                       "rank": m.get("target_rank"), "visibility": you.get("visibility"), "alerts": alerts}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 - https enforced above
        return r.status


# -- HTML and email -------------------------------------------------------------------------------
_CSS = ("body{font:15px/1.5 -apple-system,Segoe UI,Helvetica,Arial,sans-serif;color:#1c1e21;max-width:860px;"
        "margin:24px auto;padding:0 16px}h1{font-size:24px}h2{font-size:18px;margin-top:28px;border-bottom:1px solid #e3e5e8;"
        "padding-bottom:4px}table{border-collapse:collapse;width:100%;margin:8px 0}th,td{border:1px solid #e3e5e8;"
        "padding:6px 9px;text-align:left;font-size:14px}th{background:#f5f6f8}code{background:#f0f1f3;padding:1px 4px;"
        "border-radius:3px}")
