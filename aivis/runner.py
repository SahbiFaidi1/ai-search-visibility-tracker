"""Orchestrates a tracking run: prompts x engines x repeats, in parallel, with retries,
then the analyst pass (sentiment, perception, competitor discovery) on every answer."""
from __future__ import annotations

import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from typing import Any, Callable, Optional

from .analysis import enrich_answer
from .config import Config, Prompt
from .judge import analyse_answer
from .models import Answer
from .providers import build_provider
from .providers.base import Provider, ProviderError
from .providers.mock import MockProvider
from .providers.serp_providers import NO_OVERVIEW
from .secrets import get_secret, known_values, redact
from .store import Store

Progress = Callable[[str], None]


def _snapshot(cfg: Config, providers: list[Provider]) -> dict:
    return {
        "brands": [asdict(b) for b in cfg.brands],
        "prompts": [asdict(p) for p in cfg.prompts],
        "providers": [{"id": p.cfg.id, "type": p.cfg.type, "label": p.label, "model": p.model,
                       "web_search": p.web_search, "surface": p.surface} for p in providers],
        "run": asdict(cfg.run),
        "analysis": asdict(cfg.analysis),
        "source_categories": cfg.source_categories,
    }


def _prime_mock(p: Provider, cfg: Config) -> None:
    if isinstance(p, MockProvider):
        p.set_brands([b.name for b in cfg.brands], {b.name: b.domains[0] for b in cfg.brands if b.domains})


def build_providers(cfg: Config, only: Optional[list[str]] = None, log: Progress = print) -> list[Provider]:
    out: list[Provider] = []
    for pc in cfg.enabled_providers:
        if only and not _selected(pc.id, only):
            continue
        try:
            p = build_provider(pc, cfg.run)
        except ProviderError as e:
            log(f"  skip {pc.id}: {e}")
            continue
        _prime_mock(p, cfg)
        out.append(p)
    return out


def _selected(pid: str, only: list[str]) -> bool:
    """`-p or` selects every engine expanded from the `or` entry (or:gpt-..., or:claude-...)."""
    return any(pid == o or pid.startswith(o + ":") for o in only)


def build_analyst(cfg: Config, provs: list[Provider], log: Progress) -> Optional[Provider]:
    jid = cfg.analysis.provider
    judge = next((p for p in provs if p.cfg.id == jid), None)
    if judge is None and jid:
        pc = cfg.provider(jid)
        if pc:
            try:
                judge = build_provider(pc, cfg.run)
                _prime_mock(judge, cfg)
            except ProviderError as e:
                log(f"  analyst '{jid}' unavailable: {e}")
        else:
            log(f"  analyst '{jid}' is not a provider id in config.yaml")
    if judge is None:
        judge = next((p for p in provs if p.can_judge), None)
        if judge:
            log(f"  analyst: no usable analysis.provider set, using '{judge.cfg.id}'")
    if judge is not None and not judge.can_judge:
        log(f"  analyst '{judge.cfg.id}' cannot do plain completions; analysis disabled")
        judge = None
    return judge


def plan(cfg: Config, *, providers: Optional[list[str]] = None, limit: Optional[int] = None,
         repeats: Optional[int] = None) -> dict[str, Any]:
    """What a run would do, without calling anything (used by `aivis run --dry-run`)."""
    prompts = cfg.prompts[:limit] if limit else cfg.prompts
    n_rep = repeats or cfg.run.repeats
    engines = [pc for pc in cfg.enabled_providers if not providers or _selected(pc.id, providers)]
    rows = []
    for pc in engines:
        missing = [n for n in pc.secret_names if not get_secret(n)] if not pc.api_key_value else []
        rows.append({"id": pc.id, "type": pc.type, "model": pc.model or pc.options.get("engine"), "calls": len(prompts) * n_rep,
                     "key_env": ", ".join(missing) or pc.key_env_name, "key_set": not missing})
    calls = sum(r["calls"] for r in rows)
    return {"prompts": len(prompts), "repeats": n_rep, "engines": rows, "calls": calls,
            "analyst_calls": calls if cfg.analysis.enabled else 0, "analyst": cfg.analysis.provider}


def add_missed_mentions(enrichment: dict[str, Any], missed: list[dict[str, str]], text: str) -> list[dict[str, str]]:
    """Count a tracked brand the name match missed (other spelling, abbreviation). The analyst must quote the
    words used; the quote has to be found in the answer, otherwise the claim is dropped."""
    have = {m["brand"] for m in enrichment["mentions"]}
    low, added = text.lower(), []
    for item in missed:
        idx = low.find(item["quote"].lower())
        if idx < 0 or item["brand"] in have:
            continue
        have.add(item["brand"])
        enrichment["mentions"].append({"brand": item["brand"], "count": low.count(item["quote"].lower()), "first_index": idx,
                                       "position": 0, "snippet": text[max(0, idx - 100):idx + 140].replace("\n", " ").strip(),
                                       "via": "analyst"})
        added.append(item)
    if added:
        enrichment["mentions"].sort(key=lambda m: m.get("first_index", 0))
        for i, m in enumerate(enrichment["mentions"], start=1):
            m["position"] = i
    return added


