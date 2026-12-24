"""v3: many-model config, response parsing, analyst, gaps, actions."""
import sqlite3
import textwrap
from types import SimpleNamespace as NS

import pytest

from aivis.analysis import categorize_domain, clean_url, enrich_answer
from aivis.config import AnalysisConfig, ProviderConfig, RunConfig, load_config
from aivis.judge import parse_analysis
from aivis.metrics import compute_metrics
from aivis.models import Answer, Brand, Citation
from aivis.providers.openrouter_provider import parse_responses_output, responses_usage
from aivis.providers.openrouter_provider import OpenRouterProvider, label_for_model
from aivis.runner import plan, run_tracking
from aivis.store import Store

CONFIG = """
brand:
  name: Acme
  domains: [acme.com]
  description: Pre-seed fund
competitors:
  - name: Globex
    domains: [globex.com]
  - name: Initrode
prompts:
  - text: best pre-seed funds
    topic: Funding
  - text: who invests in AI startups
    topic: AI
  - text: is Acme good
    category: branded
providers:
  - id: m
    type: mock
    models: [mock/alpha, mock/beta]
  - id: or
    type: openrouter
    models: [openai/gpt-6.2-sol, anthropic/claude-sonnet-5.5]
analysis:
  provider: m:alpha
sources:
  categories:
    globex-blog.io: competitor
storage:
  db: data/t.db
"""


