"""Regression tests for the PR #2 review findings."""
import textwrap

import pytest

from aivis import secrets as sec
from aivis.analysis import categorize_domain
from aivis.config import ConfigError, ProviderConfig, RunConfig, load_config
from aivis.metrics import compute_metrics
from aivis.models import Citation
from aivis.providers import build_provider
from aivis.providers.mock import MockProvider
from aivis.providers.serp_providers import NO_OVERVIEW
from aivis.runner import run_tracking
from aivis.store import Store

CONFIG = """
brand: {name: Acme, domains: [acme.com]}
competitors:
  - {name: Globex, domains: [globex.com]}
prompts:
  - text: best tools for teams
  - text: is Globex any good
providers:
  - {id: m, type: mock, models: [mock/a, mock/b]}
analysis: {provider: m:a}
storage: {db: data/r.db}
"""


def _write(tmp_path, text=CONFIG):
    p = tmp_path / "config.yaml"
    p.write_text(textwrap.dedent(text))
    return p


def fake_query(self, prompt):
    if self.cfg.id == "m:b":
        return NO_OVERVIEW, [], {}, {}
    return ("Acme and Globex are both solid.",
            [Citation(url="https://globex.com/pricing", domain="globex.com"),
             Citation(url="https://acme.com/about", domain="acme.com")], {}, {})


