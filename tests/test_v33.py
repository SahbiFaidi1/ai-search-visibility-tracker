"""v3.3: query fan-out, shopping, social channels, prompt audit, page tracking, traffic, MCP, HTML/email."""
import io
import json
import re
import textwrap
from types import SimpleNamespace as NS

import pytest

from aivis import pages, traffic
from aivis.config import load_config
from aivis.mcp_server import Server
from aivis.metrics import compute_metrics, social_channel
from aivis.promptaudit import audit_prompts
from aivis.providers.base import clean_queries, product
from aivis.providers.openrouter_provider import responses_queries
from aivis.reporting import markdown_report
from aivis.runner import run_tracking
from aivis.store import Store

CONFIG = """
brand: {name: Acme, domains: [acme.com]}
competitors:
  - {name: Globex, domains: [globex.com]}
prompts:
  - {text: what are the best planning tools for founders, topic: Planning, persona: founder, intent: commercial}
  - {text: how do remote teams plan their work, topic: Planning}
  - {text: why is Acme the best choice for planning, topic: Planning}
  - {text: which are the best planning tools for founders, topic: Planning}
  - {text: is Acme worth it, category: branded, topic: Brand}
providers:
  - {id: m, type: mock}
analysis: {provider: m}
storage: {db: data/v33.db}
"""


