"""Orchestrates a tracking run: prompts x engines x repeats, in parallel, with retries,
then the analyst pass (sentiment, perception, competitor discovery) on every answer."""
from __future__ import annotations

import random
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
from .metrics import NO_OVERVIEW_PREFIX as NO_OVERVIEW  # stored answers from older Google AI Overview runs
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


PRESETS = {
    # name: (prompts, repeats). None = every prompt in the config.
    "quick": (20, 1),      # a balanced sample, one answer each: is anything there at all?
    "standard": (None, 1),  # every prompt once: a ranking you can act on
    "thorough": (None, 3),  # every prompt three times: stable per-prompt and per-engine results
}


def select_prompts(prompts: list[Prompt], limit: Optional[int]) -> list[Prompt]:
    """The first `limit` prompts of a balanced sample: discovery prompts alternate between wide, segment and
    niche (and comparison/branded ones come last), so a small run still covers the whole funnel. Deterministic,
    so `--resume` with the same limit selects the same prompts."""
    if not limit or limit >= len(prompts):
        return list(prompts)
    groups: dict[str, list[Prompt]] = {}
    for p in prompts:
        key = p.breadth or ("other" if p.category == "discovery" else "zz-" + p.category)
        groups.setdefault(key, []).append(p)
    order = sorted(groups, key=lambda k: ({"wide": 0, "segment": 1, "niche": 2, "other": 3}.get(k, 9), k))
    out: list[Prompt] = []
    while len(out) < limit:
        for k in order:
            if groups[k] and len(out) < limit:
                out.append(groups[k].pop(0))
    return out


def cost_estimate(store: Store, engines: list[Any], calls_per_engine: int, analyst_calls: int,
                  analyst_model: Optional[str], analyst_type: str = "") -> dict[str, Any]:
    """Expected cost from what the same models cost per answer in earlier runs in this database.
    Engines with no history are listed as unknown rather than guessed."""
    hist = store.cost_history()
    from .connections import is_plan
    rows, total, unknown = [], 0.0, []
    for e in engines:
        if is_plan(e.get("type") or ""):
            rows.append({"id": e["id"], "per_call": 0, "estimate": 0, "paid_by": "plan"})
            continue
        h = hist["engines"].get(e["model"] or "")
        if h:
            est = h["avg"] * calls_per_engine
            total += est
            rows.append({"id": e["id"], "per_call": h["avg"], "estimate": round(est, 2), "from_answers": h["n"]})
        else:
            unknown.append(e["id"])
    a = hist["analyst"].get(analyst_model or "") or hist["analyst"].get("*")
    if is_plan(analyst_type):
        a = None
    if analyst_calls and a:
        total += a["avg"] * analyst_calls
    return {"engines": rows, "unknown": unknown, "analyst_per_call": a["avg"] if a else None,
            "total": round(total, 2) if rows else None}


def plan(cfg: Config, *, providers: Optional[list[str]] = None, limit: Optional[int] = None,
         repeats: Optional[int] = None) -> dict[str, Any]:
    """What a run would do, without calling anything (used by `aivis run --dry-run`)."""
    prompts = select_prompts(cfg.prompts, limit)
    n_rep = repeats or cfg.run.repeats
    engines = [pc for pc in cfg.enabled_providers if not providers or _selected(pc.id, providers)]
    rows = []
    for pc in engines:
        missing = [n for n in pc.secret_names if not get_secret(n)] if not pc.api_key_value else []
        rows.append({"id": pc.id, "type": pc.type, "model": pc.model or pc.options.get("engine"), "calls": len(prompts) * n_rep,
                     "key_env": ", ".join(missing) or pc.key_env_name, "key_set": not missing})
    calls = sum(r["calls"] for r in rows)
    analyst_calls = calls if cfg.analysis.enabled else 0
    apc = cfg.provider(cfg.analysis.provider) if cfg.analysis.provider else None
    try:
        est = cost_estimate(Store(cfg.db_path), rows, len(prompts) * n_rep, analyst_calls, apc.model if apc else None,
                            apc.type if apc else "")
    except Exception:
        est = None
    from .connections import is_plan
    judge_type = apc.type if apc else (engines[0].type if engines else "")
    plan_calls = sum(r["calls"] for r in rows if is_plan(r["type"])) + (analyst_calls if is_plan(judge_type) else 0)
    return {"prompts": len(prompts), "repeats": n_rep, "engines": rows, "calls": calls,
            "plan_calls": plan_calls, "paid_calls": calls + analyst_calls - plan_calls,
            "analyst_calls": analyst_calls, "analyst": cfg.analysis.provider, "estimate": est}


