"""Run-over-run comparison, Markdown reports and alerts."""
from __future__ import annotations

import html
import json
import re
import smtplib
import ssl
import urllib.request
from email.message import EmailMessage
from typing import Any, Optional

from .metrics import compare, compute_metrics
from .store import Store


def previous_run_id(store: Store, run: dict[str, Any]) -> Optional[str]:
    """The latest finished run for the same brand that started before `run`."""
    runs = store.list_runs()  # newest first
    idx = next((i for i, r in enumerate(runs) if r["id"] == run["id"]), None)
    if idx is None:
        return None
    return next((r["id"] for r in runs[idx + 1:]
                 if r.get("brand") == run.get("brand") and r["status"] in ("done", "aborted")), None)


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
    if you.get("low_sample"):
        out.append("\n> Small sample: fewer than 10 ranked answers. Treat the numbers as indicative; add prompts or repeats.")
    ci = you.get("visibility_ci")
    out += ["", "## Where you stand", "",
            "| Metric | Value |", "|---|---|",
            f"| Rank | {_v(m.get('target_rank'))} of {len(m['ranking'])}{_d(delta.get('target_rank'), '', invert=True)} |",
            f"| Recommended | {_v(you.get('recommendation_rate'), '%')}{_d(dy.get('recommendation_rate'), ' pts')} of answers put you forward as an option |",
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


def _inline(text: str) -> str:
    s = html.escape(text, quote=False)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", s)


def html_report(markdown: str, title: str = "AI visibility report") -> str:
    """Render the subset of Markdown that `markdown_report` produces. All text is escaped."""
    out: list[str] = []
    lines = markdown.splitlines()
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("#"):
            level = min(len(ln) - len(ln.lstrip("#")), 3)
            out.append(f"<h{level}>{_inline(ln.lstrip('#').strip())}</h{level}>")
        elif ln.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            body = [r for r in rows[1:] if not all(set(c) <= set("-: ") for c in r)]
            out.append("<table><thead><tr>" + "".join(f"<th>{_inline(c)}</th>" for c in rows[0]) + "</tr></thead><tbody>"
                       + "".join("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in r) + "</tr>" for r in body) + "</tbody></table>")
            continue
        elif re.match(r"^(- |\d+\. )", ln):
            tag = "ul" if ln.startswith("- ") else "ol"
            items = []
            while i < len(lines) and re.match(r"^(- |\d+\. )", lines[i]):
                item = re.sub(r"^(- |\d+\. )", "", lines[i])
                items.append(f"<li>{_inline(item)}</li>")
                i += 1
            out.append(f"<{tag}>{''.join(items)}</{tag}>")
            continue
        elif ln.strip():
            out.append(f"<p>{_inline(ln)}</p>")
        i += 1
    return (f"<!doctype html><html><head><meta charset=\"utf-8\"><title>{html.escape(title)}</title>"
            f"<style>{_CSS}</style></head><body>{''.join(out)}</body></html>")


def send_email(to: list[str], subject: str, markdown: str, *, host: str, port: int = 587, user: Optional[str] = None,
               password: Optional[str] = None, sender: Optional[str] = None, smtp: Any = None) -> None:
    """Send the report as a multipart (text + HTML) message. The connection is always encrypted:
    implicit TLS on port 465, STARTTLS otherwise; it refuses to continue without it."""
    if not to or any("@" not in a or re.search(r"[\r\n,;<>]", a) for a in to):
        raise ValueError("give one or more plain email addresses")
    msg = EmailMessage()
    msg["Subject"] = " ".join(subject.split())
    msg["From"] = sender or user or ""
    msg["To"] = ", ".join(to)
    if not msg["From"]:
        raise ValueError("set SMTP_FROM (or SMTP_USER) as the sender address")
    msg.set_content(markdown)
    msg.add_alternative(html_report(markdown, subject), subtype="html")
    ctx = ssl.create_default_context()
    if smtp is not None:  # injected in tests
        client = smtp
    elif int(port) == 465:
        client = smtplib.SMTP_SSL(host, int(port), timeout=30, context=ctx)
    else:
        client = smtplib.SMTP(host, int(port), timeout=30)
        client.starttls(context=ctx)
    try:
        if user and password:
            client.login(user, password)
        client.send_message(msg)
    finally:
        client.quit()
