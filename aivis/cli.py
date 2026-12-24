"""Command-line entry point: `aivis <command>` or `python -m aivis <command>`."""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
from pathlib import Path

from . import __version__
from .config import ConfigError, load_config



def _cfg(args):
    try:
        return load_config(args.config)
    except ConfigError as e:
        sys.exit(f"config error: {e}")


def cmd_init(args) -> None:
    from .secrets import keychain_available, secure_file
    examples = Path(__file__).resolve().parent / "examples"
    for src, dst in (("config.example.yaml", args.config or "config.yaml"), ("env.example", ".env")):
        s, d = examples / src, Path(dst)
        if d.exists():
            print(f"  keep   {d} (exists)")
        else:
            shutil.copy(s, d)
            print(f"  create {d}")
        if d.name == ".env":
            secure_file(d)
    print("\nNext:")
    print("  1. edit config.yaml: brand, competitors, prompts, engines")
    print("  2. aivis connections   shows what you can connect: a Claude or ChatGPT subscription, or an API key")
    print("     (keys are typed into a hidden prompt, e.g. aivis keys set OPENROUTER_API_KEY)")
    print(f"     stored in {'your OS keychain' if keychain_available() else '.env (chmod 600)'}; see `aivis keys --help`")
    print("  3. aivis run --dry-run   ->   aivis check   ->   aivis run --summary")


def cmd_check(args) -> None:
    from .runner import check_providers
    cfg = _cfg(args)
    print(f"Checking {len(cfg.enabled_providers)} enabled provider(s)...")
    res = check_providers(cfg, args.providers)
    bad = [k for k, v in res.items() if not v.startswith("OK")]
    print(f"\n{len(res) - len(bad)} ok, {len(bad)} not usable.")
    if bad:
        sys.exit(1)


def cmd_run(args) -> None:
    from .runner import plan, run_tracking
    from .providers.base import ProviderError
    cfg = _cfg(args)
    if getattr(args, "preset", None):
        from .runner import PRESETS
        n, r = PRESETS[args.preset]
        args.limit = args.limit or n
        args.repeats = args.repeats or r
    from .connections import usable
    try:
        cfg, skipped = usable(cfg)
    except ValueError as e:
        sys.exit(str(e))
    for note in skipped:
        print(note, file=sys.stderr)
    if args.dry_run:
        pl = plan(cfg, providers=args.providers, limit=args.limit, repeats=args.repeats)
        print(f"{pl['prompts']} prompts x {pl['repeats']} repeat(s) on {len(pl['engines'])} engine(s)\n")
        print(f"  {'engine':<34} {'type':<12} {'model':<30} {'calls':>5}  key")
        for e in pl["engines"]:
            key = "ok" if e["key_set"] else f"MISSING {e['key_env']}"
            print(f"  {e['id']:<34} {e['type']:<12} {str(e['model'] or '-'):<30} {e['calls']:>5}  {key}")
        print(f"\n{pl['calls']} engine calls + up to {pl['analyst_calls']} analyst calls ({pl['analyst'] or 'auto'}).")
        if pl["plan_calls"]:
            print(f"{pl['plan_calls']} of them use your Claude or ChatGPT subscription: no extra cost, but they count against its limits.")
        if not pl["paid_calls"]:
            return
        est = pl.get("estimate")
        if est and est["total"] is not None:
            print(f"Estimated cost: about ${est['total']:.2f}, from what these models cost per answer in earlier runs"
                  + (f" (no history for {', '.join(est['unknown'])}; not included)" if est["unknown"] else "") + ".")
        else:
            print("Cost estimate: no earlier runs with these models. `aivis run -n 2` measures it for a few cents.")
        return
    try:
        log = (lambda line: print(line, file=sys.stderr)) if args.json else print
        run_id = run_tracking(cfg, providers=args.providers, limit=args.limit, repeats=args.repeats,
                              sentiment=False if args.no_sentiment else None, notes=args.notes, log=log,
                              max_cost=args.max_cost, resume=args.resume)
    except ProviderError as e:
        sys.exit(str(e))
    if args.json:
        from .store import Store
        _print_json(Store(cfg.db_path), run_id)
        return
    print(f"\nRun id {run_id}. Ask Claude about it, or: aivis report {run_id}")
    if args.summary:
        _print_summary(cfg, run_id)


def _print_summary(cfg, run_id: str) -> None:
    from .metrics import compute_metrics
    from .store import Store
    store = Store(cfg.db_path)
    m = compute_metrics(store.get_run(run_id), store.answers(run_id))
    print(f"\n{'#':>2} {'Brand':<20} {'Visibility':>10} {'SoV':>7} {'Pos':>5} {'Sent':>5} {'Cites':>6}")
    for i, b in enumerate(m["ranking"], 1):
        s = m["overall"][b]
        mark = " <- you" if b == m["target"] else ""
        print(f"{i:>2} {b:<20} {_f(s['visibility']):>9}% {_f(s['share_of_voice']):>6}% {_f(s['avg_position']):>5} {_f(s['sentiment']):>5} {_f(s['citation_share']):>5}%{mark}")
    if m["usage"].get("cost_usd"):
        print(f"\nReported cost: ${m['usage']['cost_usd']:.4f}")
    if m["actions"]:
        print("\nTop actions:")
        for a in m["actions"][:5]:
            print(f"  [{a['priority']:<6}] ({a['type']}) {a['title']}")