def _with_retries(fn: Callable[[], Answer], retries: int, log: Progress, label: str) -> Answer:
    delay = 2.0
    last: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            return fn()
        except Exception as e:  # provider SDK errors vary; retry everything except config errors
            last = e
            if isinstance(e, ProviderError) or attempt == retries:
                break
            log(f"  retry {label} in {delay:.0f}s ({type(e).__name__}: {str(e)[:120]})")
            time.sleep(delay)
            delay *= 2
    err = f"{type(last).__name__}: {last}" if last else "unknown error"
    return Answer(provider_id="", model="", prompt_id="", prompt_text="", category="", repeat_index=0, error=err[:1000])


def run_tracking(cfg: Config, *, providers: Optional[list[str]] = None, limit: Optional[int] = None,
                 repeats: Optional[int] = None, sentiment: Optional[bool] = None, notes: Optional[str] = None,
                 log: Progress = print, store: Optional[Store] = None,
                 on_progress: Optional[Callable[[int, int], None]] = None,
                 max_cost: Optional[float] = None, resume: Optional[str] = None) -> str:
    """max_cost stops sending new requests once the cost reported by providers reaches it (requests already
    in flight still finish). resume continues an earlier run: answers it already has are kept, failed ones retried."""
    secrets = known_values(cfg.required_secrets(include_disabled=True))
    raw_log = log

    def log(line: str) -> None:  # noqa: F811 - every log line is scrubbed of keys
        raw_log(redact(line, secrets))

    store = store or Store(cfg.db_path)
    provs = build_providers(cfg, providers, log)
    if not provs:
        raise ProviderError("No usable providers. Check config.yaml and .env, then run `aivis check`.")
    prompts: list[Prompt] = cfg.prompts[:limit] if limit else cfg.prompts
    n_rep = repeats or cfg.run.repeats
    use_analysis = cfg.analysis.enabled if sentiment is None else sentiment
    judge = build_analyst(cfg, provs, log) if use_analysis else None
    if use_analysis and judge is None:
        log("  analysis disabled (no analyst provider available)")

    have: set[tuple[str, str, int]] = set()
    spent = {"usd": 0.0, "stopped": False}
    if resume:
        if not store.get_run(resume):
            raise ProviderError(f"No run {resume} to resume.")
        store.reopen_run(resume)
        run_id = resume
        for a in store.answers(run_id):
            have.add((a["provider_id"], a["prompt_id"], a.get("repeat_index") or 0))
            spent["usd"] += float(a["usage"].get("cost_usd") or 0)
        store.update_run_config(run_id, _snapshot(cfg, provs))
    else:
        run_id = store.create_run(cfg.brand.name, _snapshot(cfg, provs), notes)
    jobs = [(p, pr, r) for pr in prompts for r in range(n_rep) for p in provs if (p.cfg.id, pr.id, r) not in have]
    total = len(jobs)
    log(f"Run {run_id}: {len(prompts)} prompts x {len(provs)} engines x {n_rep} repeat(s) = {total} calls"
        + (f" ({len(have)} already stored)" if resume else "")
        + (f", budget ${max_cost:.2f}" if max_cost else ""))
    streak = {p.cfg.id: 0 for p in provs}   # consecutive failures per engine
    skipped = {"n": 0}

    sems = {p.cfg.id: threading.BoundedSemaphore(cfg.run.per_provider_concurrency) for p in provs}
    judge_sem = sems.get(judge.cfg.id) if judge else None
    judge_sem = judge_sem or threading.BoundedSemaphore(max(2, cfg.run.per_provider_concurrency))
    tracked = [b.name for b in cfg.brands]
    done = {"n": 0, "err": 0}
    lock = threading.Lock()

    def task(p: Provider, prompt: Prompt, rep: int) -> None:
        label = f"{p.cfg.id}/{prompt.id}" + (f"#{rep}" if n_rep > 1 else "")
        with sems[p.cfg.id]:
            with lock:
                over = max_cost is not None and spent["usd"] >= max_cost
                broken = streak[p.cfg.id] >= 5
                if over and not spent["stopped"]:
                    spent["stopped"] = True
                    log(f"Budget of ${max_cost:.2f} reached (${spent['usd']:.2f} spent). No further requests are sent.")
                if broken and streak[p.cfg.id] == 5:
                    streak[p.cfg.id] = 6
                    log(f"  {p.cfg.id} failed 5 times in a row; skipping its remaining prompts.")
                if over or broken:
                    skipped["n"] += 1
                    return
            ans = _with_retries(lambda: p.query(prompt.text), cfg.run.retries, log, label)
            with lock:  # counted before the next request for this engine may start
                spent["usd"] += float(ans.usage.get("cost_usd") or 0)
                streak[p.cfg.id] = streak[p.cfg.id] + 1 if (ans.error or not ans.text) else 0
        ans.provider_id, ans.model = p.cfg.id, p.model
        ans.prompt_id, ans.prompt_text, ans.category, ans.repeat_index = prompt.id, prompt.text, prompt.category, rep
        if not ans.ok and not ans.error:
            ans.error = "empty answer"
        ans.error = redact(ans.error, secrets)
        ans.raw = None
        enrichment = enrich_answer(ans, cfg.brands, cfg.source_categories) if ans.ok else {"mentions": [], "citations": []}
        analysis: dict[str, Any] = {}
        if judge and ans.ok and not (ans.text or "").startswith(NO_OVERVIEW):  # nothing to analyse
            names = [m["brand"] for m in enrichment["mentions"]]
            try:
                with judge_sem:
                    analysis = analyse_answer(judge, cfg.analysis, prompt.text, ans.text, names, tracked,
                                              target=cfg.brand.name, facts=cfg.brand.facts,
                                              description=cfg.brand.description or "")
            except Exception as e:
                log(f"  analysis failed for {label}: {type(e).__name__}: {str(e)[:100]}")
            added = add_missed_mentions(enrichment, analysis.pop("missed", None) or [], ans.text or "")
            if added:
                analysis["name_variants"] = added
                log(f"  {label}: also counted {', '.join(a['brand'] + ' (as ' + repr(a['quote']) + ')' for a in added)}")
        store.save_answer(run_id, p.label, ans, prompt.id, prompt.category, rep, enrichment,
                          analysis.get("sentiment", {}),
                          {k: v for k, v in analysis.items() if k != "sentiment"}, prompt.topic)
        with lock:
            done["n"] += 1
            if ans.error:
                done["err"] += 1
            status = "ERR " + ans.error[:80] if ans.error else \
                f"{len(enrichment['mentions'])} brands, {len(enrichment['citations'])} sources, {ans.latency_ms} ms"
            log(f"[{done['n']}/{total}] {label}: {status}")
            if on_progress:
                on_progress(done["n"], total)

    status = "done"
    try:
        with ThreadPoolExecutor(max_workers=cfg.run.concurrency) as pool:
            futures = [pool.submit(task, p, pr, r) for p, pr, r in jobs]
            for f in as_completed(futures):
                exc = f.exception()
                if exc:
                    log("  worker crashed: " + "".join(traceback.format_exception_only(type(exc), exc)).strip())
    except KeyboardInterrupt:
        status = "aborted"
        log("Interrupted; saving what we have.")
    if status == "done" and total and done["err"] == total:
        status = "failed"
    if status == "done" and skipped["n"]:
        status = "aborted"   # partial: usable, and `aivis run --resume` completes it
    store.finish_run(run_id, status)
    log(f"Finished {run_id} ({status}): {done['n'] - done['err']} ok, {done['err']} errors"
        + (f", {skipped['n']} not sent (finish with: aivis run --resume {run_id})" if skipped["n"] else "")
        + (f", ${spent['usd']:.2f} reported cost" if spent["usd"] else ""))
    return run_id


