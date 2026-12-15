"""AI crawler analytics from your own web server logs.

Reads access logs (Apache / nginx combined format, or JSON lines as exported by Cloudflare,
Vercel, CloudFront and most log drains) and reports which AI bots visit, what they read and
which requests fail. Everything stays on your machine.
"""
from __future__ import annotations

import gzip
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

from .bots import KINDS, classify

_COMBINED = re.compile(
    r'\[(?P<time>[^\]]+)\]\s+"(?:(?P<method>[A-Z]+)\s+)?(?P<path>\S+)[^"]*"\s+(?P<status>\d{3})\s+\S+'
    r'(?:\s+"(?P<ref>[^"]*)"\s+"(?P<ua>[^"]*)")?')
_MONTHS = {m: i for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), start=1)}
_UA_KEYS = ("user_agent", "userAgent", "ua", "ClientRequestUserAgent", "http_user_agent", "cs(User-Agent)", "clientUserAgent")
_PATH_KEYS = ("path", "uri", "url", "request_uri", "ClientRequestURI", "cs-uri-stem", "requestPath")
_STATUS_KEYS = ("status", "status_code", "statusCode", "EdgeResponseStatus", "sc-status", "responseStatusCode")
_REF_KEYS = ("referer", "referrer", "ClientRequestReferer", "http_referer", "cs(Referer)", "requestReferer")
_TIME_KEYS = ("timestamp", "time", "date", "EdgeStartTimestamp", "@timestamp")


def _open(path: Path) -> Iterator[str]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as f:  # type: ignore[operator]
        yield from f


def _day(raw: Any) -> str:
    s = str(raw or "")
    m = re.match(r"(\d{2})/([A-Za-z]{3})/(\d{4})", s)  # 10/Oct/2026:13:55:36 +0000
    if m and m.group(2) in _MONTHS:
        return f"{m.group(3)}-{_MONTHS[m.group(2)]:02d}-{m.group(1)}"
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    return m.group(1) if m else ""


def parse_line(line: str) -> Optional[dict[str, Any]]:
    line = line.strip()
    if not line:
        return None
    if line.startswith("{"):
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            return None

        def first(keys: Iterable[str]) -> Any:
            return next((d[k] for k in keys if d.get(k) not in (None, "")), None)
        ua, path = first(_UA_KEYS), first(_PATH_KEYS)
        if not ua or not path:
            return None
        try:
            status = int(first(_STATUS_KEYS) or 0)
        except (TypeError, ValueError):
            status = 0
        return {"ua": str(ua), "path": str(path), "status": status, "day": _day(first(_TIME_KEYS)),
                "referrer": str(first(_REF_KEYS) or "")}
    m = _COMBINED.search(line)
    if not m or not m.group("ua"):
        return None
    return {"ua": m.group("ua"), "path": m.group("path"), "status": int(m.group("status")), "day": _day(m.group("time")),
            "referrer": "" if (m.group("ref") or "-") == "-" else m.group("ref")}


def analyse_logs(lines: Iterable[str], top: int = 15) -> dict[str, Any]:
    bots: dict[str, dict[str, Any]] = {}
    paths: dict[str, dict[str, Any]] = {}
    errors: Counter = Counter()
    days: dict[str, Counter] = defaultdict(Counter)
    total = parsed = 0
    for line in lines:
        total += 1
        rec = parse_line(line)
        if not rec:
            continue
        parsed += 1
        hit = classify(rec["ua"])
        if not hit:
            continue
        bot, operator, kind = hit
        path = rec["path"].split("?")[0] or "/"
        b = bots.setdefault(bot, {"bot": bot, "operator": operator, "kind": kind, "hits": 0, "errors": 0,
                                  "pages": set(), "first_day": rec["day"], "last_day": rec["day"]})
        b["hits"] += 1
        b["pages"].add(path)
        if rec["day"]:
            b["first_day"] = min(b["first_day"] or rec["day"], rec["day"])
            b["last_day"] = max(b["last_day"] or rec["day"], rec["day"])
            days[rec["day"]][kind] += 1
        p = paths.setdefault(path, {"path": path, "hits": 0, "bots": Counter(), "kinds": Counter()})
        p["hits"] += 1
        p["bots"][bot] += 1
        p["kinds"][kind] += 1
        if rec["status"] >= 400:
            b["errors"] += 1
            errors[(path, rec["status"], bot)] += 1

    bot_rows = sorted(({**b, "pages": len(b["pages"])} for b in bots.values()), key=lambda b: -b["hits"])
    by_kind = {k: sum(b["hits"] for b in bot_rows if b["kind"] == k) for k in KINDS}
    path_rows = [{"path": p["path"], "hits": p["hits"], "bots": [n for n, _ in p["bots"].most_common(4)],
                  "kinds": dict(p["kinds"])} for p in sorted(paths.values(), key=lambda p: -p["hits"])[:top]]
    return {
        "lines": total, "parsed": parsed, "ai_hits": sum(b["hits"] for b in bot_rows),
        "by_kind": by_kind, "bots": bot_rows, "top_pages": path_rows,
        "errors": [{"path": k[0], "status": k[1], "bot": k[2], "hits": n} for k, n in errors.most_common(top)],
        "days": [{"day": d, **{k: c.get(k, 0) for k in KINDS}} for d, c in sorted(days.items())],
        "note": "Bots are identified by user agent, which can be spoofed. Verify IP ranges at your CDN for exact numbers.",
    }


def analyse_files(paths: list[str | Path], top: int = 15) -> dict[str, Any]:
    def lines() -> Iterator[str]:
        for p in paths:
            yield from _open(Path(p))
    return analyse_logs(lines(), top)