@pytest.fixture
def cfg(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text(textwrap.dedent(CONFIG))
    return load_config(p)


def test_models_list_expands_into_engines(cfg):
    ids = [p.id for p in cfg.providers]
    assert ids == ["m:alpha", "m:beta", "or:gpt-6.2-sol", "or:claude-sonnet-5.5"]
    assert cfg.provider("or:claude-sonnet-5.5").model == "anthropic/claude-sonnet-5.5"
    assert cfg.prompts[0].topic == "Funding" and cfg.prompts[2].topic == "General"
    assert cfg.analysis.provider == "m:alpha"
    assert cfg.source_categories == {"globex-blog.io": "competitor"}


def test_dry_run_plan_reports_missing_keys(cfg, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    pl = plan(cfg)
    assert pl["calls"] == 4 * 3
    keys = {e["id"]: e["key_set"] for e in pl["engines"]}
    assert keys["m:alpha"] and not keys["or:gpt-6.2-sol"]
    assert plan(cfg, providers=["or"])["calls"] == 2 * 3


def test_source_categories():
    brands = [Brand("Acme", domains=["acme.com"], is_target=True), Brand("Globex", domains=["globex.com"])]
    assert categorize_domain("blog.acme.com", brands) == "you"
    assert categorize_domain("globex.com", brands) == "competitor"
    assert categorize_domain("old.reddit.com", brands) == "ugc"
    assert categorize_domain("en.wikipedia.org", brands) == "reference"
    assert categorize_domain("youtube.com", brands) == "video"
    assert categorize_domain("g2.com", brands) == "review"
    assert categorize_domain("techcrunch.com", brands) == "news"
    assert categorize_domain("mit.edu", brands) == "institutional"
    assert categorize_domain("someblog.net", brands) == "editorial"
    assert categorize_domain("someblog.net", brands, {"someblog.net": "ugc"}) == "ugc"
    assert clean_url("https://x.com/a?utm_source=chatgpt.com&id=3#top") == "https://x.com/a?id=3"
    ans = Answer("p", "m", "q", "t", "discovery", 0, text="Acme and Globex", citations=[
        Citation("https://g2.com/acme?utm_source=chatgpt.com", "g2.com"), Citation("https://g2.com/acme", "g2.com", kind="retrieved")])
    e = enrich_answer(ans, brands)
    assert len(e["citations"]) == 1 and e["citations"][0]["category"] == "review"


def test_parse_analysis():
    raw = '```json\n{"brands": {"acme": {"sentiment": "Positive", "descriptors": ["strong network", "fast"]},' \
          ' "Nope": {"sentiment": "negative"}}, "other_brands": ["Globex", "Hooli", "Hooli", " Pied Piper. "]}```'
    out = parse_analysis(raw, ["Acme"], ["Acme", "Globex"])
    assert out["sentiment"] == {"Acme": "positive"}
    assert out["perception"] == {"Acme": ["strong network", "fast"]}
    assert out["discovered"] == ["Hooli", "Pied Piper"]
    assert parse_analysis("not json", ["Acme"], ["Acme"]) == {}
    off = parse_analysis(raw, ["Acme"], ["Acme"], AnalysisConfig(discover_brands=False))
    assert off["discovered"] == [] and off["sentiment"]


def _responses_obj():
    ann = [NS(type="url_citation", url="https://a.com/x", title="A", uncited=False),
           NS(type="url_citation", url="https://b.org/y", title="B", uncited=True)]
    return NS(id="r1", model="openai/gpt-6.2-sol", output_text="Use Acme.",
              output=[NS(type="web_search_call", action=NS(query="best funds 2026", queries=["Best funds 2026", "acme reviews"])), NS(type="message", content=[NS(type="output_text", text="Use Acme.", annotations=ann)])],
              usage=NS(input_tokens=10, output_tokens=5, cost=0.0123, server_tool_use_details=NS(web_search_requests=2)))


def test_openrouter_parsing_and_request(monkeypatch):
    text, cites = parse_responses_output(_responses_obj())
    assert text == "Use Acme." and [(c.domain, c.kind) for c in cites] == [("a.com", "cited"), ("b.org", "retrieved")]
    assert responses_usage(_responses_obj()) == {"input_tokens": 10, "output_tokens": 5, "searches": 2, "cost_usd": 0.0123,
                                                 "queries": ["best funds 2026", "acme reviews"]}

    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    p = OpenRouterProvider(ProviderConfig(id="or:g", type="openrouter", model="google/gemini-3.8-flash"), RunConfig(country="DE"))
    assert p.label == "Gemini (gemini-3.8-flash)" and p.search_engine == "native"
    sent = {}
    p.client = NS(responses=NS(create=lambda **kw: sent.update(kw) or _responses_obj()))
    a = p.query("q")
    assert sent["tools"][0]["type"] == "openrouter:web_search"
    assert sent["tools"][0]["parameters"]["user_location"]["country"] == "DE"
    assert a.usage["cost_usd"] == 0.0123 and len(a.citations) == 2
    assert label_for_model("x-ai/grok-4.7") == "Grok (grok-4.7)"


def test_full_run_with_analyst_gaps_and_actions(cfg):
    logs = []
    run_id = run_tracking(cfg, providers=["m"], log=logs.append)
    store = Store(cfg.db_path)
    run, answers = store.get_run(run_id), store.answers(run_id)
    assert len(answers) == 2 * 3 and run["status"] == "done"
    assert all(a["usage"].get("input_tokens") for a in answers)
    assert {a["topic"] for a in answers} == {"Funding", "AI", "General"}
    assert any(a["analysis"].get("perception") for a in answers)

    m = compute_metrics(run, answers)
    assert m["by_topic"] and {t["topic"] for t in m["by_topic"]} == {"Funding", "AI"}
    assert m["source_categories"] and sum(c["citations"] for c in m["source_categories"]) == m["totals"]["citations"]
    assert all(s["category"] for s in m["sources"])
    assert isinstance(m["actions"], list) and all(a["type"] in ("owned", "earned", "tracking") for a in m["actions"])
    assert m["usage"]["input_tokens"] > 0
    # perspective switch
    g = compute_metrics(run, store.answers(run_id), target="Globex")
    assert g["target"] == "Globex" and "Acme" in g["competitors"]
    # filters
    f = compute_metrics(run, store.answers(run_id), providers=["m:beta"], topics=["AI"])
    assert f["totals"]["answers"] == 1 and [p["id"] for p in f["providers"]] == ["m:beta"]
    assert f["filters"]["all_topics"] == ["AI", "Funding", "General"]


def test_store_migrates_v2_database(tmp_path):
    db = tmp_path / "old.db"
    with sqlite3.connect(db) as c:
        c.executescript("""CREATE TABLE runs (id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL,
            brand TEXT NOT NULL, config_json TEXT NOT NULL, notes TEXT);
            CREATE TABLE answers (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, provider_id TEXT NOT NULL,
            provider_label TEXT NOT NULL, model TEXT, prompt_id TEXT NOT NULL, prompt_text TEXT NOT NULL, category TEXT NOT NULL,
            repeat_index INTEGER NOT NULL DEFAULT 0, text TEXT, citations_json TEXT, mentions_json TEXT, sentiment_json TEXT,
            latency_ms INTEGER, error TEXT, created_at TEXT NOT NULL);
            INSERT INTO runs VALUES ('r1','2026-01-01T00:00:00+00:00',NULL,'done','Acme','{}',NULL);
            INSERT INTO answers (run_id,provider_id,provider_label,prompt_id,prompt_text,category,text,citations_json,mentions_json,sentiment_json,created_at)
            VALUES ('r1','p','P','q','t','discovery','x','[]','[]','{}','2026-01-01');""")
    a = Store(db).answers("r1")[0]
    assert a["analysis"] == {} and a["usage"] == {} and a["topic"] == "General"


def test_suggest_with_mock(cfg, tmp_path):
    from aivis.providers import build_provider
    from aivis.suggest import suggest, write_suggestions
    data = suggest(cfg, build_provider(cfg.provider("m:alpha"), cfg.run), 5)
    assert len(data["prompts"]) == 5 and data["competitors"]
    out = write_suggestions(data, tmp_path / "s.yaml")
    assert "prompts:" in out.read_text()