def _f(v) -> str:
    return "-" if v is None else str(v)


def cmd_runs(args) -> None:
    from .store import Store
    cfg = _cfg(args)
    runs = Store(cfg.db_path).list_runs()
    if not runs:
        print("No runs yet. Try:  aivis run")
        return
    print(f"{'Run id':<22} {'Started (UTC)':<20} {'Status':<8} {'Answers':>7} {'OK':>5}  Brand")
    for r in runs:
        print(f"{r['id']:<22} {r['started_at'][:19]:<20} {r['status']:<8} {r['n_answers']:>7} {r['n_ok']:>5}  {r['brand']}")


def cmd_show(args) -> None:
    from .store import Store
    cfg = _cfg(args)
    store = Store(cfg.db_path)
    run_id = args.run_id or store.latest_run_id()
    if not run_id or not store.get_run(run_id):
        sys.exit("run not found")
    if args.json:
        _print_json(store, run_id)
    else:
        _print_summary(cfg, run_id)


def _print_json(store, run_id: str) -> None:
    from .reporting import metrics_with_delta
    m = metrics_with_delta(store, run_id)
    keep = ("run", "target", "ranking", "target_rank", "leader", "overall", "providers", "by_topic", "segments",
            "prompt_gaps", "source_gaps", "discovered", "objections", "facts", "actions", "usage", "totals", "delta")
    print(json.dumps({k: m[k] for k in keep}, indent=2, default=str))


def cmd_keys(args) -> None:
    """Manage API keys without ever printing them."""
    import getpass
    import os
    from .secrets import delete_secret, keychain_available, secret_source, set_secret, shadowed_by_env, valid_name
    cfg = None
    cfg_file = Path(args.config or os.environ.get("AIVIS_CONFIG") or "config.yaml")
    if cfg_file.exists():
        try:
            cfg = load_config(cfg_file)
        except ConfigError as e:
            sys.exit(f"config error: {e}")
    elif args.config:
        sys.exit(f"Config file not found: {cfg_file}")
    dotenv = cfg.dotenv_path if cfg else Path(".env")
    action = args.action or "list"

    if action == "list":
        from .config import DEFAULT_KEY_ENV
        needed = cfg.required_secrets() if cfg else []
        others = [n for n in [*DEFAULT_KEY_ENV.values()] if n and n not in needed]
        print(f"{'key':<24} {'status':<14} used by")
        for name in needed + others:
            src = secret_source(name, dotenv)
            users: list[str] = []
            for p in (cfg.providers if cfg else []):
                if name in p.secret_names and p.enabled:
                    group = p.id.split(":")[0]
                    n = sum(1 for q in cfg.providers if q.enabled and q.id.split(":")[0] == group)
                    label = f"{group} ({n} models)" if ":" in p.id else p.id
                    if label not in users:
                        users.append(label)
            if cfg and cfg.analysis.provider:
                ap = cfg.provider(cfg.analysis.provider)
                if ap and name in ap.secret_names and ap.id not in users:
                    users.append(f"analyst ({ap.id})" if ap.id != "analyst" else "analyst")
            if name in others and not src:
                continue
            status = f"set ({src})" if src else ("MISSING" if users else "-")
            print(f"{name:<24} {status:<14} {', '.join(users) or '-'}")
        print(f"\nKeychain: {'available' if keychain_available() else 'not available (pip install keyring)'}."
              "  Values are never shown.")
        return

    if not args.name or not valid_name(args.name):
        sys.exit("give a key name in UPPER_CASE, e.g.  aivis keys set OPENROUTER_API_KEY")
    if action == "set":
        if args.stdin:
            value = sys.stdin.readline().strip()
        else:
            value = getpass.getpass(f"{args.name} (input hidden): ").strip()
        if not value:
            sys.exit("nothing entered; key not changed")
        shadowed = shadowed_by_env(args.name, dotenv)
        try:
            where = set_secret(args.name, value, args.store, dotenv)
        except (ValueError, RuntimeError) as e:
            sys.exit(str(e))
        print(f"saved {args.name} to {'the OS keychain' if where == 'keychain' else dotenv}")
        if shadowed:
            print(f"warning: {args.name} is also set as an environment variable in your shell, and that value "
                  f"takes precedence. Remove it (unset {args.name}, and from your shell profile) to use the saved key.",
                  file=sys.stderr)
    elif action == "delete":
        removed = delete_secret(args.name, dotenv)
        print(f"removed {args.name} from {', '.join(removed)}" if removed else f"{args.name} was not stored by aivis "
              "(an environment variable or *_FILE secret has to be removed where it is set)")


def _run_metrics(args):
    from .reporting import metrics_with_delta
    from .store import Store
    cfg = _cfg(args)
    store = Store(cfg.db_path)
    run_id = args.run_id or store.latest_run_id()
    if not run_id or not store.get_run(run_id):
        sys.exit("run not found")
    return cfg, metrics_with_delta(store, run_id)


def cmd_report(args) -> None:
    """Write a Markdown report for a run, including changes since the previous run."""
    from .reporting import markdown_report
    _, m = _run_metrics(args)
    text = markdown_report(m, top=args.top)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text)
        print(f"wrote {out}")
    else:
        print(text)


