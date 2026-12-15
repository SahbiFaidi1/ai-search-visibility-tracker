"""Site audit: can AI engines reach, find and read your site?

`aivis audit` requests a handful of public URLs on the brand's own domain, the way AI crawlers
do, and reports what would stop an engine from citing it:

  reachable   the homepage answers, quickly, and answers AI user agents the same as browsers
  findable    robots.txt rules per AI bot, sitemap, llms.txt
  readable    the content is in the HTML without JavaScript, with a title, description and headings
  structured  schema.org JSON-LD (Organization, FAQPage, Product...) that parses

Only GET requests to the domain you name; nothing is submitted or stored remotely.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from html.parser import HTMLParser
from typing import Any, Callable, Optional
from urllib.robotparser import RobotFileParser

from .bots import AI_BOTS

BROWSER_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
BOT_UA = "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; GPTBot/1.2; +https://openai.com/gptbot)"
MAX_BYTES = 2_000_000

# fetch(url, user_agent) -> (status, headers, body, milliseconds). status 0 = could not connect.
Fetch = Callable[[str, str], tuple[int, dict[str, str], str, int]]


def http_fetch(url: str, user_agent: str, timeout: int = 15) -> tuple[int, dict[str, str], str, int]:
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError("only http(s) URLs can be audited")
    req = urllib.request.Request(url, headers={"User-Agent": user_agent, "Accept": "text/html,*/*"})
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - scheme checked above
            body = r.read(MAX_BYTES).decode("utf-8", "replace")
            return r.status, {k.lower(): v for k, v in r.headers.items()}, body, int((time.perf_counter() - started) * 1000)
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, "", int((time.perf_counter() - started) * 1000)
    except Exception:
        return 0, {}, "", int((time.perf_counter() - started) * 1000)


class _Page(HTMLParser):
    """Pull out what an engine reads from raw HTML: title, meta, headings, JSON-LD, visible text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.meta: dict[str, str] = {}
        self.canonical = ""
        self.h1: list[str] = []
        self.jsonld: list[str] = []
        self.text: list[str] = []
        self.scripts = 0
        self._stack: list[str] = []
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        a = {k: (v or "") for k, v in attrs}
        if tag == "meta":
            name = (a.get("name") or a.get("property") or "").lower()
            if name:
                self.meta[name] = a.get("content", "")
        elif tag == "link" and "canonical" in a.get("rel", "").lower():
            self.canonical = a.get("href", "")
        elif tag == "script":
            self.scripts += 1
            self._stack.append("jsonld" if "ld+json" in a.get("type", "").lower() else "skip")
            self._buf = []
        elif tag in ("style", "noscript", "template", "svg"):
            self._stack.append("skip")
        elif tag in ("title", "h1"):
            self._stack.append(tag)
            self._buf = []

    def handle_endtag(self, tag: str) -> None:
        if not self._stack:
            return
        top = self._stack[-1]
        if tag == "script" and top in ("jsonld", "skip"):
            self._stack.pop()
            if top == "jsonld":
                self.jsonld.append("".join(self._buf))
        elif tag in ("style", "noscript", "template", "svg") and top == "skip":
            self._stack.pop()
        elif tag == top:
            self._stack.pop()
            value = " ".join("".join(self._buf).split())
            if tag == "title":
                self.title = value
            else:
                self.h1.append(value)

    def handle_data(self, data: str) -> None:
        top = self._stack[-1] if self._stack else ""
        if top in ("jsonld", "title", "h1"):
            self._buf.append(data)
        if top not in ("skip", "jsonld", "title") and data.strip():
            self.text.append(data.strip())


def _schema_types(blocks: list[str]) -> tuple[list[str], int]:
    types: list[str] = []
    invalid = 0

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            t = node.get("@type")
            for name in (t if isinstance(t, list) else [t]):
                if isinstance(name, str) and name not in types:
                    types.append(name)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    for block in blocks:
        try:
            walk(json.loads(block))
        except (json.JSONDecodeError, ValueError):
            invalid += 1
    return types, invalid


def _check(cid: str, group: str, level: str, title: str, detail: str, fix: str = "") -> dict[str, str]:
    return {"id": cid, "group": group, "level": level, "title": title, "detail": detail, "fix": fix if level != "pass" else ""}