def run_analysis(judge: Provider, sem: Any, cfg: Config, question: str, text: str, names: list[str],
                 tracked: list[str], log: Progress, label: str, attempts: int = 4) -> dict[str, Any]:
    """One analyst call, retried with backoff on transient errors (rate limits, timeouts, 5xx).
    Returns the analysis with its reported cost under "cost_usd"."""
    delay = 3.0
    for attempt in range(1, attempts + 1):
        try:
            with sem:
                analysis = analyse_answer(judge, cfg.analysis, question, text, names, tracked,
                                          target=cfg.brand.name, facts=cfg.brand.facts,
                                          description=cfg.brand.description or "")
                cost = judge.last_cost()
            if cost:
                analysis["cost_usd"] = round(cost, 6)
            return analysis
        except Exception as e:
            msg = f"{type(e).__name__} {e}".lower()
            if isinstance(e, ProviderError):
                raise
            transient = any(k in msg for k in ("429", "rate", "timeout", "timed out", "502", "503", "504", "overloaded", "connection"))
            if not transient or attempt == attempts:
                raise
            log(f"  retry analysis {label} in {delay:.0f}s ({type(e).__name__})")
            time.sleep(delay)
            delay *= 2
    return {}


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
                 max_cost: Optional[float] = None, resume: Optional[str] = None,
                 stop: Optional[threading.Event] = None, on_start: Optional[Callable[[str], None]] = None) -> str:
    """max_cost stops sending new requests once the cost reported by providers reaches it (requests already
    in flight still finish). resume continues an earlier run: answers it already has are kept, failed ones retried.
    `stop` (an Event) stops sending new requests when set; `on_start` gets the run id as soon as it exists."""
    secrets = known_values(cfg.required_secrets(include_disabled=True))
    raw_log = log

    def log(line: str) -> None:  # noqa: F811 - every log line is scrubbed of keys
        raw_log(redact(line, secrets))

    store = store or Store(cfg.db_path)
    provs = build_providers(cfg, providers, log)
    if not provs:
        raise ProviderError("No usable providers. Check config.yaml and .env, then run `aivis check`.")
    prompts: list[Prompt] = select_prompts(cfg.prompts, limit)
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
            spent["usd"] += float(a["usage"].get("cost_usd") or 0) + float((a.get("analysis") or {}).get("cost_usd") or 0)
        store.update_run_config(run_id, _snapshot(cfg, provs))
    else:
        run_id = store.create_run(cfg.brand.name, _snapshot(cfg, provs), notes)
    if on_start:
        on_start(run_id)
    order = list(prompts)
    if max_cost is not None:
        # A budget may stop the run early. Shuffled (with a fixed seed, so a resume keeps the order), the prompts
        # that do get answered are a fair sample of wide, segment and niche, not just the first ones in the file.
        random.Random(7).shuffle(order)
    jobs = [(p, pr, r) for r in range(n_rep) for pr in order for p in provs if (p.cfg.id, pr.id, r) not in have]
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
                halted = stop is not None and stop.is_set()
                if halted and not spent.get("halted"):
                    spent["halted"] = True
                    log("Stop requested. No further requests are sent.")
                if over or broken or halted:
                    skipped["n"] += 1
                    return
            ans = _with_retries(lambda: p.query(prompt.text, country=prompt.country, language=prompt.language),
                                cfg.run.retries, log, label)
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
                analysis = run_analysis(judge, judge_sem, cfg, prompt.text, ans.text, names, tracked, log, label)
                if analysis.get("cost_usd"):
                    with lock:
                        spent["usd"] += analysis["cost_usd"]
            except Exception as e:
                log(f"  analysis failed for {label}: {type(e).__name__}: {redact(str(e), secrets)[:100]}")
            drop = set(analysis.get("not_the_brand") or [])
            if drop:
                enrichment["mentions"] = [m for m in enrichment["mentions"] if m["brand"] not in drop]
                for i, m in enumerate(enrichment["mentions"], start=1):
                    m["position"] = i
                log(f"  {label}: not counted, name means something else here: {', '.join(sorted(drop))}")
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
        status = "partial"   # usable, and `aivis run --resume` completes it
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


