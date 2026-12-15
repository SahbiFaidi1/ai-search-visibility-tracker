"""Traffic from AI assistants, and Google pages that are never cited.

Three sources, all optional and all read-only:

- your access logs: visits whose referrer (or utm_source) is an AI assistant
- CSV exports from GA4 (Traffic acquisition / Landing page) and Search Console (Pages)
- the GA4 Data API and Search Console API, with a Google service account
  (`pip install "aivis[google]"`, credentials file named by GOOGLE_APPLICATION_CREDENTIALS)

Nothing is uploaded anywhere; the API calls only read your own properties.
"""
from __future__ import annotations

import csv
import io
import json
import os
import urllib.request
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Optional
from urllib.parse import parse_qs, quote, urlparse

from .logs import parse_line

# referrer host (or utm_source value) -> assistant
AI_REFERRERS = {
    "chatgpt.com": "ChatGPT", "chat.openai.com": "ChatGPT", "openai.com": "ChatGPT",
    "perplexity.ai": "Perplexity", "gemini.google.com": "Gemini", "bard.google.com": "Gemini",
    "copilot.microsoft.com": "Copilot", "copilot.com": "Copilot", "claude.ai": "Claude",
    "chat.mistral.ai": "Le Chat", "grok.com": "Grok", "x.ai": "Grok", "meta.ai": "Meta AI",
    "chat.deepseek.com": "DeepSeek", "you.com": "You.com", "phind.com": "Phind", "poe.com": "Poe",
    "duck.ai": "Duck.ai", "kagi.com": "Kagi",
}
Post = Callable[[str, dict[str, Any], str], dict[str, Any]]


def classify_referrer(value: Optional[str]) -> Optional[str]:
    """Assistant name for a referrer URL, host or utm_source value; None for everything else."""
    v = (value or "").strip().lower()
    if not v or v in ("-", "(direct)", "(not set)"):
        return None
    host = (urlparse(v).netloc if "://" in v else v.split("/")[0]).split(":")[0].removeprefix("www.")
    host = host.split(" ")[0]
    for dom, name in AI_REFERRERS.items():
        if host == dom or host.endswith("." + dom):
            return name
    return None


def _result(visits: dict[str, Counter], days: dict[str, Counter], total: int, source: str, top: int) -> dict[str, Any]:
    by_engine: Counter = Counter()
    for c in visits.values():
        by_engine.update(c)
    pages = sorted(({"page": p, "visits": sum(c.values()), "engines": dict(c.most_common())} for p, c in visits.items()),
                   key=lambda r: -r["visits"])
    ai = sum(by_engine.values())
    return {"source": source, "total_visits": total, "ai_visits": ai,
            "ai_share": round(100 * ai / total, 2) if total else None,
            "by_engine": dict(by_engine.most_common()), "pages": pages[:top],
            "days": [{"day": d, **dict(c)} for d, c in sorted(days.items()) if d]}


def referrals_from_logs(lines: Iterable[str], top: int = 20) -> dict[str, Any]:
    visits: dict[str, Counter] = defaultdict(Counter)
    days: dict[str, Counter] = defaultdict(Counter)
    total = 0
    for line in lines:
        rec = parse_line(line)
        if not rec:
            continue
        total += 1
        path, _, query = rec["path"].partition("?")
        engine = classify_referrer(rec.get("referrer"))
        if not engine and query:
            engine = classify_referrer((parse_qs(query).get("utm_source") or [""])[0])
        if engine:
            visits[path or "/"][engine] += 1
            days[rec["day"]][engine] += 1
    return _result(visits, days, total, "logs", top)


# -- CSV exports ---------------------------------------------------------------------------------
def read_csv(path: str | Path) -> list[dict[str, str]]:
    """GA4 exports start with `#` comment lines and may carry a BOM; Search Console exports do not."""
    text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    body = "\n".join(ln for ln in text.splitlines() if ln.strip() and not ln.startswith("#"))
    return [{(k or "").strip(): (v or "").strip() for k, v in row.items()} for row in csv.DictReader(io.StringIO(body))]


def _col(row: dict[str, str], names: Iterable[str]) -> Optional[str]:
    low = {k.lower(): k for k in row}
    return next((low[n] for n in names if n in low), None)


def _num(v: Any) -> float:
    try:
        return float(str(v).replace(",", "").replace("%", "") or 0)
    except ValueError:
        return 0.0


_SOURCE_COLS = ("session source", "session source / medium", "session source/medium", "source", "first user source",
                "page referrer", "source / medium", "sessionsource")
_PAGE_COLS = ("landing page + query string", "landing page", "page path and screen class", "page path", "page",
              "landingpageplusquerystring", "top pages")
_VISIT_COLS = ("sessions", "engaged sessions", "views", "total users", "active users", "users", "clicks")