def cmd_alerts(args) -> None:
    """Compare a run with the previous one. Exit code 2 when something needs attention."""
    from .reporting import check_alerts, send_webhook
    from .secrets import get_secret, redact
    _, m = _run_metrics(args)
    if not m.get("delta"):
        print("No earlier run to compare with.")
        return
    alerts = check_alerts(m, visibility_drop=args.visibility_drop, rank_drop=args.rank_drop,
                          sentiment_drop=args.sentiment_drop)
    for a in alerts:
        print(f"ALERT  {a}")
    if not alerts:
        print(f"No alerts: {m['target']} is rank {m.get('target_rank')}, visibility "
              f"{(m['overall'].get(m['target']) or {}).get('visibility')}%.")
    url = get_secret(args.webhook_env)
    if url and (alerts or args.always_notify):
        try:
            send_webhook(url, m, alerts)
            print(f"sent to the webhook in {args.webhook_env}")
        except Exception as e:
            print(redact(f"webhook failed: {type(e).__name__}: {e}", [url]), file=sys.stderr)
    if alerts:
        sys.exit(2)


def cmd_audit(args) -> None:
    """Check whether AI engines can reach, find and read your site."""
    from .audit import audit_site
    domain = args.domain
    if not domain:
        cfg = _cfg(args)
        if not cfg.brand.domains:
            sys.exit("Give a domain (aivis audit example.com) or set brand.domains in config.yaml.")
        domain = cfg.brand.domains[0]
    res = audit_site(domain, pages=args.page or [])
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        icon = {"pass": "ok  ", "warn": "warn", "fail": "FAIL"}
        print(f"AI readiness of {res['site']}: {res['score']}/100  "
              f"({res['summary']['pass']} ok, {res['summary']['warn']} warnings, {res['summary']['fail']} failures)\n")
        group = None
        for c in res["checks"]:
            if c["group"] != group:
                group = c["group"]
                print(f"{group.upper()}")
            print(f"  [{icon[c['level']]}] {c['title']}: {c['detail']}")
            if c["fix"]:
                print(f"         -> {c['fix']}")
        blocked = [b["bot"] for b in res.get("bots", []) if not b["allowed"]]
        if blocked:
            print(f"\nBlocked in robots.txt: {', '.join(blocked)}")
    if args.strict and res["summary"]["fail"]:
        sys.exit(2)


def cmd_logs(args) -> None:
    """Which AI crawlers visit your site, from your own access logs."""
    from .logs import analyse_files
    res = analyse_files(args.files, top=args.top)
    if args.json:
        print(json.dumps(res, indent=2))
        return
    print(f"{res['parsed']} of {res['lines']} log lines parsed; {res['ai_hits']} requests from AI bots.")
    k = res["by_kind"]
    print(f"  search index: {k['search']}   live user requests: {k['user']}   training: {k['training']}\n")
    if not res["bots"]:
        print("No AI bot requests found. Check that the log includes user agents (combined format or JSON lines).")
        return
    print(f"{'bot':<22} {'operator':<12} {'kind':<9} {'hits':>7} {'pages':>6} {'errors':>6}  last seen")
    for b in res["bots"]:
        print(f"{b['bot']:<22} {b['operator']:<12} {b['kind']:<9} {b['hits']:>7} {b['pages']:>6} {b['errors']:>6}  {b['last_day']}")
    print("\nMost-read pages")
    for p in res["top_pages"]:
        print(f"  {p['hits']:>6}  {p['path'][:70]:<70} {', '.join(p['bots'])}")
    if res["errors"]:
        print("\nErrors served to AI bots (fix these: a bot that gets an error cannot cite the page)")
        for e in res["errors"]:
            print(f"  {e['hits']:>6}  {e['status']}  {e['path'][:60]:<60} {e['bot']}")
    print(f"\n{res['note']}")


def cmd_prompts(args) -> None:
    """Check the prompt set for bias and coverage problems."""
    from .promptaudit import audit_prompts
    res = audit_prompts(_cfg(args))
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        s = res["summary"]
        print(f"Prompt set: {res['score']}/100  ({res['prompts']} prompts, {res['ranked_prompts']} feed the score, "
              f"{res['answers_per_run']} ranked answers per run)")
        print(f"  {s['fail']} problems, {s['warn']} warnings, {s['info']} notes\n")
        icon = {"fail": "FAIL", "warn": "warn", "info": "note"}
        for i in res["issues"]:
            where = f" {i['prompt_id']}: \"{i['text'][:70]}\"" if i["prompt_id"] else ""
            print(f"[{icon[i['level']]}]{where}\n       {i['issue']}\n       -> {i['fix']}")
        print("\nCoverage")
        for dim, counts in res["coverage"].items():
            if counts:
                print(f"  {dim:<9} " + ", ".join(f"{k} ({v})" for k, v in list(counts.items())[:8]))
    if args.strict and res["summary"]["fail"]:
        sys.exit(2)