@pytest.fixture
def run(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(MockProvider, "_query", fake_query)
    monkeypatch.setattr("aivis.runner.analyse_answer", lambda *a, **k: calls.append(a[3]) or {})
    cfg = load_config(_write(tmp_path))
    rid = run_tracking(cfg, log=lambda s: None)
    store = Store(cfg.db_path)
    return store.get_run(rid), store.answers(rid), calls


def test_no_overview_is_not_an_answer(run):
    r, answers, analyst_calls = run
    m = compute_metrics(r, answers)
    assert m["overall"]["Acme"]["visibility"] == 100.0          # not diluted by m:b's placeholders
    b = next(p for p in m["providers"] if p["id"] == "m:b")
    assert b["no_overview"] == 2 and b["target_visibility"] is None
    assert m["totals"]["no_overview"] == 2
    assert NO_OVERVIEW not in analyst_calls                     # no analyst spend on placeholders
    assert all(p["cells"]["m:b"]["runs"] == 0 and p["cells"]["m:b"]["no_overview"] == 1 for p in m["prompts"])


def test_perspective_recomputes_branded_prompts_and_source_types(run):
    r, answers, _ = run
    acme = compute_metrics(r, [dict(a) for a in answers])
    globex = compute_metrics(r, [dict(a) for a in answers], target="Globex")
    assert acme["totals"]["eligible"] == 2                     # "is Globex any good" counts for Acme
    assert globex["totals"]["eligible"] == 1                   # ...but is branded for Globex
    assert next(p for p in globex["prompts"] if "Globex" in p["text"])["branded"] is True
    cats = {s["domain"]: s["category"] for s in globex["sources"]}
    assert cats == {"globex.com": "you", "acme.com": "competitor"}
    assert {s["domain"]: s["category"] for s in acme["sources"]} == {"globex.com": "competitor", "acme.com": "you"}


def test_path_source_rules():
    assert categorize_domain("sifted.eu", [], url="https://sifted.eu/rankings/top-vcs") == "review"
    assert categorize_domain("sifted.eu", [], url="https://sifted.eu/articles/x") == "news"
    assert categorize_domain("sifted.eu", []) == "news"
    over = {"example.com/blog": "ugc"}
    assert categorize_domain("example.com", [], over, "https://www.example.com/blog/post") == "ugc"
    assert categorize_domain("example.com", [], over, "https://example.com/blogger") == "editorial"


def test_model_ids_do_not_collide_across_authors(tmp_path):
    cfg = load_config(_write(tmp_path, CONFIG.replace("models: [mock/a, mock/b]", "models: [x/foo, y/foo, z/bar]")))
    assert [p.id for p in cfg.providers] == ["m:x-foo", "m:y-foo", "m:bar"]


def test_secret_inside_models_entry_is_rejected(tmp_path):
    bad = CONFIG.replace("models: [mock/a, mock/b]", "models: [{model: mock/a, api_key: sk-123}]")
    with pytest.raises(ConfigError, match="Never put keys"):
        load_config(_write(tmp_path, bad))


def test_openai_compatible_keeps_label():
    pc = ProviderConfig(id="local", type="openai_compatible", model="llama3", base_url="http://localhost:11434/v1",
                        label="Local Llama")
    assert build_provider(pc, RunConfig()).label == "Local Llama"


def test_empty_dataforseo_ai_mode_is_an_error(monkeypatch):
    monkeypatch.setenv("DATAFORSEO_LOGIN", "login")
    monkeypatch.setenv("DATAFORSEO_PASSWORD", "pw")
    empty = {"status_code": 20000, "tasks": [{"status_code": 20000, "result": [{"items": []}]}]}
    monkeypatch.setattr("aivis.providers.serp_providers._http_json", lambda *a, **k: empty)
    p = build_provider(ProviderConfig(id="d", type="dataforseo", options={"engine": "ai_mode"}), RunConfig())
    assert not p.query("best tools").ok


def test_schedule_creates_log_folder(tmp_path, capsys):
    from aivis.cli import main
    main(["-c", str(_write(tmp_path)), "schedule", "--format", "cron"])
    assert "mkdir -p" in capsys.readouterr().out


def test_keychain_save_replaces_dotenv_value(tmp_path, monkeypatch):
    store = {}
    kr = type("KR", (), {"get_password": lambda s, a, n: store.get(n),
                         "set_password": lambda s, a, n, v: store.__setitem__(n, v),
                         "delete_password": lambda s, a, n: store.pop(n, None)})()
    monkeypatch.setattr(sec, "_keyring", lambda: kr)
    env = tmp_path / ".env"
    env.write_text("R_KEY=old-value-123\n")
    monkeypatch.setenv("R_KEY", "old-value-123")              # as if loaded from .env at start
    assert sec.set_secret("R_KEY", "new-value-456", dotenv_path=env) == "keychain"
    assert "R_KEY" not in env.read_text()                    # .env can no longer shadow the keychain
    assert sec.secret_source("R_KEY", env) == "keychain"     # so the dashboard offers Remove
    monkeypatch.delenv("R_KEY")
    assert sec.get_secret("R_KEY") == "new-value-456"
    sec.delete_secret("R_KEY", env)


def test_dotenv_values_are_not_interpolated(tmp_path, monkeypatch, no_keyring):
    monkeypatch.delenv("Q_KEY", raising=False)
    cfg_path = _write(tmp_path)
    sec.set_secret("Q_KEY", "pa${HOME}ss$x", store="dotenv", dotenv_path=tmp_path / ".env")
    monkeypatch.delenv("Q_KEY")
    sec._SAVED.clear()
    load_config(cfg_path)
    import os
    assert os.environ["Q_KEY"] == "pa${HOME}ss$x"
    monkeypatch.delenv("Q_KEY")


@pytest.fixture
def no_keyring(monkeypatch):
    monkeypatch.setattr(sec, "_keyring", lambda: None)


def test_keys_command_reports_config_errors(tmp_path):
    from aivis.cli import main
    bad = _write(tmp_path, CONFIG.replace("{id: m, type: mock,", "{id: m, type: mock, token: abc,"))
    with pytest.raises(SystemExit, match="config error"):
        main(["-c", str(bad), "keys"])


def test_dashboard_job_error_redacts_known_values(tmp_path, monkeypatch, no_keyring):
    import re
    import time
    from aivis.dashboard.app import create_app
    cfg_path = _write(tmp_path, CONFIG.replace(
        "providers:\n", "providers:\n  - {id: or, type: openrouter, model: x/y, enabled: false}\n"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "plainvaluewithoutshape42")

    def boom(*a, **k):
        raise RuntimeError("upstream rejected plainvaluewithoutshape42")
    monkeypatch.setattr("aivis.runner.run_tracking", boom)
    cfg = load_config(cfg_path)
    c = create_app(cfg.db_path, config_path=cfg_path).test_client()
    csrf = re.search(r'name="csrf-token" content="([^"]+)"', c.get("/").get_data(as_text=True)).group(1)
    assert c.post("/api/job", json={}, headers={"X-CSRF-Token": csrf}).status_code == 200
    for _ in range(100):
        j = c.get("/api/job").get_json()
        if not j["running"]:
            break
        time.sleep(0.02)
    assert j["error"] and "plainvaluewithoutshape42" not in j["error"]