def referrals_from_rows(rows: list[dict[str, Any]], top: int = 20, source: str = "ga4") -> dict[str, Any]:
    visits: dict[str, Counter] = defaultdict(Counter)
    total = 0
    if not rows:
        return _result(visits, {}, 0, source, top)
    src, page, cnt = _col(rows[0], _SOURCE_COLS), _col(rows[0], _PAGE_COLS), _col(rows[0], _VISIT_COLS)
    if not src or not cnt:
        raise ValueError("The file needs a source column (e.g. 'Session source') and a count column (e.g. 'Sessions').")
    for r in rows:
        n = int(_num(r.get(cnt)))
        total += n
        engine = classify_referrer(str(r.get(src, "")).split(" / ")[0])
        if engine and n:
            visits[(r.get(page) if page else None) or "(all pages)"][engine] += n
    return _result(visits, {}, total, source, top)


def gsc_pages_from_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not rows:
        return []
    page = _col(rows[0], ("top pages", "page", "pages", "url", "landing page"))
    if not page:
        raise ValueError("The file needs a page column (Search Console: Performance > Pages > Export).")
    cl, im, pos = (_col(rows[0], (n,)) for n in ("clicks", "impressions", "position"))
    out = [{"page": r[page], "clicks": int(_num(r.get(cl))) if cl else 0,
            "impressions": int(_num(r.get(im))) if im else 0,
            "position": round(_num(r.get(pos)), 1) if pos else None} for r in rows if r.get(page)]
    return sorted(out, key=lambda r: (-r["clicks"], -r["impressions"]))


def _norm(url: str) -> str:
    p = urlparse(url if "://" in url else "https://" + url.lstrip("/"))
    return (p.netloc.lower().removeprefix("www.") + p.path).rstrip("/")


def uncited_pages(gsc_pages: list[dict[str, Any]], answers: list[dict[str, Any]], top: int = 20) -> dict[str, Any]:
    """Pages Google sends visitors to that no AI answer in the run cited: the closest wins for citations."""
    cited: Counter = Counter()
    for a in answers:
        for c in a.get("citations") or []:
            cited[_norm(c["url"])] += 1
    rows = [{**p, "citations": cited.get(_norm(p["page"]), 0)} for p in gsc_pages]
    never = [r for r in rows if not r["citations"] and (r["clicks"] or r["impressions"])]
    return {"pages": len(rows), "cited": sum(1 for r in rows if r["citations"]), "uncited": never[:top],
            "cited_pages": sorted((r for r in rows if r["citations"]), key=lambda r: -r["citations"])[:top]}


# -- Google APIs ---------------------------------------------------------------------------------
SCOPES = ["https://www.googleapis.com/auth/analytics.readonly", "https://www.googleapis.com/auth/webmasters.readonly"]


def google_token() -> str:
    """Read-only access token from a service-account file. The file path comes from the environment; the
    token is never stored or printed."""
    path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if not path or not Path(path).is_file():
        raise RuntimeError("Set GOOGLE_APPLICATION_CREDENTIALS to the path of a Google service-account JSON file "
                           "and give that account Viewer access to the GA4 property / Search Console site.")
    try:
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account
    except ImportError as e:
        raise RuntimeError('Google API access needs: pip install "aivis[google]"') from e
    creds = service_account.Credentials.from_service_account_file(path, scopes=SCOPES)
    creds.refresh(Request())
    return creds.token


def _post(url: str, body: dict[str, Any], token: str) -> dict[str, Any]:
    if not url.startswith("https://"):
        raise ValueError("https only")
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 - https checked above
        return json.loads(r.read().decode())


def ga4_referrals(property_id: str, token: str, days: int = 28, post: Post = _post, top: int = 20) -> dict[str, Any]:
    pid = str(property_id).removeprefix("properties/")
    if not pid.isdigit():
        raise ValueError("GA4 property id must be numeric (Admin > Property settings).")
    data = post(f"https://analyticsdata.googleapis.com/v1beta/properties/{pid}:runReport", {
        "dateRanges": [{"startDate": f"{days}daysAgo", "endDate": "yesterday"}],
        "dimensions": [{"name": "sessionSource"}, {"name": "landingPagePlusQueryString"}],
        "metrics": [{"name": "sessions"}], "limit": 25000}, token)
    rows = [{"session source": r["dimensionValues"][0]["value"], "landing page": r["dimensionValues"][1]["value"],
             "sessions": r["metricValues"][0]["value"]} for r in data.get("rows") or []]
    return referrals_from_rows(rows, top, "ga4-api")


def gsc_pages(site: str, token: str, days: int = 28, post: Post = _post) -> list[dict[str, Any]]:
    end = date.today() - timedelta(days=2)
    data = post(f"https://www.googleapis.com/webmasters/v3/sites/{quote(site, safe='')}/searchAnalytics/query", {
        "startDate": str(end - timedelta(days=days)), "endDate": str(end), "dimensions": ["page"], "rowLimit": 5000}, token)
    return gsc_pages_from_rows([{"page": r["keys"][0], "clicks": r.get("clicks", 0), "impressions": r.get("impressions", 0),
                                 "position": r.get("position", 0)} for r in data.get("rows") or []])