def cmd_pages(args) -> None:
    """Snapshot the pages engines cite, and show what changed between snapshots."""
    from . import pages
    from .store import Store
    cfg = _cfg(args)
    store = Store(cfg.db_path)
    if args.action == "snapshot":
        urls = list(args.url or [])
        if not urls:
            run_id = store.latest_run_id()
            urls = pages.own_urls(store, run_id, cfg.brand.domains) if run_id else \
                [f"https://{d}/" for d in cfg.brand.domains[:1]]
        if not urls:
            sys.exit("Nothing to snapshot: set brand.domains in config.yaml or pass --url.")
        for r in pages.snapshot(store, urls):
            state = "new" if r["new"] else "changed" if r["changed"] else "same"
            print(f"  [{state:<7}] {r['status']}  {r['words']:>6} words  {r['url']}")
        return
    rows = pages.changes(store, only_changed=not args.all)
    if args.json:
        print(json.dumps(rows, indent=2))
        return
    if not rows:
        print("No changes between the two latest snapshots. (Each page needs two: run `aivis pages snapshot` after each run.)")
        return
    for d in rows:
        print(f"\n{d['url']}\n  {d['from'][:16]} -> {d['to'][:16]}   words {d['words'][0]} -> {d['words'][1]}"
              + (f"   status {d['status'][0]} -> {d['status'][1]}" if d["status"][0] != d["status"][1] else ""))
        if d["citations"][1] is not None:
            print(f"  citations: {d['citations'][0] if d['citations'][0] is not None else '–'} -> {d['citations'][1]}")
        if d["title"]:
            print(f"  title: \"{d['title'][0]}\" -> \"{d['title'][1]}\"")
        for s in d["added"]:
            print(f"  + {s[:160]}")
        for s in d["removed"]:
            print(f"  - {s[:160]}")
        more = d["added_total"] + d["removed_total"] - len(d["added"]) - len(d["removed"])
        if more > 0:
            print(f"  ... and {more} more changed sentence(s)")


def cmd_traffic(args) -> None:
    """Visits from AI assistants, and Google pages that no AI answer cites."""
    from . import traffic
    from .logs import _open
    reports, gsc = [], None
    if args.logs:
        reports.append(traffic.referrals_from_logs((ln for f in args.logs for ln in _open(Path(f))), args.top))
    if args.ga4_csv:
        reports.append(traffic.referrals_from_rows(traffic.read_csv(args.ga4_csv), args.top, "ga4-csv"))
    if args.gsc_csv:
        gsc = traffic.gsc_pages_from_rows(traffic.read_csv(args.gsc_csv))
    if args.ga4_property or args.gsc_site:
        try:
            token = traffic.google_token()
            if args.ga4_property:
                reports.append(traffic.ga4_referrals(args.ga4_property, token, args.days, top=args.top))
            if args.gsc_site:
                gsc = traffic.gsc_pages(args.gsc_site, token, args.days)
        except Exception as e:
            sys.exit(f"Google API: {e}")
    if not reports and gsc is None:
        sys.exit("Give a source: --logs FILES, --ga4-csv FILE, --gsc-csv FILE, --ga4-property ID or --gsc-site URL.")
    uncited = None
    if gsc is not None:
        from .store import Store
        cfg = _cfg(args)
        store = Store(cfg.db_path)
        run_id = store.latest_run_id()
        uncited = traffic.uncited_pages(gsc, store.answers(run_id) if run_id else [], args.top)
    if args.json:
        print(json.dumps({"referrals": reports, "search_console": uncited}, indent=2))
        return
    for r in reports:
        share = f" ({r['ai_share']}% of {r['total_visits']})" if r["ai_share"] is not None else ""
        print(f"[{r['source']}] {r['ai_visits']} visits from AI assistants{share}")
        for e, n in r["by_engine"].items():
            print(f"  {e:<12} {n:>7}")
        if r["pages"]:
            print("  Landing pages")
            for p in r["pages"]:
                print(f"  {p['visits']:>7}  {p['page'][:64]:<64} {', '.join(p['engines'])}")
        print()
    if uncited is not None:
        print(f"Search Console: {uncited['cited']} of {uncited['pages']} pages with Google traffic were cited in the latest run.")
        if uncited["uncited"]:
            print("Pages Google ranks that no AI answer cited (closest wins: make them quotable, add facts and structure)")
            for p in uncited["uncited"]:
                print(f"  {p['clicks']:>6} clicks  {p['impressions']:>7} impr.  {p['page'][:80]}")


def cmd_mcp(args) -> None:
    """Serve the tracker to Claude and other MCP clients over stdio. Starts without a config, so the
    first setup can happen from the chat (setup_from_website)."""
    from .mcp_server import Server, default_config_path
    Server(config_path=Path(args.config).expanduser().resolve() if args.config else default_config_path()).serve()


def cmd_connections(args) -> None:
    """What is connected, and how to connect the rest."""
    from .config import default_config_path
    from .connections import all_status
    env = (Path(args.config).expanduser() if args.config else default_config_path()).parent / ".env"
    if env.exists():
        from dotenv import load_dotenv
        load_dotenv(env, interpolate=False)
    for s in all_status(fresh=True):
        print(f"  {'yes' if s['ready'] else 'no ':<4} {s['name']:<36} " + (s["paid_by"] if s["ready"] else f"{s['reason']} {s['fix']}"))
    print("\nAny one is enough. Choose models with: aivis models")


