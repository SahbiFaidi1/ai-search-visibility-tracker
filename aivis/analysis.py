"""Deterministic text analysis: brand mentions, positions, citations and source categories."""
from __future__ import annotations

import re
from typing import Iterable, Optional
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode

from .models import Answer, Brand, Citation, Mention

_URL_RE = re.compile(r"https?://[^\s<>\"'\)\]\}]+", re.IGNORECASE)
_TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "ref", "srsltid"}

# Source categories, in the spirit of Peec's source types. "you" and "competitor" are
# resolved from the configured brand domains; the rest from these lists.
SOURCE_CATEGORIES = ["you", "competitor", "ugc", "social", "video", "reference", "review",
                     "news", "institutional", "editorial"]

_CATEGORY_DOMAINS: dict[str, set[str]] = {
    "ugc": {"reddit.com", "quora.com", "stackexchange.com", "stackoverflow.com", "news.ycombinator.com",
            "medium.com", "substack.com", "dev.to", "producthunt.com", "indiehackers.com", "gutefrage.net",
            "tripadvisor.com", "community.openai.com", "discord.com"},
    "social": {"linkedin.com", "x.com", "twitter.com", "facebook.com", "instagram.com", "tiktok.com",
               "threads.net", "bsky.app", "pinterest.com", "xing.com"},
    "video": {"youtube.com", "youtu.be", "vimeo.com", "twitch.tv"},
    "reference": {"wikipedia.org", "wikidata.org", "britannica.com", "crunchbase.com", "pitchbook.com",
                  "dealroom.co", "cbinsights.com", "tracxn.com", "github.com", "investopedia.com",
                  "statista.com", "openvc.app", "signal.nfx.com", "wellfound.com"},
    "review": {"g2.com", "capterra.com", "trustpilot.com", "getapp.com", "softwareadvice.com",
               "trustradius.com", "glassdoor.com", "kununu.com", "yelp.com", "consumerreports.org",
               "clutch.co", "gartner.com", "forrester.com", "sifted.eu/rankings"},
    "news": {"techcrunch.com", "sifted.eu", "reuters.com", "bloomberg.com", "ft.com", "wsj.com",
             "nytimes.com", "theverge.com", "wired.com", "forbes.com", "businessinsider.com", "cnbc.com",
             "handelsblatt.com", "faz.net", "sueddeutsche.de", "spiegel.de", "zeit.de", "welt.de",
             "gruenderszene.de", "t3n.de", "eu-startups.com", "tech.eu", "venturebeat.com", "axios.com",
             "bbc.co.uk", "bbc.com", "theguardian.com", "economist.com", "cnn.com", "manager-magazin.de",
             "wiwo.de", "finance-magazin.de", "startupvalley.news", "deutsche-startups.de"},
}
_INSTITUTIONAL_SUFFIXES = (".gov", ".edu", ".gov.uk", ".ac.uk", ".europa.eu", ".bund.de", ".int")


def domain_of(url: str) -> str:
    try:
        host = urlparse(url).netloc.lower()
    except Exception:
        return ""
    host = host.split("@")[-1].split(":")[0]
    return host.removeprefix("www.")


def clean_url(url: str) -> str:
    """Strip tracking parameters (ChatGPT adds utm_source=chatgpt.com) and fragments."""
    try:
        p = urlparse(url)
        q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if k.lower() not in _TRACKING_PARAMS]
        return urlunparse(p._replace(query=urlencode(q), fragment=""))
    except Exception:
        return url


def _matches(domain: str, candidates: Iterable[str]) -> bool:
    return any(domain == c or domain.endswith("." + c) for c in candidates)


def classify_domain(domain: str, brands: list[Brand]) -> str:
    """Return the brand name whose domains match, or 'other'."""
    d = (domain or "").lower().removeprefix("www.")
    for b in brands:
        if _matches(d, b.domains):
            return b.name
    return "other"


def _path_rule_matches(rule: str, d: str, path: str) -> bool:
    """A rule like `sifted.eu/rankings` matches that domain (or a subdomain) and path prefix."""
    rd, _, rp = rule.partition("/")
    return (d == rd or d.endswith("." + rd)) and (path == "/" + rp or path.startswith("/" + rp.rstrip("/") + "/"))


