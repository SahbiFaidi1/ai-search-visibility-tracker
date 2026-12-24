"""`aivis setup example.com`: draft a complete config from a website.

Reads a few pages of the site, asks the analyst model to describe the brand (what it offers, for whom,
in which markets, verifiable facts, likely competitors), drafts a wide-to-niche prompt set with
`aivis suggest`, and writes config.yaml from the packaged example, so engines, analysis and storage
keep their defaults. Everything it writes is a draft for you to review; nothing is sent to an engine.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Optional

import yaml

from .audit import _Page, http_fetch
from .providers.base import Provider

PAGES = ("", "about", "about-us", "company", "pricing", "products", "services", "faq")
MAX_SITE_CHARS = 14000

_PROFILE = """You set up an AI-search visibility tracker for a brand. Here is text from its website {domain}:

\"\"\"
{site}
\"\"\"

Describe the brand as AI assistants' users would look for it. Return ONLY JSON:
{{
  "name": "<brand name as people write it>",
  "aliases": ["<other spellings, abbreviations or former names actually used>"],
  "description": "<1-2 sentences: what it offers, for whom, where. Plain, factual, no marketing words>",
  "category": "<the category a buyer would search for, e.g. 'project management software', 'running shoes', 'dentist in Lyon'>",
  "markets": ["<ISO 3166 country codes where it sells, most important first; empty if worldwide>"],
  "language": "<ISO 639-1 code of the main market's language>",
  "facts": ["<up to 8 short verifiable facts from the text: founding year, location, prices, numbers, key features>"],
  "competitors": [{{"name": "<direct alternative a buyer would compare>", "domain": "<its website>"}}]
}}
Rules: list up to 10 competitors of the same kind and size range in the same markets, real organisations only.
Do not invent facts that are not in the text; leave a list empty rather than guess."""


def _site_text(domain: str, fetch: Optional[Callable] = None, user_agent: str = "aivis-setup") -> tuple[str, list[str]]:
    fetch = fetch or http_fetch
    base = "https://" + re.sub(r"^https?://", "", domain).strip("/")
    chunks, seen, used = [], set(), []
    for path in PAGES:
        url = f"{base}/{path}" if path else base
        status, _, html, _ = fetch(url, user_agent)
        if status != 200 or not html:
            continue
        page = _Page()
        page.feed(html)
        text = " ".join(page.text)
        key = text[:400]
        if not text or key in seen:
            continue
        seen.add(key)
        used.append(url)
        head = " | ".join(x for x in [page.title, page.meta.get("description", "")] + page.h1[:3] if x)
        chunks.append(f"[{url}] {head}\n{text[:5000]}")
        if sum(len(c) for c in chunks) > MAX_SITE_CHARS:
            break
    return "\n\n".join(chunks)[:MAX_SITE_CHARS], used


def _json(raw: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", raw or "", re.DOTALL)
    try:
        data = json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        data = {}
    return data if isinstance(data, dict) else {}


def profile(domain: str, llm: Provider, fetch: Optional[Callable] = None) -> dict[str, Any]:
    """The brand as the site describes it. Raises ValueError when the site cannot be read."""
    site, pages = _site_text(domain, fetch)
    if len(site) < 200:
        raise ValueError(f"Could not read enough text from {domain} (blocked, empty or JavaScript-only).")
    host = re.sub(r"^https?://(www\.)?", "", domain).strip("/").split("/")[0]
    data = _json(llm.complete(_PROFILE.format(domain=host, site=site)))
    name = str(data.get("name") or "").strip() or host.split(".")[0].title()
    markets = [str(m).strip().upper() for m in data.get("markets") or [] if re.fullmatch(r"[A-Za-z]{2}", str(m).strip())]
    return {
        "name": name,
        "aliases": [str(a).strip() for a in data.get("aliases") or [] if str(a).strip() and str(a).strip() != name][:5],
        "domains": [host],
        "description": str(data.get("description") or "").strip()[:400],
        "category": str(data.get("category") or "").strip()[:80],
        "markets": markets[:5],
        "language": (str(data.get("language") or "en").strip().lower() or "en")[:2],
        "facts": [str(f).strip() for f in data.get("facts") or [] if str(f).strip()][:8],
        "competitors": [{"name": str(c["name"]).strip(), "domains": [str(c["domain"]).strip()] if c.get("domain") else []}
                        for c in data.get("competitors") or [] if isinstance(c, dict) and c.get("name")][:10],
        "pages": pages,
    }


def render_config(example: str, prof: dict[str, Any], prompts: list[dict[str, Any]]) -> str:
    """The packaged example config with its brand, competitors and prompts replaced, and run.country /
    run.language set to the main market."""
    lines = example.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("brand:"))
    while start > 0 and lines[start - 1].startswith("#"):
        start -= 1
    end = next(i for i, ln in enumerate(lines) if ln.startswith("providers:"))
    while end > 0 and (lines[end - 1].startswith("#") or not lines[end - 1].strip()):
        end -= 1
    brand = {k: prof[k] for k in ("name", "aliases", "domains", "description", "facts") if prof.get(k)}
    body = yaml.safe_dump({"brand": brand}, sort_keys=False, allow_unicode=True, width=110)
    body += "\n# Drafted by `aivis setup` from the site and the analyst model. Check them; after a run,\n"
    body += "# `aivis discover` adds the alternatives the engines actually name.\n"
    body += yaml.safe_dump({"competitors": prof["competitors"]}, sort_keys=False, allow_unicode=True, width=110)
    body += "\n# Wide to niche, drafted by `aivis suggest`. Edit freely; `aivis prompts` checks the set.\n"
    body += yaml.safe_dump({"prompts": prompts}, sort_keys=False, allow_unicode=True, width=110)
    header = [f"# Configuration for {prof['name']}, drafted by `aivis setup` from {', '.join(prof['pages'][:3])}.",
              "# Review brand, competitors and prompts before the first paid run.", ""]
    text = "\n".join(header + lines[:start] + body.rstrip("\n").splitlines() + [""] + lines[end:]) + "\n"
    # set the main market in the `run:` block only (prompts have country/language keys of their own)
    head, sep, rest = text.partition("\nrun:\n")
    block, nl, tail = rest.partition("\n\n")
    if prof.get("markets"):
        block = re.sub(r"(?m)^(  country:\s*)\S+", lambda m: m.group(1) + prof["markets"][0], block, count=1)
    block = re.sub(r"(?m)^(  language:\s*)\S+", lambda m: m.group(1) + prof.get("language", "en"), block, count=1)
    return head + sep + block + nl + tail if sep else text


def setup(domain: str, llm: Provider, example_path: Optional[Path] = None, n_prompts: int = 60,
          fetch: Optional[Callable] = None, log: Callable[[str], None] = print, template: Optional[str] = None) -> tuple[str, dict[str, Any]]:
    """Profile the site, draft prompts, and return (config text, profile)."""
    from .config import AnalysisConfig, Config, RunConfig
    from .models import Brand
    from .suggest import suggest
    log(f"Reading {domain}...")
    prof = profile(domain, llm, fetch)
    log(f"  {prof['name']}: {prof['description'] or prof['category']}")
    log(f"  markets {', '.join(prof['markets']) or 'worldwide'}, language {prof['language']}, "
        f"{len(prof['competitors'])} competitor(s), {len(prof['facts'])} fact(s)")
    log(f"Drafting {n_prompts} prompts, wide to niche...")
    target = Brand(name=prof["name"], aliases=prof["aliases"], domains=prof["domains"], is_target=True,
                   description=(prof["description"] + (f" Category: {prof['category']}." if prof["category"] else "")).strip(),
                   facts=prof["facts"])
    rivals = [Brand(name=c["name"], domains=c["domains"]) for c in prof["competitors"]]
    tmp = Config(brand=target, competitors=rivals, prompts=[], providers=[],
                 run=RunConfig(country=(prof["markets"] or [None])[0], language=prof["language"]),
                 analysis=AnalysisConfig(), db_path=Path("data/aivis.db"))
    drafted = suggest(tmp, llm, n_prompts, markets=prof["markets"])
    names = {c["name"].lower() for c in prof["competitors"]} | {prof["name"].lower()}
    prof["competitors"] += [c for c in drafted["competitors"] if c["name"].lower() not in names][:5]
    prompts = [{"id": f"p{i:03d}", **p} for i, p in enumerate(drafted["prompts"], start=1)]
    return render_config(template or example_path.read_text(), prof, prompts), prof