def audit_site(domain: str, fetch: Fetch = http_fetch, pages: Optional[list[str]] = None) -> dict[str, Any]:
    """Audit https://<domain>. `pages` are extra paths or URLs to check for readability."""
    base = domain if domain.startswith(("http://", "https://")) else f"https://{domain}"
    base = base.rstrip("/")
    checks: list[dict[str, str]] = []

    # -- reachable ---------------------------------------------------------------------------
    status, headers, html, ms = fetch(base + "/", BROWSER_UA)
    if status == 0 or status >= 400:
        checks.append(_check("reachable", "reachable", "fail", "Homepage does not load",
                             f"GET {base}/ returned {status or 'no response'}.", "Fix the site before anything else."))
        return _result(base, checks, {})
    checks.append(_check("reachable", "reachable", "pass", "Homepage loads", f"{status} in {ms} ms."))
    checks.append(_check("speed", "reachable", "pass" if ms < 2500 else "warn", "Response time",
                         f"{ms} ms for the HTML.", "AI fetchers time out quickly. Aim for under 2.5 s server response."))
    b_status, _, b_html, _ = fetch(base + "/", BOT_UA)
    if b_status == 0 or b_status >= 400:
        checks.append(_check("bot_access", "reachable", "fail", "AI crawlers are blocked by the server",
                             f"A request with a GPTBot user agent got {b_status or 'no response'}, a browser got {status}.",
                             "A firewall or bot-protection rule (Cloudflare, WAF) is rejecting AI crawlers. Allow "
                             "the AI bots you want to be cited by."))
    elif len(b_html) < 0.5 * len(html):
        checks.append(_check("bot_access", "reachable", "warn", "AI crawlers get a different page",
                             f"The GPTBot response is {len(b_html)} bytes, the browser response {len(html)}.",
                             "Check for a bot challenge or stripped-down page served to crawlers."))
    else:
        checks.append(_check("bot_access", "reachable", "pass", "AI crawlers get the same page as browsers",
                             f"GPTBot user agent: {b_status}."))

    # -- findable: robots.txt, sitemap, llms.txt -------------------------------------------------
    r_status, _, robots, _ = fetch(base + "/robots.txt", BROWSER_UA)
    bots: list[dict[str, Any]] = []
    sitemaps: list[str] = []
    if r_status == 200 and robots.strip():
        rp = RobotFileParser()
        rp.parse(robots.splitlines())
        sitemaps = list(rp.site_maps() or [])
        named = {m.group(1).strip().lower() for m in re.finditer(r"(?im)^\s*user-agent\s*:\s*(.+?)\s*$", robots)}
        for token, operator, kind in AI_BOTS:
            bots.append({"bot": token, "operator": operator, "kind": kind, "allowed": rp.can_fetch(token, base + "/"),
                         "named": token.lower() in named})
        blocked = [b for b in bots if not b["allowed"]]
        hard = [b["bot"] for b in blocked if b["kind"] in ("search", "user")]
        if hard:
            checks.append(_check("robots", "findable", "fail", "robots.txt blocks AI search and user agents",
                                 "Blocked: " + ", ".join(hard) + ".",
                                 "These bots fetch pages to answer live questions. Blocking them removes you "
                                 "from those answers. Allow them in robots.txt."))
        elif blocked:
            checks.append(_check("robots", "findable", "warn", "robots.txt blocks AI training crawlers",
                                 "Blocked: " + ", ".join(b["bot"] for b in blocked) + ". Search and user agents are allowed.",
                                 "This is a valid choice. It keeps content out of training but can reduce how "
                                 "well models know your brand without searching."))
        else:
            checks.append(_check("robots", "findable", "pass", "robots.txt allows AI crawlers",
                                 f"All {len(bots)} known AI bots may fetch the homepage."))
    else:
        checks.append(_check("robots", "findable", "warn", "No robots.txt",
                             f"GET /robots.txt returned {r_status or 'no response'}. Crawlers assume everything is allowed.",
                             "Add a robots.txt that states your policy per AI bot and links your sitemap."))

    sm_url = sitemaps[0] if sitemaps else base + "/sitemap.xml"
    s_status, _, sitemap, _ = fetch(sm_url, BROWSER_UA)
    n_urls = len(re.findall(r"<loc>", sitemap or ""))
    if s_status == 200 and n_urls:
        checks.append(_check("sitemap", "findable", "pass", "Sitemap found", f"{sm_url} lists {n_urls} URL(s)."
                             + ("" if sitemaps else " It is not referenced in robots.txt.")))
    else:
        checks.append(_check("sitemap", "findable", "warn", "No usable sitemap",
                             f"{sm_url} returned {s_status or 'no response'} with {n_urls} URLs.",
                             "Publish an XML sitemap and reference it with a Sitemap: line in robots.txt."))

    l_status, l_headers, llms, _ = fetch(base + "/llms.txt", BROWSER_UA)
    if l_status == 200 and llms.strip() and "<html" not in llms[:500].lower():
        links = len(re.findall(r"\]\(https?://", llms))
        checks.append(_check("llms_txt", "findable", "pass", "llms.txt found", f"{len(llms.splitlines())} lines, {links} link(s)."))
    else:
        checks.append(_check("llms_txt", "findable", "warn", "No llms.txt",
                             "There is no /llms.txt.",
                             "Optional but cheap: a Markdown file that says what you do and links your key pages "
                             "(pricing, docs, about, comparisons). Some agents read it first."))

    # -- readable + structured, per page ------------------------------------------------------------
    page_reports = []
    targets = [(base + "/", html)]
    for extra in (pages or [])[:10]:
        url = extra if extra.startswith(("http://", "https://")) else base + "/" + extra.lstrip("/")
        p_status, _, p_html, _ = fetch(url, BROWSER_UA)
        targets.append((url, p_html if p_status == 200 else ""))
    for url, body in targets:
        page_reports.append(_page_report(url, body))
    home = page_reports[0]

    words = home["words"]
    if words < 50:
        checks.append(_check("no_js", "readable", "fail", "Content needs JavaScript to appear",
                             f"The raw HTML holds only {words} words of text ({home['scripts']} scripts).",
                             "Most AI crawlers do not run JavaScript. Server-render or pre-render the main content."))
    elif words < 150:
        checks.append(_check("no_js", "readable", "warn", "Little text in the HTML",
                             f"The raw HTML holds {words} words of text ({home['scripts']} scripts).",
                             "Engines quote text. If more content appears only after JavaScript runs, server-render "
                             "it; otherwise add a plain description of what you do, for whom, with facts and numbers."))
    else:
        checks.append(_check("no_js", "readable", "pass", "Content is in the HTML", f"{words} words readable without JavaScript."))
    robots_meta = (home["meta_robots"] + " " + headers.get("x-robots-tag", "")).lower()
    if "noindex" in robots_meta or "nosnippet" in robots_meta or "noai" in robots_meta:
        checks.append(_check("meta_robots", "readable", "fail", "Page tells engines not to use it",
                             f"robots directives: {robots_meta.strip()}.", "Remove noindex / nosnippet / noai from pages you want cited."))
    else:
        checks.append(_check("meta_robots", "readable", "pass", "No blocking robots directives", "No noindex, nosnippet or noai."))
    missing = [n for n, ok in (("title", home["title"]), ("meta description", home["description"]),
                               ("one h1", len(home["h1"]) == 1), ("canonical", home["canonical"])) if not ok]
    checks.append(_check("basics", "readable", "warn" if missing else "pass", "Title, description, heading, canonical",
                         ("Missing: " + ", ".join(missing) + ".") if missing else f"Title: \"{home['title'][:70]}\".",
                         "Engines use these to decide what a page is about and which URL to cite."))

    types = home["schema_types"]
    if home["schema_invalid"]:
        checks.append(_check("schema_valid", "structured", "fail", "Structured data does not parse",
                             f"{home['schema_invalid']} JSON-LD block(s) are invalid JSON.", "Fix the JSON-LD syntax."))
    if not types:
        checks.append(_check("schema", "structured", "warn", "No structured data",
                             "No schema.org JSON-LD on the homepage.",
                             "Add Organization (name, url, logo, sameAs links to your profiles) and, where they "
                             "fit, FAQPage, Product or Article markup."))
    else:
        has_org = any(t in types for t in ("Organization", "Corporation", "LocalBusiness", "SoftwareApplication", "Product"))
        checks.append(_check("schema", "structured", "pass" if has_org else "warn", "Structured data",
                             "Types: " + ", ".join(types[:8]) + ".",
                             "Add an Organization (or Product) entity with sameAs links so engines can tie "
                             "mentions of your name to your site."))

    return _result(base, checks, {"bots": bots, "pages": page_reports, "sitemap": sm_url if n_urls else None})


def _page_report(url: str, html: str) -> dict[str, Any]:
    p = _Page()
    try:
        p.feed(html or "")
    except Exception:
        pass
    types, invalid = _schema_types(p.jsonld)
    return {"url": url, "title": p.title, "description": p.meta.get("description", ""), "h1": p.h1,
            "canonical": p.canonical, "meta_robots": p.meta.get("robots", ""), "scripts": p.scripts,
            "words": len(" ".join(p.text).split()), "schema_types": types, "schema_invalid": invalid}


def _result(base: str, checks: list[dict[str, str]], extra: dict[str, Any]) -> dict[str, Any]:
    weights = {"pass": 1.0, "warn": 0.5, "fail": 0.0}
    score = round(100 * sum(weights[c["level"]] for c in checks) / len(checks)) if checks else 0
    return {"site": base, "score": score, "checks": checks,
            "summary": {lvl: sum(1 for c in checks if c["level"] == lvl) for lvl in ("pass", "warn", "fail")}, **extra}