def categorize_domain(domain: str, brands: list[Brand], overrides: Optional[dict[str, str]] = None,
                      url: Optional[str] = None) -> str:
    """Source type of a citation. Rules containing a path (`sifted.eu/rankings`) need `url` and win
    over plain domain rules; config overrides win over built-in lists."""
    d = (domain or "").lower().removeprefix("www.")
    path = (urlparse(url).path or "/").lower() if url else ""
    if path:
        for key, cat in (overrides or {}).items():
            if "/" in key and _path_rule_matches(key, d, path):
                return cat
        for cat, doms in _CATEGORY_DOMAINS.items():
            if any("/" in r and _path_rule_matches(r, d, path) for r in doms):
                return cat
    for key, cat in (overrides or {}).items():
        if "/" not in key and (d == key or d.endswith("." + key)):
            return cat
    owner = classify_domain(d, brands)
    if owner != "other":
        target = next((b for b in brands if b.is_target), None)
        return "you" if target and owner == target.name else "competitor"
    for cat, doms in _CATEGORY_DOMAINS.items():
        if _matches(d, [r for r in doms if "/" not in r]):
            return cat
    if d.endswith(_INSTITUTIONAL_SUFFIXES):
        return "institutional"
    return "editorial"


def _pattern(names: Iterable[str]) -> re.Pattern[str]:
    # Whole-word match, case-insensitive. Hyphens/spaces inside a name are
    # interchangeable so "Mercedes Benz" matches "Mercedes-Benz".
    parts = []
    for n in sorted(set(names), key=len, reverse=True):
        raw = [t for t in re.split(r"[\s\-]+", n.strip()) if t]
        if raw:
            joined = r"[\s\-]+".join(re.escape(t) for t in raw)
            # "Project A" in any case would also match "a project a team builds": keep such names exact.
            exact = any(len(t) <= 2 and t.isalpha() for t in raw)
            parts.append(joined if exact else f"(?i:{joined})")
    body = "|".join(parts) or r"(?!)"
    return re.compile(rf"(?<![\w])(?:{body})(?![\w])")


class MentionDetector:
    def __init__(self, brands: list[Brand]):
        self.brands = brands
        self._patterns = {b.name: _pattern(b.all_names) for b in brands}

    def detect(self, text: str) -> list[Mention]:
        found: list[Mention] = []
        for brand in self.brands:
            matches = list(self._patterns[brand.name].finditer(text))
            if not matches:
                continue
            first = matches[0]
            start = max(0, first.start() - 100)
            end = min(len(text), first.end() + 140)
            snippet = text[start:end].replace("\n", " ").strip()
            found.append(Mention(brand=brand.name, count=len(matches), first_index=first.start(), position=0, snippet=snippet))
        found.sort(key=lambda m: m.first_index)
        for i, m in enumerate(found, start=1):
            m.position = i
        return found


def extract_inline_urls(text: str) -> list[Citation]:
    out: list[Citation] = []
    for raw in _URL_RE.findall(text or ""):
        url = raw.rstrip(".,;:!?*")
        dom = domain_of(url)
        if dom:
            out.append(Citation(url=url, domain=dom, kind="inline"))
    return out


def dedupe_citations(citations: Iterable[Citation]) -> list[Citation]:
    """Keep one entry per URL; prefer the strongest kind (cited > retrieved > inline)."""
    rank = {"cited": 0, "retrieved": 1, "inline": 2}
    best: dict[str, Citation] = {}
    for c in citations:
        if not c.url:
            continue
        url = clean_url(c.url)
        key = url.rstrip("/")
        cur = best.get(key)
        if cur is None or rank.get(c.kind, 9) < rank.get(cur.kind, 9):
            best[key] = Citation(url=url, domain=c.domain, title=c.title or (cur.title if cur else ""), kind=c.kind)
        elif c.title and not cur.title:
            cur.title = c.title
    return list(best.values())


def enrich_answer(answer: Answer, brands: list[Brand], overrides: Optional[dict[str, str]] = None) -> dict:
    """Compute mentions and normalised, categorised citations for an answer."""
    detector = MentionDetector(brands)
    mentions = detector.detect(answer.text or "")
    cites = dedupe_citations([*answer.citations, *extract_inline_urls(answer.text or "")])
    return {
        "mentions": [m.to_dict() for m in mentions],
        "citations": [{**c.to_dict(), "owner": classify_domain(c.domain, brands),
                       "category": categorize_domain(c.domain, brands, overrides, c.url)} for c in cites],
    }