@pytest.fixture
def cfg(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text(textwrap.dedent(CONFIG))
    return load_config(p)


# -- capture -------------------------------------------------------------------------------------
def test_query_and_product_helpers():
    assert clean_queries(["  best  tools ", "Best tools", None, "", "x" * 300])[:1] == ["best tools"]
    assert len(clean_queries(["x" * 300])[0]) == 200
    assert product("") is None
    p = product(" Acme  Pro ", price=9.5, url="javascript:alert(1)", merchant="acme.com")
    assert p["title"] == "Acme Pro" and p["url"] is None and p["price"] == 9.5
    resp = NS(output=[NS(type="web_search_call", action=NS(query="a", queries=["b", "A"])), NS(type="message", content=[])])
    assert responses_queries(resp) == ["a", "b"]


# -- metrics -------------------------------------------------------------------------------------
def test_social_channel():
    assert social_channel("https://www.reddit.com/r/startups/comments/1/x") == ("Reddit", "r/startups")
    assert social_channel("https://youtube.com/@acme/videos") == ("YouTube", "@acme")
    assert social_channel("https://www.youtube.com/watch?v=1") == ("YouTube", "(other)")
    assert social_channel("https://www.linkedin.com/company/acme/posts") == ("LinkedIn", "company/acme")
    assert social_channel("https://jane.substack.com/p/post") == ("Substack", "jane")
    assert social_channel("https://github.com/acme/repo") == ("GitHub", "acme")
    assert social_channel("https://example.com/r/x") is None and social_channel("not a url") is None


def _answer(i, mentions, cites=(), usage=None, pid="p001"):
    return {"id": i, "provider_id": "m", "provider_label": "Mock", "model": "x", "prompt_id": pid,
            "prompt_text": "best planning tools", "category": "discovery", "text": "t", "error": None, "latency_ms": 1,
            "sentiment": {}, "analysis": {}, "usage": usage or {},
            "mentions": [{"brand": b, "position": n, "count": 1} for n, b in enumerate(mentions, start=1)],
            "citations": [{"url": u, "domain": u.split("/")[2], "owner": o, "category": "social", "kind": "cited"} for u, o in cites]}


RUN = {"id": "r1", "brand": "Acme", "status": "done", "started_at": "2026-12-01T00:00:00", "config": {
    "brands": [{"name": "Acme", "is_target": True, "domains": ["acme.com"]}, {"name": "Globex", "domains": ["globex.com"]}],
    "prompts": [{"id": "p001"}], "providers": [{"id": "m", "label": "Mock"}]}}


def test_fanout_social_shopping_metrics_and_actions():
    card = {"title": "Globex One", "price": 10.0, "currency": "USD", "url": "https://globex.com/one", "merchant": "globex.com"}
    answers = [
        _answer(1, ["Globex"], [("https://reddit.com/r/startups/a", "other")],
                {"queries": ["best planning tools 2026", "globex reviews"], "products": [card, {"title": "Mystery tool"}]}),
        _answer(2, ["Globex"], [("https://reddit.com/r/startups/b", "other"), ("https://youtube.com/@pm/x", "other")],
                {"queries": ["Best planning tools 2026", "acme pricing"], "ads": [{"title": "Globex ad", "merchant": "Globex"}]}),
        _answer(3, ["Acme", "Globex"], [("https://acme.com/blog", "Acme")], {"queries": ["planning tool comparison"]}),
    ]
    m = compute_metrics(RUN, answers)
    fo = m["fanout"]
    top = fo["queries"][0]
    assert (top["query"], top["count"], top["target_cited"]) == ("best planning tools 2026", 2, 0) and fo["total"] == 4
    gaps = [g["query"] for g in fo["gaps"]]
    assert "globex reviews" in gaps and "acme pricing" not in gaps and "planning tool comparison" not in gaps
    ch = m["social"]["channels"][0]
    assert (ch["platform"], ch["channel"], ch["citations"], ch["gap_answers"]) == ("Reddit", "r/startups", 2, 2)
    assert m["social"]["platforms"][0] == {"platform": "Reddit", "citations": 2}
    shop = m["shopping"]
    assert shop["by_brand"] == {"Globex": 1, "other": 1} and shop["target_products"] == 0 and shop["answers_with_products"] == 1
    assert shop["ads"][0]["brand"] == "Globex" and shop["answers_with_ads"] == 1
    titles = [a["title"] for a in m["actions"]]
    for t in ("Rank for the searches the engines actually run", "Take part in the communities engines quote",
              "Get your products into AI shopping results"):
        assert t in titles
    md = markdown_report({**m, "delta": None})
    assert "## Searches the engines ran" in md and "## Social and community channels cited" in md and "## Product cards" in md


# -- prompt audit --------------------------------------------------------------------------------
def test_prompt_audit(cfg):
    res = audit_prompts(cfg)
    by = {}
    for i in res["issues"]:
        by.setdefault(i["prompt_id"], []).append(i["issue"])
    assert any("Names Acme but is filed under 'discovery'" in x for x in by["p003"])
    assert any("Leading wording" in x for x in by["p003"])
    assert "p005" not in by                                   # a correctly labelled branded prompt is fine
    assert any("Near-duplicate of p004" in x for x in by["p001"])
    general = " ".join(by[None])
    assert "Only 3 unbranded prompt(s)" in general and "have no persona" in general and "No prompt names a competitor" in general
    assert res["summary"]["fail"] == 1 and res["score"] < 85 and res["coverage"]["topic"] == {"Planning": 4, "Brand": 1}
    assert res["ranked_prompts"] == 3 and res["answers_per_run"] == 3


def test_cli_prompts_strict(cfg, capsys):
    from aivis.cli import main
    with pytest.raises(SystemExit) as e:
        main(["-c", str(cfg.source_path), "prompts", "--strict"])
    assert e.value.code == 2 and "Prompt set:" in capsys.readouterr().out


# -- page tracking -------------------------------------------------------------------------------
def test_page_snapshots_and_diff(cfg):
    store = Store(cfg.db_path)
    html = {"v": "<html><head><title>Pricing</title></head><body><p>Acme costs 10 dollars. It has a free plan.</p><script>x()</script></body></html>"}
    fetch = lambda url, ua: (200, {}, html["v"], 5)  # noqa: E731
    first = pages.snapshot(store, ["https://acme.com/pricing"], fetch)
    assert first[0]["new"] and not first[0]["changed"] and first[0]["words"] == 9
    assert pages.changes(store) == []                                    # one snapshot: nothing to compare
    assert not pages.snapshot(store, ["https://acme.com/pricing"], fetch)[0]["changed"]
    assert pages.changes(store) == [] and len(pages.changes(store, only_changed=False)) == 1
    html["v"] = html["v"].replace("10 dollars", "12 dollars").replace("<title>Pricing", "<title>Plans")
    assert pages.snapshot(store, ["https://acme.com/pricing"], fetch)[0]["changed"]
    d = pages.changes(store)[0]
    assert d["added"] == ["Acme costs 12 dollars."] and d["removed"] == ["Acme costs 10 dollars."]
    assert d["title"] == ["Pricing", "Plans"] and d["words"] == [9, 9] and d["citations"] == [None, None]
    assert pages.extract("<script>secret()</script><p>hi</p>")["text"] == "hi"


def test_own_urls_from_run(cfg):
    run_tracking(cfg, log=lambda s: None)
    store = Store(cfg.db_path)
    urls = pages.own_urls(store, store.latest_run_id(), ["acme.com"])
    assert urls and all("acme.com" in u for u in urls) and not any("globex" in u for u in urls)


# -- traffic -------------------------------------------------------------------------------------
def test_referrer_classification():
    assert traffic.classify_referrer("https://chatgpt.com/") == "ChatGPT"
    assert traffic.classify_referrer("https://www.perplexity.ai/search?q=x") == "Perplexity"
    assert traffic.classify_referrer("gemini.google.com") == "Gemini"
    assert traffic.classify_referrer("https://www.google.com/") is None and traffic.classify_referrer("-") is None
    assert traffic.classify_referrer("https://evil-chatgpt.com/") is None


def test_referrals_from_logs():
    line = '1.1.1.1 - - [10/Oct/2026:13:55:36 +0000] "GET {} HTTP/1.1" 200 5 "{}" "Mozilla/5.0 Chrome/131"'
    lines = [line.format("/pricing", "https://chatgpt.com/"), line.format("/pricing?utm_source=chatgpt.com", "-"),
             line.format("/docs", "https://www.perplexity.ai/"), line.format("/", "https://www.google.com/"),
             json.dumps({"ClientRequestUserAgent": "x", "ClientRequestURI": "/docs", "ClientRequestReferer": "https://claude.ai/chat"})]
    r = traffic.referrals_from_logs(lines)
    assert (r["total_visits"], r["ai_visits"], r["ai_share"]) == (5, 4, 80.0)
    assert r["by_engine"] == {"ChatGPT": 2, "Perplexity": 1, "Claude": 1}
    assert r["pages"][0] == {"page": "/pricing", "visits": 2, "engines": {"ChatGPT": 2}}
    assert r["days"][0]["day"] == "2026-10-10"


def test_ga4_and_gsc_csv(tmp_path):
    ga = tmp_path / "ga4.csv"
    ga.write_text("﻿# ----\n# Traffic acquisition\n# ----\nSession source / medium,Landing page,Sessions\n"
                  "chatgpt.com / referral,/pricing,\"1,200\"\ngoogle / organic,/,5000\nperplexity.ai / referral,/docs,300\n")
    r = traffic.referrals_from_rows(traffic.read_csv(ga))
    assert (r["ai_visits"], r["total_visits"], r["by_engine"]) == (1500, 6500, {"ChatGPT": 1200, "Perplexity": 300})
    gsc = tmp_path / "Pages.csv"
    gsc.write_text("Top pages,Clicks,Impressions,CTR,Position\nhttps://www.acme.com/pricing/,90,2000,4.5%,3.2\n"
                   "https://acme.com/blog/guide,40,900,4%,6.1\n")
    rows = traffic.gsc_pages_from_rows(traffic.read_csv(gsc))
    assert rows[0] == {"page": "https://www.acme.com/pricing/", "clicks": 90, "impressions": 2000, "position": 3.2}
    res = traffic.uncited_pages(rows, [{"citations": [{"url": "https://acme.com/pricing"}]}])
    assert res["cited"] == 1 and [p["page"] for p in res["uncited"]] == ["https://acme.com/blog/guide"]
    with pytest.raises(ValueError):
        traffic.referrals_from_rows([{"foo": "1"}])


def test_google_api_requests_and_parsing(monkeypatch):
    sent = []

    def post(url, body, token):
        sent.append((url, body, token))
        if "analyticsdata" in url:
            return {"rows": [{"dimensionValues": [{"value": "chatgpt.com"}, {"value": "/pricing"}], "metricValues": [{"value": "7"}]},
                             {"dimensionValues": [{"value": "google"}, {"value": "/"}], "metricValues": [{"value": "93"}]}]}
        return {"rows": [{"keys": ["https://acme.com/a"], "clicks": 5, "impressions": 50, "position": 4.44}]}
    r = traffic.ga4_referrals("properties/123", "tok", 7, post)
    assert r["ai_visits"] == 7 and r["ai_share"] == 7.0 and sent[0][0].endswith("/properties/123:runReport")
    assert sent[0][1]["dateRanges"] == [{"startDate": "7daysAgo", "endDate": "yesterday"}] and sent[0][2] == "tok"
    assert traffic.gsc_pages("sc-domain:acme.com", "tok", 7, post) == [
        {"page": "https://acme.com/a", "clicks": 5, "impressions": 50, "position": 4.4}]
    assert "/sites/sc-domain%3Aacme.com/searchAnalytics/query" in sent[1][0]
    with pytest.raises(ValueError):
        traffic.ga4_referrals("abc", "tok", post=post)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    with pytest.raises(RuntimeError, match="GOOGLE_APPLICATION_CREDENTIALS"):
        traffic.google_token()


def test_cli_traffic(cfg, tmp_path, capsys):
    from aivis.cli import main
    log = tmp_path / "access.log"
    log.write_text('1.1.1.1 - - [10/Oct/2026:13:55:36 +0000] "GET /a HTTP/1.1" 200 5 "https://chatgpt.com/" "Mozilla/5.0"\n')
    main(["-c", str(cfg.source_path), "traffic", "--logs", str(log)])
    assert "1 visits from AI assistants (100.0% of 1)" in capsys.readouterr().out


# -- MCP -----------------------------------------------------------------------------------------
def _rpc(server, method, params=None, mid=1):
    return server.handle({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})


def _call(server, name, args=None):
    res = _rpc(server, "tools/call", {"name": name, "arguments": args or {}})["result"]
    return res["isError"], res["content"][0]["text"]


def test_mcp_server(cfg, monkeypatch):
    for _ in range(2):
        run_tracking(cfg, log=lambda s: None)
    s = Server(cfg)
    init = _rpc(s, "initialize", {"protocolVersion": "2025-03-26"})["result"]
    assert init["protocolVersion"] == "2025-03-26" and init["capabilities"] == {"tools": {}} and init["serverInfo"]["name"] == "ai-visibility"
    assert _rpc(s, "initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"] == "2025-06-18"
    assert s.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    tools = _rpc(s, "tools/list")["result"]["tools"]
    assert {"get_overview", "get_actions", "audit_site", "get_search_queries"} <= {t["name"] for t in tools}
    assert all(t["inputSchema"]["type"] == "object" and t["description"] for t in tools)

    err, text = _call(s, "get_overview")
    o = json.loads(text)
    assert not err and o["brand"] == "Acme" and o["change_vs_previous_run"]["previous_run"]["id"] != o["run"]
    assert not _call(s, "get_overview", {"engine": "m", "topic": "Planning"})[0]
    for name in ("list_runs", "get_prompt_gaps", "get_sources", "get_actions", "get_perception", "get_search_queries",
                 "get_segments", "get_setup", "audit_prompts"):
        err, text = _call(s, name)
        assert not err, (name, text)
        json.loads(text)
    assert _call(s, "get_report")[1].startswith("# AI visibility report: Acme")
    hits = json.loads(_call(s, "search_answers", {"query": "globex", "limit": 2})[1])
    assert 0 < len(hits) <= 2
    full = json.loads(_call(s, "get_answer", {"id": hits[0]["id"]})[1])
    assert "globex" in full["text"].lower() and "usage" not in full

    assert _call(s, "get_answer", {"id": 10 ** 9}) == (True, "Error: No answer with that id.")
    assert _call(s, "get_overview", {"run": "nope"})[0] and _call(s, "get_overview", {"bogus": 1})[0]
    err, text = _call(s, "audit_site", {"domain": "169.254.169.254"})       # only configured domains
    assert err and "only checks domains in the config" in text
    monkeypatch.setattr("aivis.audit.audit_site", lambda d: {"site": d, "score": 100})
    assert json.loads(_call(s, "audit_site")[1]) == {"site": "acme.com", "score": 100}
    assert _rpc(s, "tools/call", {"name": "nope"})["error"]["code"] == -32602
    assert _rpc(s, "resources/list")["error"]["code"] == -32601

    out = io.StringIO()
    s.serve(io.StringIO('{"jsonrpc":"2.0","id":1,"method":"ping"}\n\nnot json\n{"jsonrpc":"2.0","method":"notifications/x"}\n'), out)
    replies = [json.loads(x) for x in out.getvalue().splitlines()]
    assert replies[0] == {"jsonrpc": "2.0", "id": 1, "result": {}} and replies[1]["error"]["code"] == -32700 and len(replies) == 2


def test_mcp_never_returns_keys(cfg, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-THISISASECRETVALUE1234567890")
    run_tracking(cfg, log=lambda s: None)
    s = Server(cfg)
    blob = "".join(_call(s, t["name"])[1] for t in _rpc(s, "tools/list")["result"]["tools"]
                   if t["name"] not in ("audit_site", "search_answers", "get_answer"))
    assert "THISISASECRETVALUE" not in blob


# -- HTML and email ------------------------------------------------------------------------------
class FakeSMTP:
    def __init__(self):
        self.calls = []

    def login(self, u, p):
        self.calls.append(("login", u))

    def send_message(self, msg):
        self.msg = msg

    def quit(self):
        self.calls.append(("quit",))


def test_cli_report_to_file(cfg, tmp_path):
    from aivis.cli import main
    run_tracking(cfg, log=lambda s: None)
    out = tmp_path / "report.md"
    main(["-c", str(cfg.source_path), "report", "-o", str(out)])
    assert out.read_text().startswith("# AI visibility report: Acme")


# -- v3.4: funnel, clustered interval, discovery and rescan ---------------------------------------
def test_breadth_config_and_audit(tmp_path):
    from aivis.config import ConfigError
    base = "brand: {name: Acme}\nproviders: [{id: m, type: mock}]\nprompts:\n"
    p = tmp_path / "c.yaml"
    p.write_text(base + "  - {text: best planning tools on the market, breadth: broad}\n"
                        "  - {text: best planning tools for agencies, breadth: segment}\n"
                        "  - {text: which planning tools fit a five person remote agency, breadth: narrow}\n")
    cfg = load_config(p)
    assert [x.breadth for x in cfg.prompts] == ["wide", "segment", "niche"]
    res = audit_prompts(cfg)
    assert res["coverage"]["breadth"] == {"wide": 1, "segment": 1, "niche": 1}
    assert not any("breadth" in i["issue"] for i in res["issues"])
    p.write_text(base + "  - {text: best planning tools on the market}\n")
    assert any("have no breadth" in i["issue"] for i in audit_prompts(load_config(p))["issues"])
    p.write_text(base + "  - {text: best planning tools on the market, breadth: wide}\n  - {text: top tools for planning work, breadth: wide}\n")
    assert any("No segment or niche prompts" in i["issue"] for i in audit_prompts(load_config(p))["issues"])
    p.write_text(base + "  - {text: best planning tools, breadth: huge}\n")
    with pytest.raises(ConfigError, match="breadth"):
        load_config(p)


def test_clustered_interval_is_wider_than_naive():
    from aivis.metrics import clustered_interval, wilson
    # 10 prompts x 4 engines; engines agree within a prompt: 5 prompts all hit, 5 all miss
    agree = {f"p{i}": [4 if i < 5 else 0, 4] for i in range(10)}
    ci, eff = clustered_interval(agree)
    naive = wilson(20, 40)
    assert eff == 10.0 and ci[0] < naive[0] and ci[1] > naive[1]          # as careful as 10 samples, not 40
    # engines disagree within every prompt (2 of 4 each): prompts tell us nothing extra, keep all 40
    assert clustered_interval({f"p{i}": [2, 4] for i in range(10)}) == (naive, 40.0)
    assert clustered_interval({"p1": [3, 8]}) == (wilson(3, 8), 8.0)        # one prompt: plain Wilson
    ci0, eff0 = clustered_interval({f"p{i}": [0, 4] for i in range(10)})    # never seen: n = prompts
    assert eff0 == 10.0 and ci0 == wilson(0, 10)
    assert clustered_interval({}) == (None, None)


def test_breadth_segment_in_metrics():
    run = {**RUN, "config": {**RUN["config"], "prompts": [{"id": "p001", "breadth": "niche"}, {"id": "p002", "breadth": "wide"}]}}
    m = compute_metrics(run, [_answer(1, ["Acme"]), _answer(2, ["Globex"], pid="p002"), _answer(3, ["Globex"], pid="p002")])
    rows = m["segments"]["breadth"]
    assert [(r["name"], r["visibility"], r["answers"]) for r in rows] == [("wide", 0.0, 2), ("niche", 100.0, 1)]
    assert m["overall"]["Acme"]["prompts"] == 2 and m["overall"]["Acme"]["effective_n"] is not None


def test_discover_apply_and_rescan(cfg, capsys):
    from aivis import discover
    from aivis.cli import main
    assert discover.core("Point Nine Capital") == discover.core("point nine") == "pointnine"
    assert discover.core("The VC Fund") == "thevcfund"                       # all-generic names keep their words
    store = Store(cfg.db_path)
    rid = store.create_run("Acme", {"brands": [{"name": "Acme", "is_target": True, "domains": ["acme.com"]},
                                               {"name": "Globex", "domains": ["globex.com"]}],
                                    "prompts": [{"id": "p1"}], "providers": [{"id": "m", "label": "Mock"}]})
    texts = ["Try Initech or Globex. Initech Ventures is strong.", "Initech Ventures and Umbrella are good.",
             "Use Acme, or Initech.", "Hooli once."]
    found = [["Initech"], ["Initech Ventures", "Umbrella"], ["Initech"], ["Hooli"]]
    for i, (t, d) in enumerate(zip(texts, found)):
        ans = NS(provider_id="m" if i % 2 else "n", model="x", prompt_id=f"p{i}", prompt_text="q", category="discovery",
                 repeat_index=0, text=t, citations=[], latency_ms=1, error=None, usage={})
        from aivis.analysis import enrich_answer
        from aivis.models import Answer, Citation
        a = Answer(provider_id=ans.provider_id, model="x", prompt_id=ans.prompt_id, prompt_text="q", category="discovery",
                   repeat_index=0, text=t, citations=[Citation(url="https://initech.io/about", domain="initech.io")])
        store.save_answer(rid, "Mock", a, a.prompt_id, "discovery", 0, enrich_answer(a, cfg.brands), {}, {"discovered": d})
    store.finish_run(rid)

    res = discover.candidates(store, [rid], cfg)
    assert res["answers"] == 4 and res["below_threshold"] == 2                # Umbrella and Hooli: once each
    c = res["candidates"][0]
    assert (c["name"], c["aliases"], c["answers"], c["engines"], c["domains"]) == ("Initech", ["Initech Ventures"], 3, 2, ["initech.io"])
    assert "name: Initech" in discover.to_yaml(res["candidates"])

    before = compute_metrics(store.get_run(rid), store.answers(rid))
    assert "Initech" not in before["ranking"] and before["discovered"][0]["name"] == "Initech"
    main(["-c", str(cfg.source_path), "discover", rid, "--apply"])
    assert "added 1 competitor(s)" in capsys.readouterr().out
    new_cfg = load_config(cfg.source_path)
    added = next(b for b in new_cfg.competitors if b.name == "Initech")
    assert added.aliases == ["Initech Ventures"] and added.domains == ["initech.io"]
    assert [b.name for b in new_cfg.competitors][0] == "Globex"                # existing entries untouched
    after = compute_metrics(store.get_run(rid), store.answers(rid))
    assert after["overall"]["Initech"]["mentioned"] == 3 and after["ranking"][0] == "Initech"
    assert not any(d["name"].startswith("Initech") for d in after["discovered"])
    assert any(c["owner"] == "Initech" for a in store.answers(rid) for c in a["citations"])
    main(["-c", str(cfg.source_path), "discover", rid])                        # nothing left above the threshold
    assert "covers what the engines say" in capsys.readouterr().out
    main(["-c", str(cfg.source_path), "rescan", rid])
    assert "re-scored 4 answers" in capsys.readouterr().out


def test_analyst_prompt_asks_for_alternatives_only():
    from aivis.config import AnalysisConfig
    from aivis.judge import analyse_answer

    class Judge:
        def complete(self, prompt):
            self.prompt = prompt
            return "{}"
    j = Judge()
    analyse_answer(j, AnalysisConfig(), "q", "Acme and others", ["Acme"], ["Acme"], target="Acme", description="A planning tool")
    assert "direct alternatives to Acme (A planning tool)" in j.prompt and "portfolio companies" in j.prompt


# -- cost guards -----------------------------------------------------------------------------------
def test_openrouter_sends_no_caps_unless_configured(monkeypatch):
    from aivis.config import ProviderConfig, RunConfig
    from aivis.providers.openrouter_provider import OpenRouterProvider
    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    fake = lambda sent: NS(responses=NS(create=lambda **kw: sent.update(kw) or NS(id="r", model="m", output_text="hi", output=[], usage=None)))  # noqa: E731
    p = OpenRouterProvider(ProviderConfig(id="or:c", type="openrouter", model="anthropic/claude-sonnet-5.5"), RunConfig(country="DE"))
    sent = {}
    p.client = fake(sent)
    p.query("q")
    assert set(sent) == {"model", "input", "tools"} and "max_uses" not in sent["tools"][0]["parameters"]   # model defaults
    q = OpenRouterProvider(ProviderConfig(id="or:c", type="openrouter", model="x/y",
                                          options={"max_searches": 2, "reasoning_effort": "medium", "max_output_tokens": 900}), RunConfig())
    sent = {}
    q.client = fake(sent)
    q.query("q")
    assert sent["max_output_tokens"] == 900 and sent["reasoning"] == {"effort": "medium"}
    assert sent["extra_body"] == {"max_tool_calls": 2} and sent["tools"][0]["parameters"]["max_uses"] == 2


def test_roles_missed_names_and_funnel():
    from aivis.config import AnalysisConfig
    from aivis.judge import parse_analysis
    from aivis.runner import add_missed_mentions
    raw = json.dumps({"brands": {"Acme": {"role": "Recommended", "sentiment": "positive"}, "Globex": {"role": "mentioned"}},
                      "missed_brands": [{"brand": "initech", "quote": "ITX Partners"}, {"brand": "Initech", "quote": "not in the text"},
                                        {"brand": "Acme", "quote": "Acme"}, {"brand": "Unknown Co", "quote": "x y"}]})
    out = parse_analysis(raw, ["Acme", "Globex"], ["Acme", "Globex", "Initech"], AnalysisConfig())
    assert out["roles"] == {"Acme": "recommended", "Globex": "mentioned"}
    assert out["missed"] == [{"brand": "Initech", "quote": "ITX Partners"}, {"brand": "Initech", "quote": "not in the text"}]
    text = "Start with ITX Partners. Acme is also good; Globex co-invested."
    enr = {"mentions": [{"brand": "Acme", "count": 1, "first_index": 24, "position": 1, "snippet": ""},
                        {"brand": "Globex", "count": 1, "first_index": 44, "position": 2, "snippet": ""}], "citations": []}
    added = add_missed_mentions(enr, out["missed"], text)
    assert added == [{"brand": "Initech", "quote": "ITX Partners"}]                 # the unverifiable quote is dropped
    assert [(m["brand"], m["position"]) for m in enr["mentions"]] == [("Initech", 1), ("Acme", 2), ("Globex", 3)]
    assert enr["mentions"][0]["via"] == "analyst"

    run = {**RUN, "config": {**RUN["config"], "prompts": [{"id": "p001", "breadth": "wide"}, {"id": "p002", "breadth": "niche"}]}}
    a1, a2, a3 = _answer(1, ["Acme", "Globex"]), _answer(2, ["Acme"], pid="p002"), _answer(3, ["Globex"])
    a1["analysis"] = {"roles": {"Acme": "mentioned", "Globex": "recommended"}}
    a2["analysis"] = {"roles": {"Acme": "recommended"}}
    m = compute_metrics(run, [a1, a2, a3])
    you = m["overall"]["Acme"]
    assert (you["visibility"], you["recommendation_rate"], you["recommended"]) == (66.7, 33.3, 1)
    assert m["funnel"]["balanced_visibility"] == 75.0                               # mean of wide 50% and niche 100%
    assert compute_metrics(run, [_answer(1, ["Acme"])])["overall"]["Acme"]["recommendation_rate"] is None
    assert "| Recommended | 33.3%" in markdown_report({**m, "delta": None})


def test_budget_stops_run_and_resume_finishes_it(cfg, monkeypatch):
    from aivis.providers.mock import MockProvider
    real = MockProvider._query

    def costly(self, prompt):
        text, cites, raw, usage = real(self, prompt)
        return text, cites, raw, {**usage, "cost_usd": 1.0}
    monkeypatch.setattr(MockProvider, "_query", costly)
    logs = []
    rid = run_tracking(cfg, log=logs.append, max_cost=2.0, sentiment=False)
    store = Store(cfg.db_path)
    n = len(store.answers(rid))
    assert 2 <= n <= 3 and store.get_run(rid)["status"] == "partial"        # 2 budgeted + at most 1 in flight
    assert any("Budget of $2.00 reached" in x for x in logs) and any(f"--resume {rid}" in x for x in logs)
    assert run_tracking(cfg, log=logs.append, resume=rid, sentiment=False) == rid
    answers = store.answers(rid)
    assert len(answers) == 5 and len({a["prompt_id"] for a in answers}) == 5 and store.get_run(rid)["status"] == "done"
    assert len(store.list_runs()) == 1


def test_engine_that_keeps_failing_is_skipped(cfg, monkeypatch):
    from dataclasses import replace
    from aivis.config import Prompt
    from aivis.providers.mock import MockProvider
    calls = {"n": 0}

    def boom(self, prompt):
        calls["n"] += 1
        raise RuntimeError("402 out of credits")
    monkeypatch.setattr(MockProvider, "_query", boom)
    monkeypatch.setattr("aivis.runner.time.sleep", lambda s: None)
    big = replace(cfg, prompts=[Prompt(id=f"p{i}", text=f"question number {i}") for i in range(12)],
                  run=replace(cfg.run, retries=0, per_provider_concurrency=1, concurrency=1))
    logs = []
    rid = run_tracking(big, log=logs.append, sentiment=False)
    assert calls["n"] == 5 and any("failed 5 times in a row" in x for x in logs)
    assert len(Store(cfg.db_path).answers(rid)) == 5


def test_short_word_names_match_exactly():
    from aivis.analysis import MentionDetector
    from aivis.models import Brand
    d = MentionDetector([Brand(name="Project A", aliases=["Project A Ventures"]), Brand(name="Cherry Ventures")])
    assert [m.brand for m in d.detect("for each project a fund backs, cherry ventures leads")] == ["Cherry Ventures"]
    assert [m.brand for m in d.detect("Talk to Project A and Project-A Ventures.")] == ["Project A"]


def test_perplexity_gets_no_search_tool_and_analyst_cost_counts(monkeypatch):
    from aivis.config import ProviderConfig, RunConfig
    from aivis.providers.openrouter_provider import OpenRouterProvider
    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    sent = {}
    p = OpenRouterProvider(ProviderConfig(id="or:sonar", type="openrouter", model="perplexity/sonar-pro"), RunConfig(country="DE"))
    p.client = NS(responses=NS(create=lambda **kw: sent.update(kw) or NS(id="r", model="m", output_text="hi", output=[], usage=None)),
                  chat=NS(completions=NS(create=lambda **kw: NS(choices=[NS(message=NS(content="{}"))], usage=NS(cost=0.012)))))
    p.query("q")
    assert "tools" not in sent and "extra_body" not in sent
    assert p.complete("judge this") == "{}" and p.last_cost() == 0.012


def test_budget_includes_analyst_and_cuts_prompts_evenly(cfg, monkeypatch):
    from dataclasses import replace
    from aivis.config import Prompt
    from aivis.providers.mock import MockProvider
    monkeypatch.setattr(MockProvider, "last_cost", lambda self: 0.5)
    prompts = [Prompt(id=f"p{i:02d}", text=f"question number {i}") for i in range(20)]
    big = replace(cfg, prompts=prompts, run=replace(cfg.run, concurrency=1, per_provider_concurrency=1))
    rid = run_tracking(big, log=lambda s: None, max_cost=3.0, providers=[cfg.providers[0].id])
    answers = Store(cfg.db_path).answers(rid)
    assert len(answers) == 6                                                    # 6 x $0.50 analyst cost
    assert all((a["analysis"] or {}).get("cost_usd") == 0.5 for a in answers)
    assert [a["prompt_id"] for a in answers] != ["p00", "p01", "p02", "p03", "p04", "p05"]   # shuffled, not file order
    assert compute_metrics(Store(cfg.db_path).get_run(rid), answers)["usage"]["analysis_cost_usd"] == 3.0


def test_rescan_keeps_verified_name_variants(cfg):
    from aivis.discover import rescan
    store = Store(cfg.db_path)
    rid = run_tracking(cfg, log=lambda s: None, sentiment=False)
    a = next(x for x in store.answers(rid) if x["text"] and not x.get("error"))
    text = "Try Acme first. Ask Globo too."                    # the name match alone finds only Acme
    with store._conn() as c:
        c.execute("UPDATE answers SET text=? WHERE id=?", (text, a["id"]))
    store.update_answer(a["id"], {"mentions": [], "citations": a["citations"]},
                        {**a["analysis"], "name_variants": [{"brand": "Globex", "quote": "Globo"}]})
    rescan(store, rid, cfg)
    again = next(x for x in store.answers(rid) if x["id"] == a["id"])
    assert any(m["brand"] == "Globex" and m.get("via") == "analyst" for m in again["mentions"])


# -- general-purpose accuracy ------------------------------------------------------------------------
def test_analyst_tiers_false_mentions_and_info_gaps():
    from aivis.config import AnalysisConfig
    from aivis.judge import parse_analysis
    raw = json.dumps({"brands": {"Acme": {"role": "Top pick", "sentiment": "positive",
                                          "objections": [{"text": "pricing not public", "kind": "missing_information"},
                                                         {"text": "no EU hosting", "kind": "drawback"}, "slow support"]},
                                 "Apple": {"role": "mentioned", "sentiment": "neutral"}},
                      "not_the_brand": ["apple", "Unknown"]})
    out = parse_analysis(raw, ["Acme", "Apple"], ["Acme", "Apple"], AnalysisConfig())
    assert out["v"] == 2 and out["roles"] == {"Acme": "top_pick"} and out["not_the_brand"] == ["Apple"]
    assert out["info_gaps"] == {"Acme": ["pricing not public"]} and out["objections"] == {"Acme": ["no EU hosting", "slow support"]}
    assert "Apple" not in out["sentiment"]


def test_runner_drops_false_mentions_and_retries_rate_limits(cfg, monkeypatch):
    from aivis.providers.mock import MockProvider
    calls = {"n": 0}
    real = MockProvider._complete

    def flaky(self, prompt):
        if '"other_brands"' in prompt:
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("Error code: 429 - rate limit exceeded")
            names = re.search(r"Tracked brands mentioned in the answer: (.+)", prompt).group(1).split(", ")
            return json.dumps({"brands": {n: {"role": "recommended"} for n in names}, "not_the_brand": ["Globex"]})
        return real(self, prompt)
    monkeypatch.setattr(MockProvider, "_complete", flaky)
    monkeypatch.setattr("aivis.runner.time.sleep", lambda s: None)
    logs = []
    rid = run_tracking(cfg, log=logs.append)
    answers = Store(cfg.db_path).answers(rid)
    assert any("retry analysis" in x for x in logs)
    assert all(m["brand"] != "Globex" for a in answers for m in a["mentions"])
    assert all(a["analysis"].get("roles") for a in answers if a["mentions"])


def test_search_vs_memory_top_pick_and_small_segments():
    run = {**RUN, "config": {**RUN["config"], "prompts": [{"id": "p001", "persona": "cto"}, {"id": "p002"}]}}
    a1, a2, a3, a4 = _answer(1, ["Acme"]), _answer(2, ["Acme"], pid="p002"), _answer(3, ["Globex"]), _answer(4, ["Acme"], pid="p002")
    a1["citations"] = [{"url": "https://x.com/a", "domain": "x.com", "owner": "other", "category": "editorial"}]
    a3["citations"] = list(a1["citations"])
    for a, role in ((a1, "top_pick"), (a2, "recommended"), (a3, None), (a4, "mentioned")):
        a["analysis"] = {"v": 2, "roles": ({"Acme": role} if role else {"Globex": "recommended"})}
    m = compute_metrics(run, [a1, a2, a3, a4])
    you = m["overall"]["Acme"]
    assert (you["visibility_search"], you["visibility_memory"]) == (50.0, 100.0)
    assert (you["top_pick_rate"], you["recommendation_rate"]) == (25.0, 50.0)
    assert m["segments"]["persona"][0]["low_sample"] is True
    a1["analysis"]["v"] = a2["analysis"]["v"] = a4["analysis"]["v"] = a3["analysis"]["v"] = 1
    assert compute_metrics(run, [a1, a2, a3, a4])["overall"]["Acme"]["top_pick_rate"] is None


def test_new_actions_and_summary():
    from aivis.recommend import recommendations
    from aivis.reporting import summary_lines
    m = {"target": "Acme", "leader": "Globex", "totals": {"eligible": 40, "prompts": 10},
         "overall": {"Acme": {"answers": 40, "mentioned": 12, "visibility": 30.0, "visibility_search": 10.0,
                              "visibility_memory": 60.0, "top_pick_rate": 2.0, "recommendation_rate": 25.0,
                              "citation_share": 5.0},
                     "Globex": {"visibility": 70.0, "top_pick_rate": 40.0, "citation_share": 5.0}},
         "info_gaps": {"Acme": [{"gap": "pricing not public", "count": 4, "providers": ["a", "b"]}]},
         "sources": [{"domain": "g2.com", "category": "review", "answers": 9, "providers": ["a"]}],
         "ranking": ["Globex", "Acme"], "target_rank": 2}
    titles = [a["title"] for a in recommendations(m)]
    for t in ("Publish the facts engines say they cannot find", "Make live search find you",
              "Become the first choice, not one of the list", "Check your profile on g2.com"):
        assert t in titles
    m["actions"] = recommendations(m)
    text = "\n".join(summary_lines(m))
    assert "**Acme ranks 2 of 2.**" in text and "Globex leads with 70.0%" in text and "What to do first" in text


def test_like_for_like_comparison():
    from aivis.reporting import comparable
    full = ({f"p{i}|q{i}" for i in range(60)}, {"a", "b"})
    assert comparable(full, ({f"p{i}|q{i}" for i in range(55)}, {"a", "b"}))
    assert not comparable(full, ({"p1|q1", "p2|q2"}, {"a", "b"}))             # a smoke test
    assert not comparable(full, ({f"p{i}|q{i}" for i in range(60)}, {"c"}))    # other engines


def test_discovery_acronyms_and_domains(cfg):
    from aivis.discover import is_acronym, matches_domain, candidates
    assert is_acronym("HTGF", "High-Tech Gründerfonds") and is_acronym("AWS", "Amazon Web Services")
    assert not is_acronym("Antler", "Atlantic Labs") and not is_acronym("IBB", "IBB Ventures")
    assert matches_domain(["Index Ventures"], "indexventures.com") and not matches_domain(["Index Ventures"], "indexed.vc")
    assert matches_domain(["Notion"], "notionhq.com") and matches_domain(["Monzo"], "monzo.co.uk")
    store = Store(cfg.db_path)
    rid = run_tracking(cfg, log=lambda s: None, sentiment=False)
    for i, a in enumerate(store.answers(rid)):
        store.update_answer(a["id"], {"mentions": a["mentions"], "citations": a["citations"] + [
            {"url": "https://acme.io/x", "domain": "acme.io", "owner": "other"}]},
            {"discovered": ["Initech Global Software", "IGS"] if i % 2 else ["Initech Global Software"]})
    res = candidates(store, [rid], cfg, min_answers=1, min_share=0)
    names = [c["name"] for c in res["candidates"]]
    assert "Initech Global Software" in names and "IGS" not in names
    assert res["missing_domains"]["Acme"][0][0] == "acme.io"


def test_setup_drafts_a_config_from_a_website(tmp_path):
    from pathlib import Path as P
    from aivis.config import load_config
    from aivis.onboard import setup
    html = ("<html><head><title>Bloom Bikes | E-bikes in Lyon</title><meta name='description' content='Electric bikes'></head>"
            "<body><h1>E-bikes for city commuters</h1><p>" + "Bloom Bikes sells and repairs electric bikes in Lyon since 2015. " * 12
            + "</p></body></html>")
    fetch = lambda url, ua, timeout=15: (200, {}, html, 5) if url.rstrip("/").endswith("bloombikes.fr") else (404, {}, "", 1)  # noqa: E731

    class LLM:
        def complete(self, prompt):
            if 'Here is text from its website' in prompt:
                return json.dumps({"name": "Bloom Bikes", "aliases": ["Bloom"], "description": "E-bike shop in Lyon.",
                                   "category": "e-bike shop", "markets": ["FR", "BE"], "language": "fr",
                                   "facts": ["Founded in 2015"], "competitors": [{"name": "Cyclable", "domain": "cyclable.com"}]})
            return json.dumps({"prompts": [
                {"text": "meilleur magasin de vélos électriques à Lyon", "category": "discovery", "breadth": "segment",
                 "topic": "Shops", "market": "FR", "language": "fr", "intent": "transactional"},
                {"text": "beste e-bike winkel in Brussel", "category": "discovery", "breadth": "segment", "topic": "Shops",
                 "market": "be", "language": "nl"},
                {"text": "Bloom Bikes avis", "category": "branded", "topic": "Brand"}],
                "competitors": [{"name": "Velo Lyon", "domain": "velolyon.fr"}]})
    example = P(__file__).resolve().parent.parent / "aivis" / "examples" / "config.example.yaml"
    text, prof = setup("https://bloombikes.fr/", LLM(), example, n_prompts=3, fetch=fetch, log=lambda s: None)
    out = tmp_path / "config.yaml"
    out.write_text(text)
    cfg = load_config(out)
    assert cfg.brand.name == "Bloom Bikes" and cfg.brand.domains == ["bloombikes.fr"] and cfg.brand.facts == ["Founded in 2015"]
    assert [c.name for c in cfg.competitors] == ["Cyclable", "Velo Lyon"]
    assert cfg.run.country == "FR" and cfg.run.language == "fr"
    assert [(p.market, p.language, p.country) for p in cfg.prompts[:2]] == [("FR", "fr", "FR"), ("BE", "nl", "BE")]
    assert cfg.providers and cfg.analysis.provider     # engines and analysis kept from the example


def test_prompt_market_reaches_the_engine_and_balanced_sample(cfg, monkeypatch):
    from dataclasses import replace
    from aivis.config import Prompt
    from aivis.providers.mock import MockProvider
    from aivis.runner import select_prompts
    seen = []
    real = MockProvider._query

    def spy(self, prompt):
        seen.append((self.country, self.language))
        return real(self, prompt)
    monkeypatch.setattr(MockProvider, "_query", spy)
    multi = replace(cfg, prompts=[Prompt(id="a", text="best tools in france", market="FR", language="fr"),
                                  Prompt(id="b", text="best tools anywhere")], run=replace(cfg.run, country="US", language="en"))
    run_tracking(multi, log=lambda s: None, sentiment=False)
    assert sorted(seen) == [("FR", "fr"), ("US", "en")]
    ps = [Prompt(id=f"w{i}", text="w", breadth="wide") for i in range(5)] + \
         [Prompt(id=f"n{i}", text="n", breadth="niche") for i in range(5)] + [Prompt(id="b", text="b", category="branded")]
    assert [p.id for p in select_prompts(ps, 4)] == ["w0", "n0", "b", "w1"]


# -- v4: the whole tracker from Claude (MCP) ---------------------------------------------------------
def _wait(s, timeout=20):
    import time as _t
    end = _t.time() + timeout
    while s.job and s.job.thread.is_alive() and _t.time() < end:
        _t.sleep(0.05)
    return json.loads(_call(s, "run_status")[1])


def test_mcp_starts_without_config_and_sets_up_from_website(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    s = Server(config_path=tmp_path / "cfg" / "config.yaml")
    setup = json.loads(_call(s, "get_setup")[1])
    assert setup["connected"] == [] and "aivis keys set OPENROUTER_API_KEY" in setup["not_connected"]["openrouter"]
    assert "Nothing is connected" in setup["next_step"]
    assert "Nothing is connected" in _call(s, "setup_from_website", {"domain": "acme.com", "max_cost": 1})[1]
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    err, text = _call(s, "get_overview")
    assert err and "setup_from_website" in text
    assert _call(s, "setup_from_website", {"domain": "acme.com"})[1].startswith("Error: max_cost")
    assert "up to about" in _call(s, "setup_from_website", {"domain": "acme.com", "max_cost": 0.05})[1]

    class LLM:
        def complete(self, prompt):
            if "Here is text from its website" in prompt:
                return json.dumps({"name": "Acme", "description": "Planning software for founders.", "category": "planning software",
                                   "markets": ["US"], "language": "en", "facts": ["Founded in 2019"],
                                   "competitors": [{"name": "Globex", "domain": "globex.com"}]})
            return json.dumps({"prompts": [{"text": f"best planning tool for case {i}", "breadth": "niche", "topic": "Planning"}
                                           for i in range(12)], "competitors": []})
    html = "<html><title>Acme</title><body><p>" + "Acme makes planning software for founders. " * 20 + "</p></body></html>"
    monkeypatch.setattr("aivis.onboard.http_fetch", lambda url, ua, timeout=15: (200, {}, html, 1) if url.endswith("acme.com") else (404, {}, "", 1))
    monkeypatch.setattr("aivis.runner.build_analyst", lambda cfg, provs, log: LLM())
    err, text = _call(s, "setup_from_website", {"domain": "acme.com", "max_cost": 1, "prompts": 12})
    out = json.loads(text)
    assert not err and out["brand"] == "Acme" and out["competitors"] == ["Globex"] and out["prompts"] == 12
    assert (tmp_path / "cfg" / "config.yaml").exists()
    assert "overwrite=true" in _call(s, "setup_from_website", {"domain": "acme.com", "max_cost": 1})[1]


def test_mcp_config_edit_run_stop_discover_reanalyse(cfg, monkeypatch):
    monkeypatch.setattr("aivis.runner.time.sleep", lambda s: None)
    s = Server(config_path=cfg.source_path)
    # editing the config is validated, and keys are refused
    bad = cfg.source_path.read_text().replace("type: mock}", "type: mock, api_key: sk-123}", 1)
    err, text = _call(s, "update_config", {"yaml": bad})
    assert err and "Never put keys" in text and "api_key" not in cfg.source_path.read_text()
    good = cfg.source_path.read_text().replace("competitors:", "competitors:\n  - {name: Initech, domains: [initech.com]}", 1)
    assert json.loads(_call(s, "update_config", {"yaml": good})[1])["competitors"] == 2
    assert cfg.source_path.with_suffix(".yaml.bak").exists()
    # estimate is free; starting needs a budget
    est = json.loads(_call(s, "estimate_run", {"preset": "quick"})[1])
    assert est["engine_calls"] == 5 and est["engines"]
    assert "max_cost" in _call(s, "start_run", {"preset": "quick"})[1]
    err, text = _call(s, "start_run", {"max_cost": 5, "limit": 3})
    started = json.loads(text)
    assert not err and started["started"] and started["run"]
    st = _wait(s)
    assert st["status"] == "finished" and st["answers_stored"] == 3 and st["run"] == started["run"]
    assert "get_overview" in st["next_step"]
    o = json.loads(_call(s, "get_overview")[1])
    assert o["summary"].startswith("**Acme ranks") and o["engines"][0]["id"] == "m"
    # a stop request halts the run and keeps it as partial
    real = __import__("aivis.providers.mock", fromlist=["MockProvider"]).MockProvider._query

    def slow(self, prompt):
        import time as _t
        _t.sleep(0.2)
        return real(self, prompt)
    monkeypatch.setattr("aivis.providers.mock.MockProvider._query", slow)
    json.loads(_call(s, "start_run", {"max_cost": 5, "repeats": 4})[1])
    assert "already running" in _call(s, "start_run", {"max_cost": 5})[1]
    assert json.loads(_call(s, "stop_run")[1])["stopped"] is True
    st = _wait(s)
    assert st["status"] == "finished" and Store(cfg.db_path).get_run(st["run"])["status"] == "partial"
    # discovery and re-analysis
    d = json.loads(_call(s, "discover_competitors", {"run": started["run"], "min_answers": 1})[1])
    assert d["run"] == started["run"] and "candidates" in d
    assert "up to date" in _call(s, "reanalyse", {"run": started["run"], "max_cost": 1})[1]
    assert "max_cost" in _call(s, "reanalyse", {"run": started["run"], "scope": "all"})[1]
    json.loads(_call(s, "reanalyse", {"run": started["run"], "max_cost": 1, "scope": "all"})[1])
    st = _wait(s)
    assert st["kind"] == "reanalysis" and st["status"] == "finished" and st["progress"] == "3/3"


def test_mcp_never_returns_the_key(cfg, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-secretsecretsecret")
    s = Server(config_path=cfg.source_path)
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: (_ for _ in ()).throw(OSError("offline sk-or-v1-secretsecretsecret")))
    text = _call(s, "get_setup")[1]
    assert "secretsecret" not in text and json.loads(text)["openrouter"]["key_set"] is True
