"""Page-change tracking: snapshot the pages engines cite and show what changed between snapshots.

When a page gains or loses citations, the first question is "did we change it?". `aivis pages snapshot`
stores the readable text of your cited pages; `aivis pages diff` compares the two latest snapshots of each.
Only the text is kept (no scripts, no markup), in the same SQLite file as the runs.
"""
from __future__ import annotations

import difflib
import hashlib
import re
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from .audit import BROWSER_UA, _Page, http_fetch
from .store import Store

MAX_TEXT = 60_000
Fetch = Callable[[str, str], tuple[int, dict[str, str], str, int]]


def extract(html: str) -> dict[str, Any]:
    p = _Page()
    try:
        p.feed(html or "")
    except Exception:
        pass
    text = "\n".join(t for t in (" ".join(x.split()) for x in p.text) if t)[:MAX_TEXT]
    return {"title": p.title, "description": p.meta.get("description", ""), "text": text, "words": len(text.split())}


def own_urls(store: Store, run_id: str, domains: list[str], limit: int = 40) -> list[str]:
    """Your own pages that the run's answers cited, most cited first, plus the homepage."""
    doms = [d.lower().removeprefix("www.") for d in domains]
    counts: dict[str, int] = {}
    for a in store.answers(run_id):
        for c in a["citations"]:
            host = (urlparse(c["url"]).netloc or "").lower().removeprefix("www.")
            if any(host == d or host.endswith("." + d) for d in doms):
                url = c["url"].split("#")[0]
                counts[url] = counts.get(url, 0) + 1
    urls = sorted(counts, key=lambda u: -counts[u])[:limit]
    home = f"https://{domains[0]}/" if domains else None
    if home and home not in urls and home.rstrip("/") not in urls:
        urls.append(home)
    return urls


def snapshot(store: Store, urls: list[str], fetch: Fetch = http_fetch) -> list[dict[str, Any]]:
    out = []
    for url in urls:
        status, _, body, _ = fetch(url, BROWSER_UA)
        page = extract(body) if status == 200 else {"title": "", "description": "", "text": "", "words": 0}
        digest = hashlib.sha256(page["text"].encode()).hexdigest()[:16] if status == 200 else ""
        prev = store.snapshots(url, 1)
        changed = bool(prev) and prev[0]["hash"] != digest
        store.save_snapshot(url, status, digest, page["title"], page["description"], page["words"], page["text"])
        out.append({"url": url, "status": status, "words": page["words"], "new": not prev, "changed": changed})
    return out


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text or "") if len(s.strip()) > 2]


def diff(old: dict[str, Any], new: dict[str, Any], limit: int = 8) -> dict[str, Any]:
    a, b = _sentences(old["text"]), _sentences(new["text"])
    added, removed = [], []
    for line in difflib.ndiff(a, b):
        if line.startswith("+ "):
            added.append(line[2:])
        elif line.startswith("- "):
            removed.append(line[2:])
    return {"url": new["url"], "from": old["fetched_at"], "to": new["fetched_at"],
            "changed": old["hash"] != new["hash"] or old["status"] != new["status"] or old["title"] != new["title"],
            "status": [old["status"], new["status"]], "words": [old["words"], new["words"]],
            "title": [old["title"], new["title"]] if old["title"] != new["title"] else None,
            "description": [old["description"], new["description"]] if old["description"] != new["description"] else None,
            "added": added[:limit], "removed": removed[:limit], "added_total": len(added), "removed_total": len(removed)}


def _cited(store: Store, run_id: Optional[str], url: str) -> Optional[int]:
    if not run_id:
        return None
    return sum(1 for a in store.answers(run_id) for c in a["citations"] if c["url"].split("#")[0] == url)


def changes(store: Store, url: Optional[str] = None, only_changed: bool = True) -> list[dict[str, Any]]:
    """Diff of the two latest snapshots per URL, with the citation count in the two latest runs."""
    runs = [r["id"] for r in store.list_runs() if r["status"] in ("done", "partial", "aborted")]
    latest, before = (runs + [None, None])[:2]
    out = []
    for u in ([url] if url else store.snapshot_urls()):
        snaps = store.snapshots(u, 2)
        if len(snaps) < 2:
            continue
        d = diff(snaps[1], snaps[0])
        if only_changed and not d["changed"]:
            continue
        d["citations"] = [_cited(store, before, u), _cited(store, latest, u)]
        out.append(d)
    return out