def cmd_models(args) -> None:
    """Choose models on a local page, or list what a connection offers."""
    from .config import default_config_path
    from .connections import list_models
    if args.connection:
        try:
            for m in list_models(args.connection, args.search or ""):
                print(f"  {m['id']:<44} {m['name']}")
        except (ValueError, OSError) as e:
            sys.exit(str(e))
        return
    from .picker import make_server
    path = Path(args.config).expanduser().resolve() if args.config else default_config_path()
    srv, url = make_server(path)
    print(f"Choose your models here (only opens on this computer):\n  {url}\nPress Ctrl-C when you are done.", flush=True)
    if not args.no_browser:
        import webbrowser
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


def cmd_export(args) -> None:
    from .metrics import compute_metrics
    from .store import Store
    cfg = _cfg(args)
    store = Store(cfg.db_path)
    run_id = args.run_id or store.latest_run_id()
    run = store.get_run(run_id) if run_id else None
    if not run:
        sys.exit("run not found")
    answers = store.answers(run_id)
    out = Path(args.out or f"exports/{run_id}.{args.format}")
    out.parent.mkdir(parents=True, exist_ok=True)
    if args.format == "json":
        out.write_text(json.dumps({"metrics": compute_metrics(run, answers), "answers": answers}, indent=2))
    else:
        with out.open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["run_id", "provider", "model", "prompt_id", "category", "topic", "prompt", "repeat", "brand", "mentioned",
                        "position", "count", "sentiment", "citations", "own_domain_citations", "latency_ms", "error"])
            brands = [b["name"] for b in run["config"].get("brands", [])]
            for a in answers:
                by_brand = {m["brand"]: m for m in a["mentions"]}
                for b in brands:
                    m = by_brand.get(b)
                    w.writerow([run_id, a["provider_id"], a["model"], a["prompt_id"], a["category"], a["topic"], a["prompt_text"],
                                a["repeat_index"], b, int(bool(m)), m["position"] if m else "", m["count"] if m else 0,
                                a["sentiment"].get(b, ""), len(a["citations"]),
                                sum(1 for c in a["citations"] if c.get("owner") == b), a["latency_ms"], a["error"] or ""])
    print(f"wrote {out}")


def cmd_setup(args) -> None:
    """Draft config.yaml from a website: brand profile, competitors, facts and a wide-to-niche prompt set."""
    from .config import load_config
    from .onboard import setup
    from .providers.base import ProviderError
    from .runner import build_analyst, plan
    from .config import default_config_path
    out = Path(args.output).expanduser() if args.output else Path(args.config).expanduser() if args.config else default_config_path()
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists() and not args.force:
        sys.exit(f"{out} exists. Use -o other.yaml, or --force to overwrite it.")
    import yaml
    from .config import config_from_dict
    from .connections import pending_path, starting_config
    try:
        template = starting_config(out)
        llm = build_analyst(config_from_dict(yaml.safe_load(template)), [], print)
    except (ProviderError, ValueError) as e:
        sys.exit(str(e))
    if llm is None:
        sys.exit("setup needs a model to read the site. `aivis connections` shows what you can connect.")
    try:
        text, prof = setup(args.domain, llm, template=template, n_prompts=args.count)
    except ValueError as e:
        sys.exit(str(e))
    out.write_text(text)
    pending_path(out).unlink(missing_ok=True)
    cfg = load_config(out)
    print(f"\nWrote {out}: {len(cfg.prompts)} prompts, {len(cfg.competitors)} competitors, {len(cfg.brand.facts)} facts.")
    from .promptaudit import audit_prompts
    res = audit_prompts(cfg)
    print(f"Prompt check: {res.get('score', '?')}/100. Details: aivis prompts -c {out}")
    pl = plan(cfg)
    est = (pl.get("estimate") or {}).get("total")
    print(f"A standard run: {pl['calls']} engine calls" + (f", about ${est:.2f}" if est else "") + ".")
    print(f"\nNext: review {out}, then  aivis run -c {out} -n 2  (smoke test)  and  aivis run -c {out} --preset standard")


def cmd_suggest(args) -> None:
    from .providers import build_provider
    from .providers.base import ProviderError
    from .runner import build_analyst, build_providers
    from .suggest import suggest, write_suggestions
    cfg = _cfg(args)
    llm = build_analyst(cfg, build_providers(cfg, log=lambda s: None), print)
    if args.provider:
        pc = cfg.provider(args.provider)
        if not pc:
            sys.exit(f"no provider '{args.provider}' in config")
        try:
            llm = build_provider(pc, cfg.run)
        except ProviderError as e:
            sys.exit(str(e))
    if llm is None:
        sys.exit("No provider can generate suggestions. Set analysis.provider and its API key.")
    print(f"Asking {llm.cfg.id} ({llm.model}) for {args.count} prompts and competitor ideas...")
    data = suggest(cfg, llm, args.count)
    out = write_suggestions(data, Path(args.out))
    print(f"wrote {out}: {len(data['prompts'])} prompts, {len(data['competitors'])} competitors. Review and paste into config.yaml.")


