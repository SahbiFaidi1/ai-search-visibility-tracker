"""v3.2: confidence intervals, deltas, segments, objections, fact checks, audit, logs, reports, alerts."""
import json
import textwrap

import pytest

from aivis.audit import audit_site
from aivis.bots import classify
from aivis.config import AnalysisConfig, load_config
from aivis.judge import analyse_answer, parse_analysis
from aivis.logs import analyse_logs, parse_line
from aivis.metrics import compare, compute_metrics, wilson
from aivis.models import Citation
from aivis.providers.mock import MockProvider
from aivis.reporting import check_alerts, markdown_report, metrics_with_delta, send_webhook
from aivis.runner import run_tracking
from aivis.store import Store

CONFIG = """
brand:
  name: Acme
  domains: [acme.com]
  facts:
    - Acme was founded in 2019
    - Acme is headquartered in Berlin
competitors:
  - {name: Globex, domains: [globex.com]}
prompts:
  - {text: best tools for founders, persona: founder, intent: commercial, market: de, tags: [top]}
  - {text: how do teams plan work, persona: manager, intent: informational, tags: [top, mid]}
providers:
  - {id: m, type: mock}
analysis: {provider: m}
storage: {db: data/v32.db}
"""


@pytest.fixture
def cfg(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text(textwrap.dedent(CONFIG))
    return load_config(p)


def test_wilson_interval():
    assert wilson(0, 0) is None
    lo, hi = wilson(5, 10)
    assert 20 < lo < 30 and 70 < hi < 80          # 50% of 10 is a wide range
    lo2, hi2 = wilson(500, 1000)
    assert hi2 - lo2 < 7                          # and a narrow one at n=1000
    assert wilson(0, 5)[0] == 0.0 and wilson(5, 5)[1] == 100.0


def test_config_reads_segments_and_facts(cfg):
    p = cfg.prompts[0]
    assert (p.persona, p.intent, p.market, p.tags) == ("founder", "commercial", "DE", ["top"])
    assert cfg.brand.facts == ["Acme was founded in 2019", "Acme is headquartered in Berlin"]


def test_analyst_parses_objections_and_fact_checks():
    facts = ["Founded in 2019", "Based in Berlin"]
    raw = json.dumps({
        "brands": {"Acme": {"sentiment": "neutral", "descriptors": ["early stage"], "objections": ["Too expensive.", "slow"]}},
        "other_brands": [],
        "fact_checks": [{"fact": 2, "verdict": "contradicted", "claim": "Acme is based in Munich"},
                        {"fact": 2, "verdict": "supported", "claim": "dup"}, {"fact": 9, "verdict": "supported"},
                        {"fact": 1, "verdict": "maybe"}],
    })
    out = parse_analysis(raw, ["Acme"], ["Acme", "Globex"], AnalysisConfig(), facts=facts)
    assert out["objections"] == {"Acme": ["Too expensive", "slow"]}
    assert out["facts"] == [{"fact": "Based in Berlin", "verdict": "contradicted", "claim": "Acme is based in Munich"}]
    assert parse_analysis(raw, ["Acme"], ["Acme"], AnalysisConfig(objections=False))["objections"] == {}

    class Judge:
        def complete(self, prompt):
            self.prompt = prompt
            return raw
    j = Judge()
    analyse_answer(j, AnalysisConfig(), "q", "Acme is in Munich", ["Acme"], ["Acme"], target="Acme", facts=facts)
    assert "1. Founded in 2019" in j.prompt and "2. Based in Berlin" in j.prompt
    analyse_answer(j, AnalysisConfig(), "q", "Globex only", ["Globex"], ["Acme", "Globex"], target="Acme", facts=facts)
    assert "Founded in 2019" not in j.prompt       # no fact check when the brand is not in the answer


def _answer(i, mentions, analysis=None, cites=(), pid="p001", provider="m"):
    return {"id": i, "provider_id": provider, "provider_label": "Mock", "model": "x", "prompt_id": pid,
            "prompt_text": "best tools for founders", "category": "discovery", "text": "t", "error": None,
            "latency_ms": 1, "sentiment": {}, "analysis": analysis or {}, "usage": {},
            "mentions": [{"brand": b, "position": n, "count": 1} for n, b in enumerate(mentions, start=1)],
            "citations": [{"url": u, "domain": u.split("/")[2], "owner": "other", "category": "editorial", "kind": k}
                          for u, k in cites]}


RUN = {"id": "r2", "brand": "Acme", "status": "done", "started_at": "2026-12-02T00:00:00", "config": {
    "brands": [{"name": "Acme", "is_target": True, "facts": ["Founded in 2019"]}, {"name": "Globex"}],
    "prompts": [{"id": "p001", "persona": "founder", "intent": "commercial", "market": "DE", "tags": ["top"]},
                {"id": "p002", "persona": "manager", "tags": ["top", "mid"]}],
    "providers": [{"id": "m", "label": "Mock"}]}}


def test_metrics_sources_segments_objections_facts():
    answers = [
        _answer(1, ["Acme", "Globex"], {"objections": {"Acme": ["Too Expensive"]},
                                        "facts": [{"fact": "Founded in 2019", "verdict": "contradicted", "claim": "founded 2015"}]},
                [("https://a.com/1", "cited"), ("https://b.com/1", "retrieved")]),
        _answer(2, ["Globex"], {}, [("https://b.com/2", "cited"), ("https://a.com/1", "cited")], pid="p002"),
        _answer(3, ["Acme"], {"objections": {"Acme": ["too expensive"]},
                              "facts": [{"fact": "Founded in 2019", "verdict": "supported", "claim": "2019"}]},
                [("https://b.com/1", "cited")]),
    ]
    m = compute_metrics(RUN, answers)
    you = m["overall"]["Acme"]
    assert you["visibility"] == 66.7 and you["low_sample"] is True and you["visibility_ci"][0] < 66.7 < you["visibility_ci"][1]
    src = {s["domain"]: s for s in m["sources"]}
    assert src["a.com"]["position"] == 1.5 and src["b.com"]["position"] == 1.3
    assert (src["b.com"]["cited"], src["b.com"]["retrieved"]) == (2, 1)
    assert next(u for u in m["urls"] if u["url"] == "https://b.com/1")["retrieved"] == 1
    seg = m["segments"]
    assert {r["name"]: r["visibility"] for r in seg["persona"]} == {"founder": 100.0, "manager": 0.0}
    assert {r["name"]: r["answers"] for r in seg["tag"]} == {"top": 3, "mid": 1}
    assert [r["name"] for r in seg["market"]] == ["DE"] and "intent" in seg
    obj = m["objections"]["Acme"]
    assert obj[0]["objection"] == "too expensive" and obj[0]["count"] == 2 and obj[0]["answer_ids"] == [1, 3]
    f = m["facts"][0]
    assert (f["supported"], f["contradicted"], f["checked"]) == (1, 1, 2) and f["contradicted_pct"] is None
    assert f["claims"][0]["claim"] == "founded 2015" and "a.com" in f["domains"]
    titles = " | ".join(a["title"] for a in m["actions"])
    assert "Correct a wrong fact" in titles and "Answer the objection" in titles


def test_compare_and_alerts():
    prev_answers = [_answer(i, ["Acme", "Globex"]) for i in range(1, 41)]
    cur_answers = [_answer(i, ["Globex"]) for i in range(1, 41)]
    prev = compute_metrics({**RUN, "id": "r1", "started_at": "2026-12-01T00:00:00"}, prev_answers)
    cur = compute_metrics(RUN, cur_answers)
    d = compare(cur, prev)
    assert d["brands"]["Acme"]["visibility"] == -100.0 and d["brands"]["Acme"]["significant"] is True
    assert d["target_rank"] == 1 and d["previous_run"]["id"] == "r1"
    assert d["gaps_opened"] == ["p001"] and d["prompts"]["p001"] == -100.0
    cur["delta"] = d
    alerts = check_alerts(cur)
    assert any("Visibility fell 100" in a for a in alerts) and any("Rank dropped 1" in a for a in alerts)
    assert compare(cur, None) is None and check_alerts({**cur, "delta": None}) == []
    # a small, noisy move is not significant and raises no visibility alert
    a = compute_metrics(RUN, [_answer(1, ["Acme"]), _answer(2, ["Acme"]), _answer(3, ["Globex"])])
    b = compute_metrics(RUN, [_answer(1, ["Acme"]), _answer(2, ["Globex"]), _answer(3, ["Globex"])])
    b["delta"] = compare(b, a)
    assert b["delta"]["brands"]["Acme"]["significant"] is False
    assert not any("Visibility" in x for x in check_alerts(b))


def test_run_report_and_dashboard_delta(cfg):
    for _ in range(2):
        run_tracking(cfg, log=lambda s: None)
    store = Store(cfg.db_path)
    rid = store.latest_run_id()
    m = metrics_with_delta(store, rid)
    assert m["delta"] and m["delta"]["previous_run"]["id"] != rid
    assert set(m["segments"]) >= {"persona", "tag"}
    md = markdown_report(m)
    for part in ("# AI visibility report: Acme", "## Where you stand", "95% range", "## By persona", "## What to do next"):
        assert part in md
    from aivis.dashboard.app import create_app
    c = create_app(cfg.db_path, config_path=cfg.source_path).test_client()
    d = c.get(f"/api/run/{rid}").get_json()
    assert d["delta"]["previous_run"]["id"] == m["delta"]["previous_run"]["id"] and "facts" in d and "objections" in d
    first = store.list_runs()[-1]["id"]
    assert c.get(f"/api/run/{first}").get_json()["delta"] is None


def test_cli_report_and_alerts(cfg, capsys, tmp_path):
    from aivis.cli import main
    run_tracking(cfg, log=lambda s: None)
    main(["-c", str(cfg.source_path), "alerts"])
    assert "No earlier run" in capsys.readouterr().out
    out = tmp_path / "r" / "report.md"
    main(["-c", str(cfg.source_path), "report", "-o", str(out)])
    assert out.read_text().startswith("# AI visibility report: Acme")


def test_webhook_must_be_https():
    with pytest.raises(ValueError):
        send_webhook("http://example.com/hook", {"target": "A", "overall": {}, "ranking": [], "run": {"id": "x"}}, [])


# -- site audit ----------------------------------------------------------------------------------
GOOD_HTML = """<html><head><title>Acme: planning for teams</title>
<meta name="description" content="Acme helps teams plan."><link rel="canonical" href="https://acme.com/">
<script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"Organization","name":"Acme"},{"@type":"FAQPage"}]}</script>
</head><body><h1>Plan work</h1><p>""" + ("Acme helps teams plan and ship work together. " * 40) + "</p></body></html>"


def site(overrides=None, bot_status=200):
    pages = {"/": (200, GOOD_HTML), "/robots.txt": (200, "User-agent: *\nAllow: /\nSitemap: https://acme.com/sitemap.xml\n"),
             "/sitemap.xml": (200, "<urlset><url><loc>https://acme.com/</loc></url></urlset>"),
             "/llms.txt": (200, "# Acme\n- [Pricing](https://acme.com/pricing)\n")}
    pages.update(overrides or {})

    def fetch(url, ua):
        path = "/" + url.split("/", 3)[3] if url.count("/") >= 3 else "/"
        status, body = pages.get(path, (404, ""))
        if "GPTBot" in ua and path == "/":
            return (bot_status, {}, body if bot_status == 200 else "", 50)
        return (status, {}, body, 120)
    return fetch


def levels(res):
    return {c["id"]: c["level"] for c in res["checks"]}


def test_audit_healthy_site():
    res = audit_site("acme.com", fetch=site())
    assert res["score"] == 100 and res["summary"]["fail"] == 0
    assert res["pages"][0]["schema_types"] == ["Organization", "FAQPage"] and res["pages"][0]["words"] > 150
    assert all(b["allowed"] for b in res["bots"])


def test_audit_finds_problems():
    robots = "User-agent: GPTBot\nDisallow: /\n\nUser-agent: OAI-SearchBot\nDisallow: /\n\nUser-agent: *\nAllow: /\n"
    spa = "<html><head><title>App</title><meta name='robots' content='noindex'></head><body><div id='root'></div><script src='a.js'></script></body></html>"
    res = audit_site("https://acme.com/", fetch=site({"/": (200, spa), "/robots.txt": (200, robots),
                                                       "/sitemap.xml": (404, ""), "/llms.txt": (200, "<html>not found</html>")}, bot_status=403))
    lv = levels(res)
    assert lv["bot_access"] == "fail" and lv["robots"] == "fail" and lv["no_js"] == "fail" and lv["meta_robots"] == "fail"
    assert lv["sitemap"] == "warn" and lv["llms_txt"] == "warn" and lv["schema"] == "warn"
    blocked = {b["bot"] for b in res["bots"] if not b["allowed"]}
    assert blocked == {"GPTBot", "OAI-SearchBot"}
    assert all(c["fix"] for c in res["checks"] if c["level"] != "pass")
    # training-only block is a warning, not a failure
    res2 = audit_site("acme.com", fetch=site({"/robots.txt": (200, "User-agent: GPTBot\nDisallow: /\n")}))
    assert levels(res2)["robots"] == "warn"
    down = audit_site("acme.com", fetch=lambda u, ua: (0, {}, "", 1))
    assert down["score"] == 0 and levels(down) == {"reachable": "fail"}


def test_audit_rejects_non_http():
    from aivis.audit import http_fetch
    with pytest.raises(ValueError):
        http_fetch("file:///etc/passwd", "x")


# -- crawler logs ---------------------------------------------------------------------------------
def test_bot_classification():
    assert classify("Mozilla/5.0 (compatible; GPTBot/1.2; +https://openai.com/gptbot)") == ("GPTBot", "OpenAI", "training")
    assert classify("Mozilla/5.0 AppleWebKit; compatible; ChatGPT-User/1.0")[2] == "user"
    assert classify("Mozilla/5.0 (Applebot-Extended/0.1)")[0] == "Applebot-Extended"
    assert classify("Mozilla/5.0 (Macintosh) Chrome/131 Safari/537") is None


def test_log_analysis():
    lines = [
        '1.2.3.4 - - [10/Oct/2026:13:55:36 +0000] "GET /pricing?x=1 HTTP/1.1" 200 2326 "-" "Mozilla/5.0 (compatible; GPTBot/1.2)"',
        '1.2.3.4 - - [10/Oct/2026:13:56:00 +0000] "GET /pricing HTTP/1.1" 200 2326 "-" "Mozilla/5.0; ChatGPT-User/1.0"',
        '1.2.3.5 - - [11/Oct/2026:09:00:00 +0000] "GET /old-page HTTP/1.1" 404 10 "-" "PerplexityBot/1.0"',
        '9.9.9.9 - - [11/Oct/2026:09:01:00 +0000] "GET / HTTP/1.1" 200 10 "-" "Mozilla/5.0 Chrome/131"',
        json.dumps({"ClientRequestUserAgent": "ClaudeBot/1.0", "ClientRequestURI": "/docs", "EdgeResponseStatus": 200,
                    "EdgeStartTimestamp": "2026-10-12T08:00:00Z"}),
        "garbage line",
    ]
    assert parse_line(lines[0]) == {"ua": "Mozilla/5.0 (compatible; GPTBot/1.2)", "path": "/pricing?x=1", "status": 200, "day": "2026-10-10",
                                    "referrer": ""}
    res = analyse_logs(lines)
    assert (res["lines"], res["parsed"], res["ai_hits"]) == (6, 5, 4)
    assert res["by_kind"] == {"search": 1, "user": 1, "training": 2}
    assert res["top_pages"][0]["path"] == "/pricing" and res["top_pages"][0]["hits"] == 2
    assert res["errors"] == [{"path": "/old-page", "status": 404, "bot": "PerplexityBot", "hits": 1}]
    assert [d["day"] for d in res["days"]] == ["2026-10-10", "2026-10-11", "2026-10-12"]
    bot = next(b for b in res["bots"] if b["bot"] == "PerplexityBot")
    assert bot["errors"] == 1 and bot["last_day"] == "2026-10-11"


def test_cli_logs_and_gzip(tmp_path, capsys):
    import gzip
    from aivis.cli import main
    f = tmp_path / "access.log.gz"
    with gzip.open(f, "wt") as fh:
        fh.write('1.2.3.4 - - [10/Oct/2026:13:55:36 +0000] "GET /a HTTP/1.1" 500 1 "-" "OAI-SearchBot/1.0"\n')
    main(["logs", str(f)])
    out = capsys.readouterr().out
    assert "OAI-SearchBot" in out and "Errors served to AI bots" in out


def test_mock_analyst_produces_objections_and_facts(cfg, monkeypatch):
    run_tracking(cfg, log=lambda s: None)
    store = Store(cfg.db_path)
    answers = store.answers(store.latest_run_id())
    assert all("objections" in a["analysis"] and "facts" in a["analysis"] for a in answers if a["analysis"])