def check_providers(cfg: Config, only: Optional[list[str]] = None, log: Progress = print) -> dict[str, str]:
    """Live smoke test of each enabled provider. Returns id -> status."""
    secrets = known_values(cfg.required_secrets(include_disabled=True))
    raw_log = log

    def log(line: str) -> None:  # noqa: F811
        raw_log(redact(line, secrets))

    results: dict[str, str] = {}
    width = max([len(p.id) for p in cfg.enabled_providers] + [14])
    for pc in cfg.enabled_providers:
        if only and not _selected(pc.id, only):
            continue
        try:
            p = build_provider(pc, cfg.run)
        except ProviderError as e:
            results[pc.id] = f"NOT CONFIGURED  {e}"
            log(f"  {pc.id:<{width}} NOT CONFIGURED  {e}")
            continue
        t0 = time.perf_counter()
        try:
            reply = p.ping()
            ms = int((time.perf_counter() - t0) * 1000)
            results[pc.id] = f"OK  {p.model or ''} ({ms} ms) -> {reply!r}"
            log(f"  {pc.id:<{width}} OK  {p.label} {p.model or ''} {ms} ms  web_search={'on' if p.web_search else 'off'}")
        except Exception as e:
            results[pc.id] = redact(f"FAILED  {type(e).__name__}: {str(e)[:200]}", secrets)
            log(f"  {pc.id:<{width}} FAILED  {type(e).__name__}: {str(e)[:200]}")
    return results