def cmd_discover(args) -> None:
    """Propose competitors from what the engines recommended; --apply adds them and re-scores the run."""
    from . import discover
    from .config import load_config
    from .store import Store
    cfg = _cfg(args)
    store = Store(cfg.db_path)
    done = [r["id"] for r in store.list_runs() if r["status"] in ("done", "partial", "aborted") and r.get("brand") == cfg.brand.name]
    run_ids = [args.run_id] if args.run_id else done[:max(1, args.runs)]
    if not run_ids or not all(store.get_run(r) for r in run_ids):
        sys.exit("run not found. Run `aivis run` first.")
    res = discover.candidates(store, run_ids, cfg, min_answers=args.min_answers, min_share=args.min_share, top=args.top)
    if args.json:
        print(json.dumps(res, indent=2))
    elif not res["answers"]:
        sys.exit("No analysed answers in that run. Discovery needs the analyst (analysis.enabled: true).")
    elif not res["candidates"]:
        print(f"No untracked alternative recurs in {res['answers']} answers. Your competitor list covers what the engines say.")
        return
    else:
        print(f"Alternatives the engines named that you do not track ({res['answers']} unbranded answers, "
              f"{len(run_ids)} run(s)):\n")
        print(f"  {'name':<32} {'answers':>7} {'share':>6} {'engines':>7} {'prompts':>7}  domain (guess)")
        for c in res["candidates"]:
            print(f"  {c['name'][:32]:<32} {c['answers']:>7} {c['share']:>5}% {c['engines']:>7} {c['prompts']:>7}  "
                  f"{(c['domains'] or ['?'])[0]}")
        if res["below_threshold"]:
            print(f"\n  ({res['below_threshold']} more named too rarely to count)")
    if not args.json and (res.get("missing_domains") or res.get("missing_aliases")):
        print("\nAlso check the brands you already track (add these by hand in config.yaml):")
        for b, doms in (res.get("missing_domains") or {}).items():
            print(f"  {b}: engines cite {', '.join(f'{d} ({n}x)' for d, n in doms)}, which is not in its domains")
        for b, names in (res.get("missing_aliases") or {}).items():
            print(f"  {b}: answers also call it {', '.join(sorted(set(names)))}; add as aliases")
    if not args.apply:
        if not args.json and res["candidates"]:
            print("\nAdd them with `aivis discover --apply` (then stored answers are re-scored), or paste:\n")
            print(discover.to_yaml(res["candidates"]))
        return
    n = discover.apply_to_config(Path(cfg.source_path), res["candidates"])
    cfg = load_config(cfg.source_path)
    for rid in run_ids:
        out = discover.rescan(store, rid, cfg)
        print(f"added {n} competitor(s) to {cfg.source_path}; re-scored {out['answers']} answers of run {rid}")


def cmd_reanalyse(args) -> None:
    """Run the analyst again on a stored run (no engine calls; costs one analyst call per answer)."""
    from .runner import reanalyse
    from .store import Store
    cfg = _cfg(args)
    store = Store(cfg.db_path)
    run_id = args.run_id or store.latest_run_id()
    if not run_id or not store.get_run(run_id):
        sys.exit("run not found")
    if args.dry_run:
        from .judge import ANALYSIS_VERSION
        from . import discover
        discover.rescan(store, run_id, cfg)
        rows = [a for a in store.answers(run_id) if not a.get("error") and (a.get("text") or "").strip()]
        miss = [a for a in rows if not a["analysis"] or any(m["brand"] not in (a["analysis"].get("roles") or {}) for m in a["mentions"])]
        old = [a for a in rows if (a["analysis"].get("v") or 1) < ANALYSIS_VERSION]
        print(f"run {run_id}: {len(rows)} answers; missing labels: {len(miss)}; older analysis version: {len(old)}")
        print("  --scope missing re-analyses the first group, --scope old both, --scope all every answer.")
        return
    from .connections import usable
    from .providers.base import ProviderError
    try:
        cfg, notes = usable(cfg, engines_needed=False)
        for note in notes:
            print(note, file=sys.stderr)
        reanalyse(cfg, run_id, scope=args.scope, max_cost=args.max_cost)
    except (ProviderError, ValueError) as e:
        sys.exit(str(e))


def cmd_rescan(args) -> None:
    """Re-detect mentions in stored answers with the current brand list (no engine calls)."""
    from . import discover
    from .store import Store
    cfg = _cfg(args)
    store = Store(cfg.db_path)
    run_id = args.run_id or store.latest_run_id()
    if not run_id or not store.get_run(run_id):
        sys.exit("run not found")
    out = discover.rescan(store, run_id, cfg)
    print(f"re-scored {out['answers']} answers of run {run_id}"
          + (f"; new brands: {', '.join(out['brands_added'])}" if out["brands_added"] else ""))
    for b, (old, new) in out["mentions"].items():
        if old != new:
            print(f"  {b}: {old} -> {new} answers")