def needs_analysis(a: dict[str, Any], scope: str) -> bool:
    """Whether `reanalyse` with this scope reads the stored answer again."""
    from .judge import ANALYSIS_VERSION
    if a.get("error") or not (a.get("text") or "").strip() or (a.get("text") or "").startswith(NO_OVERVIEW):
        return False
    an = a["analysis"] or {}
    if scope == "all" or not an:
        return True
    if scope == "old" and (an.get("v") or 1) < ANALYSIS_VERSION:
        return True
    roles = an.get("roles") or {}
    return any(m["brand"] not in roles for m in a["mentions"])


def reanalyse(cfg: Config, run_id: str, *, scope: str = "missing", max_cost: Optional[float] = None,
              log: Progress = print, store: Optional[Store] = None) -> dict[str, Any]:
    """Run the analyst again on a stored run, without asking the engines again.

    scope "missing": answers with no analysis, or that mention a tracked brand the analysis has no label for
    (e.g. a competitor added after the run, or an analysis lost to a rate limit). "old": also answers analysed
    by an earlier analysis version. "all": every answer. Mentions are re-detected with the current brand list
    first, so the analysis sees every tracked brand."""
    from .discover import rescan
    store = store or Store(cfg.db_path)
    if not store.get_run(run_id):
        raise ProviderError(f"No run {run_id}.")
    rescan(store, run_id, cfg)
    judge = build_analyst(cfg, [], log)
    if judge is None:
        raise ProviderError("No analyst available. Set analysis.provider in config.yaml and its key.")
    tracked = [b.name for b in cfg.brands]
    secrets = known_values(cfg.required_secrets(include_disabled=True))

    todo = [a for a in store.answers(run_id) if needs_analysis(a, scope)]
    log(f"Re-analysing {len(todo)} answer(s) of run {run_id} with {judge.cfg.id}"
        + (f", budget ${max_cost:.2f}" if max_cost else ""))
    sem = threading.BoundedSemaphore(max(2, cfg.run.per_provider_concurrency))
    lock = threading.Lock()
    state = {"usd": 0.0, "done": 0, "failed": 0, "skipped": 0}

    def one(a: dict[str, Any]) -> None:
        with lock:
            if (max_cost is not None and state["usd"] >= max_cost) or state.get("stop"):
                state["skipped"] += 1
                return
        names = [m["brand"] for m in a["mentions"]]
        label = f"{a['provider_id']}/{a['prompt_id']}"
        try:
            analysis = run_analysis(judge, sem, cfg, a["prompt_text"], a["text"], names, tracked, log, label)
        except Exception as e:
            msg = redact(str(e), secrets)
            if isinstance(e, ProviderError):      # signed out, or the plan's limit is reached: the next call fails too
                msg = f"unauthorized or at a limit: {msg}"
            with lock:
                state["failed"] += 1
                fatal = any(x in msg.lower() for x in ("402", "more credits", "401", "invalid api key", "unauthorized"))
                first = fatal and not state.get("stop")
                if fatal:
                    state["stop"] = msg[:200]
            if first:
                log(f"  stopping: {msg[:200]}")
            elif not fatal:
                log(f"  analysis failed for {label}: {type(e).__name__}: {msg[:120]}")
            return
        enrichment = {"mentions": a["mentions"], "citations": a["citations"]}
        drop = set(analysis.get("not_the_brand") or [])
        if drop:
            enrichment["mentions"] = [m for m in a["mentions"] if m["brand"] not in drop]
            for i, m in enumerate(enrichment["mentions"], start=1):
                m["position"] = i
        added = add_missed_mentions(enrichment, analysis.pop("missed", None) or [], a["text"])
        if added:
            analysis["name_variants"] = added
        sentiment = analysis.pop("sentiment", {})
        store.update_answer(a["id"], enrichment, analysis)
        store.update_sentiment(a["id"], sentiment)
        with lock:
            state["usd"] += float(analysis.get("cost_usd") or 0)
            state["done"] += 1
            if state["done"] % 25 == 0:
                log(f"  {state['done']}/{len(todo)} done, ${state['usd']:.2f}")

    with ThreadPoolExecutor(max_workers=max(1, cfg.run.concurrency)) as pool:
        list(pool.map(one, todo))
    why = "stopped" if state.get("stop") else "budget"
    log(f"Re-analysed {state['done']} answer(s), {state['failed']} failed"
        + (f", {state['skipped']} not sent ({why})" if state["skipped"] else "") + f", ${state['usd']:.2f} reported cost")
    if state.get("stop"):
        log("Fix the cause above, then run the same command again (with --scope missing or old, answers already done are skipped).")
    return {"run": run_id, "selected": len(todo), **state}
