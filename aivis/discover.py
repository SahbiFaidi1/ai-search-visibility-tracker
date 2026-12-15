"""Find competitors from what the engines say, then re-score stored answers.

A competitor list written by hand measures you against the brands you already think of. The engines may
recommend others. `aivis discover` reads a finished run, counts every alternative the answers named that is
not tracked yet, merges spelling variants, and proposes the ones that recur. `--apply` adds them to
config.yaml; `aivis rescan` then re-detects mentions in the stored answers, so the ranking includes the new
brands without paying for another run.
"""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any, Optional

import yaml

from .analysis import enrich_answer
from .config import Config
from .models import Answer, Citation
from .store import Store

# Words that vary between spellings of the same organisation.
_GENERIC = {"ventures", "venture", "capital", "vc", "partners", "fund", "funds", "group", "inc", "gmbh", "ltd",
            "llc", "ag", "se", "co", "company", "the", "management", "investments", "labs", "technologies", "software"}


def core(name: str) -> str:
    """Comparison key: lower case, no punctuation, no generic suffix words. "Point Nine Capital" -> "pointnine"."""
    words = re.findall(r"[a-z0-9]+", name.lower())
    kept = [w for w in words if w not in _GENERIC] or words
    return "".join(kept)


def _guess_domain(key: str, domains: Counter) -> Optional[str]:
    """A cited domain whose name matches the brand, e.g. cherry.vc for "Cherry Ventures"."""
    if len(key) < 4:
        return None
    best = None
    for dom, n in domains.most_common():
        label = re.sub(r"[^a-z0-9]", "", dom.split(".")[0] if dom.count(".") == 1 else dom.rsplit(".", 2)[-2])
        if label and (label == key or (len(label) >= 5 and (label.startswith(key) or key.startswith(label)))):
            best = dom
            break
    return best


def candidates(store: Store, run_ids: list[str], cfg: Config, *, min_answers: int = 2, min_share: float = 3.0,
               top: int = 15) -> dict[str, Any]:
    """Untracked alternatives named across the runs' unbranded answers, most frequent first.

    A candidate must appear in at least `min_answers` answers and `min_share` percent of them, so one
    engine's one-off mention does not become a competitor."""
    tracked = {core(n) for b in cfg.brands for n in b.all_names}
    groups: dict[str, dict[str, Any]] = {}
    total = 0
    for rid in run_ids:
        for a in store.answers(rid):
            if a.get("error") or a["category"] == "branded" or not a["analysis"]:
                continue
            total += 1
            doms = {c["domain"] for c in a["citations"]}
            seen: set[str] = set()
            for name in a["analysis"].get("discovered") or []:
                key = core(name)
                if not key or key in tracked or key in seen:
                    continue
                seen.add(key)
                g = groups.setdefault(key, {"names": Counter(), "answers": 0, "providers": set(), "prompts": set(),
                                            "domains": Counter()})
                g["names"][name] += 1
                g["answers"] += 1
                g["providers"].add(a["provider_id"])
                g["prompts"].add(a["prompt_id"])
                g["domains"].update(doms)
    rows = []
    for key, g in groups.items():
        share = round(100 * g["answers"] / total, 1) if total else 0.0
        if g["answers"] < min_answers or share < min_share:
            continue
        name = g["names"].most_common(1)[0][0]
        domain = _guess_domain(key, g["domains"])
        rows.append({"name": name, "aliases": [n for n, _ in g["names"].most_common() if n != name][:4],
                     "domains": [domain] if domain else [], "answers": g["answers"], "share": share,
                     "engines": len(g["providers"]), "prompts": len(g["prompts"])})
    rows.sort(key=lambda r: (-r["answers"], -r["engines"], r["name"].lower()))
    return {"answers": total, "candidates": rows[:top], "below_threshold": max(0, len(groups) - len(rows))}


def to_yaml(rows: list[dict[str, Any]]) -> str:
    items = [{k: v for k, v in (("name", r["name"]), ("aliases", r["aliases"]), ("domains", r["domains"])) if v}
             for r in rows]
    return yaml.safe_dump(items, sort_keys=False, allow_unicode=True, default_flow_style=None, width=120)


def apply_to_config(path: Path, rows: list[dict[str, Any]]) -> int:
    """Append competitors to the `competitors:` block of config.yaml, keeping comments and layout."""
    if not rows:
        return 0
    lines = path.read_text().splitlines()
    start = next((i for i, ln in enumerate(lines) if re.match(r"^competitors\s*:", ln)), None)
    block = ["  " + ln for ln in to_yaml(rows).splitlines()]
    block.insert(0, "  # added by `aivis discover` (check the domains)")
    if start is None:
        lines += ["", "competitors:", *block]
    else:
        if re.match(r"^competitors\s*:\s*\[\s*\]\s*$", lines[start]):
            lines[start] = "competitors:"
        end = next((i for i in range(start + 1, len(lines)) if re.match(r"^[A-Za-z_]", lines[i])), len(lines))
        while end > start + 1 and (not lines[end - 1].strip() or lines[end - 1].lstrip().startswith("#")):
            end -= 1
        lines[end:end] = block
    path.write_text("\n".join(lines) + "\n")
    return len(rows)


def rescan(store: Store, run_id: str, cfg: Config) -> dict[str, Any]:
    """Re-detect brand mentions and re-label citations in a stored run with the current brand list.

    Free: no engine is called. Sentiment and descriptors exist only for brands that were tracked when the
    run happened; newly added brands get visibility, position and citations."""
    run = store.get_run(run_id)
    if not run:
        raise LookupError("no such run")
    before: Counter = Counter()
    after: Counter = Counter()
    tracked = {core(n) for b in cfg.brands for n in b.all_names}
    answers = store.answers(run_id)
    for a in answers:
        before.update(m["brand"] for m in a["mentions"])
        if a.get("error"):
            continue
        ans = Answer(provider_id=a["provider_id"], model=a.get("model") or "", prompt_id=a["prompt_id"],
                     prompt_text=a["prompt_text"], category=a["category"], repeat_index=a.get("repeat_index") or 0,
                     text=a.get("text") or "",
                     citations=[Citation(url=c["url"], domain=c["domain"], title=c.get("title", ""), kind=c.get("kind", "cited"))
                                for c in a["citations"]])
        enr = enrich_answer(ans, cfg.brands, cfg.source_categories)
        analysis = dict(a["analysis"])
        if analysis.get("discovered"):
            analysis["discovered"] = [n for n in analysis["discovered"] if core(n) not in tracked]
        store.update_answer(a["id"], enr, analysis)
        after.update(m["brand"] for m in enr["mentions"])
    from dataclasses import asdict
    store.update_run_config(run_id, {**run["config"], "brands": [asdict(b) for b in cfg.brands]})
    added = sorted(b.name for b in cfg.brands if b.name not in {x["name"] for x in run["config"].get("brands", [])})
    return {"run": run_id, "answers": len(answers), "brands_added": added,
            "mentions": {b: [before.get(b, 0), after.get(b, 0)] for b in sorted(set(before) | set(after))}}