def cmd_schedule(args) -> None:
    """Print (never install) a cron line or launchd plist that runs `aivis run` on a schedule."""
    exe = _q(shutil.which("aivis")) if shutil.which("aivis") else f"{_q(sys.executable)} -m aivis"
    cfg_path = _cfg(args).source_path
    workdir = cfg_path.parent
    log = workdir / "data" / "aivis-schedule.log"
    # The shell opens the log before aivis starts, so make sure its folder exists first.
    cmd = (f"cd {_q(workdir)} && mkdir -p {_q(log.parent)} && "
           f"{exe} -c {_q(cfg_path)} run --notes scheduled >> {_q(log)} 2>&1")
    hour, minute = args.at.split(":")
    if args.format == "cron":
        dow = {"daily": "*", "weekly": "1"}[args.every]
        print("# Add with `crontab -e`:")
        print(f"{int(minute)} {int(hour)} * * {dow} {cmd}")
        return
    label = "com.aivis.run"
    cal = f"<key>Hour</key><integer>{int(hour)}</integer><key>Minute</key><integer>{int(minute)}</integer>"
    if args.every == "weekly":
        cal += "<key>Weekday</key><integer>1</integer>"
    print(f"<!-- Save as ~/Library/LaunchAgents/{label}.plist, then: launchctl load ~/Library/LaunchAgents/{label}.plist -->")
    print(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{label}</string>
  <key>ProgramArguments</key><array><string>/bin/zsh</string><string>-lc</string><string>{cmd}</string></array>
  <key>StartCalendarInterval</key><dict>{cal}</dict>
  <key>WorkingDirectory</key><string>{workdir}</string>
</dict></plist>""")


def _q(p) -> str:
    import shlex
    return shlex.quote(str(p))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="aivis", description="Track how your brand ranks in AI search engines.")
    ap.add_argument("-c", "--config", default=None, help="config file (default: $AIVIS_CONFIG, ./config.yaml if it exists, else ~/.aivis/config.yaml)")
    ap.add_argument("--version", action="version", version=f"aivis {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="create config.yaml and .env from the examples").set_defaults(fn=cmd_init)

    p = sub.add_parser("check", help="live-test every enabled provider with a tiny prompt")
    p.add_argument("-p", "--providers", nargs="*", help="only these provider ids")
    p.set_defaults(fn=cmd_check)

    p = sub.add_parser("run", help="run all prompts against all enabled providers")
    p.add_argument("-p", "--providers", nargs="*", help="only these provider ids")
    p.add_argument("-n", "--limit", type=int, help="only N prompts, a balanced sample of wide/segment/niche (smoke test)")
    p.add_argument("--preset", choices=["quick", "standard", "thorough"],
                   help="quick: 20 prompts once; standard: every prompt once; thorough: every prompt 3 times")
    p.add_argument("-r", "--repeats", type=int, help="override run.repeats")
    p.add_argument("--no-sentiment", "--no-analysis", dest="no_sentiment", action="store_true",
                   help="skip the analyst (sentiment, perception, competitor discovery)")
    p.add_argument("--dry-run", action="store_true", help="show what would run and which keys are missing")
    p.add_argument("--max-cost", type=float, metavar="USD", help="stop sending requests once reported cost reaches this")
    p.add_argument("--resume", metavar="RUN_ID", help="continue an interrupted run; stored answers are kept")
    p.add_argument("--json", action="store_true", help="print metrics as JSON when done (logs go to stderr)")
    p.add_argument("--notes", help="free-text note stored with the run")
    p.add_argument("--summary", action="store_true", help="print the ranking table when done")
    p.set_defaults(fn=cmd_run)

    sub.add_parser("runs", help="list stored runs").set_defaults(fn=cmd_runs)

    p = sub.add_parser("show", help="print the ranking table for a run (default: latest)")
    p.add_argument("run_id", nargs="?")
    p.add_argument("--json", action="store_true", help="machine-readable metrics on stdout")
    p.set_defaults(fn=cmd_show)

    p = sub.add_parser("export", help="export a run to CSV or JSON")
    p.add_argument("run_id", nargs="?")
    p.add_argument("-f", "--format", choices=["csv", "json"], default="csv")
    p.add_argument("-o", "--out")
    p.set_defaults(fn=cmd_export)

    p = sub.add_parser("report", help="Markdown report for a run, with changes since the previous run")
    p.add_argument("run_id", nargs="?")
    p.add_argument("-o", "--out", help="write to a file instead of stdout")
    p.add_argument("--top", type=int, default=10)
    p.set_defaults(fn=cmd_report)

    p = sub.add_parser("prompts", help="check the prompt set for bias and coverage problems")
    p.add_argument("--json", action="store_true")
    p.add_argument("--strict", action="store_true", help="exit 2 if a prompt is biased")
    p.set_defaults(fn=cmd_prompts)

    p = sub.add_parser("pages", help="snapshot the pages engines cite and show what changed")
    p.add_argument("action", choices=["snapshot", "diff"])
    p.add_argument("--url", action="append", help="page to snapshot (default: your pages cited in the latest run)")
    p.add_argument("--all", action="store_true", help="diff: include unchanged pages")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_pages)

    p = sub.add_parser("traffic", help="visits from AI assistants; Google pages that are never cited")
    p.add_argument("--logs", nargs="+", metavar="FILE", help="access logs (referrer or utm_source names the assistant)")
    p.add_argument("--ga4-csv", help="GA4 export with a source column and a sessions column")
    p.add_argument("--gsc-csv", help="Search Console export: Performance > Pages")
    p.add_argument("--ga4-property", help="GA4 property id, read through the Data API")
    p.add_argument("--gsc-site", help="Search Console property, e.g. sc-domain:example.com")
    p.add_argument("--days", type=int, default=28)
    p.add_argument("--top", type=int, default=20)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_traffic)

    sub.add_parser("connections", help="which AI accounts are connected, and how to connect the others").set_defaults(fn=cmd_connections)

    p = sub.add_parser("models", help="choose the models to ask, on a small local page")
    p.add_argument("connection", nargs="?", help="only list this connection's models, e.g. codex")
    p.add_argument("--search", help="filter the list")
    p.add_argument("--no-browser", action="store_true", help="print the link without opening it")
    p.set_defaults(fn=cmd_models)

    sub.add_parser("mcp", help="MCP server over stdio: set up, run and read results from Claude").set_defaults(fn=cmd_mcp)

    p = sub.add_parser("alerts", help="compare a run with the previous one; exit 2 on drops (for cron / CI)")
    p.add_argument("run_id", nargs="?")
    p.add_argument("--visibility-drop", type=float, default=5.0, help="points of visibility lost (default 5)")
    p.add_argument("--rank-drop", type=int, default=1, help="places lost (default 1)")
    p.add_argument("--sentiment-drop", type=float, default=10.0)
    p.add_argument("--webhook-env", default="AIVIS_WEBHOOK_URL",
                   help="name of the secret holding an https webhook URL (Slack-compatible)")
    p.add_argument("--always-notify", action="store_true", help="post to the webhook even without alerts")
    p.set_defaults(fn=cmd_alerts)

    p = sub.add_parser("audit", help="check that AI engines can reach, find and read your site")
    p.add_argument("domain", nargs="?", help="default: the first brand domain in config.yaml")
    p.add_argument("--page", action="append", help="extra path or URL to check (repeatable)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--strict", action="store_true", help="exit 2 if any check fails")
    p.set_defaults(fn=cmd_audit)

    p = sub.add_parser("logs", help="AI crawler analytics from your web server access logs")
    p.add_argument("files", nargs="+", help="access log files (combined format or JSON lines, .gz ok)")
    p.add_argument("--top", type=int, default=15)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_logs)

    p = sub.add_parser("suggest", help="draft prompts and competitors from your brand description")
    p.add_argument("-n", "--count", type=int, default=60, help="discovery prompts to draft (default 60)")
    p.add_argument("-p", "--provider", help="provider id to ask (default: analysis.provider)")
    p.add_argument("-o", "--out", default="suggestions.yaml")
    p.set_defaults(fn=cmd_suggest)

    p = sub.add_parser("discover", help="propose competitors from what the engines actually recommended")
    p.add_argument("run_id", nargs="?", help="default: the latest runs")
    p.add_argument("--runs", type=int, default=1, help="how many of the latest runs to read (default 1)")
    p.add_argument("--min-answers", type=int, default=2, help="named in at least this many answers (default 2)")
    p.add_argument("--min-share", type=float, default=3.0, help="and in at least this percent of answers (default 3)")
    p.add_argument("--top", type=int, default=15)
    p.add_argument("--apply", action="store_true", help="add them to config.yaml and re-score the stored answers")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_discover)

    p = sub.add_parser("setup", help="draft config.yaml from your website: brand, competitors, facts, prompts")
    p.add_argument("domain", help="your website, e.g. example.com")
    p.add_argument("-o", "--output", help="where to write it (default: ./config.yaml if it exists, else ~/.aivis/config.yaml)")
    p.add_argument("-n", "--count", type=int, default=60, help="discovery prompts to draft (default 60)")
    p.add_argument("--force", action="store_true", help="overwrite the output file")
    p.set_defaults(fn=cmd_setup)

    p = sub.add_parser("reanalyse", aliases=["reanalyze"],
                       help="run the analyst again on a stored run: labels for new brands, lost or older analyses")
    p.add_argument("run_id", nargs="?")
    p.add_argument("--scope", choices=["missing", "old", "all"], default="missing")
    p.add_argument("--max-cost", type=float, metavar="USD", help="stop once the analyst's reported cost reaches this")
    p.add_argument("--dry-run", action="store_true", help="count what would be re-analysed, without calls")
    p.set_defaults(fn=cmd_reanalyse)

    p = sub.add_parser("rescan", help="re-score a stored run with the current brand list (no engine calls)")
    p.add_argument("run_id", nargs="?")
    p.set_defaults(fn=cmd_rescan)

    p = sub.add_parser("keys", help="list, set or delete API keys (stored in the OS keychain or .env, never printed)")
    p.add_argument("action", nargs="?", choices=["list", "set", "delete"])
    p.add_argument("name", nargs="?", help="e.g. OPENROUTER_API_KEY")
    p.add_argument("--store", choices=["auto", "keychain", "dotenv"], default="auto")
    p.add_argument("--stdin", action="store_true", help="read the value from stdin (for scripts) instead of a prompt")
    p.set_defaults(fn=cmd_keys)

    p = sub.add_parser("schedule", help="print a cron line or launchd plist for recurring runs (installs nothing)")
    p.add_argument("--every", choices=["daily", "weekly"], default="weekly")
    p.add_argument("--at", default="07:00", help="HH:MM local time")
    p.add_argument("--format", choices=["cron", "launchd"], default="cron")
    p.set_defaults(fn=cmd_schedule)

    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
