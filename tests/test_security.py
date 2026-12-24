"""Key handling."""
import os
import re
import stat
import textwrap
from pathlib import Path

import pytest

from aivis import secrets as sec
from aivis.config import ConfigError, load_config

BASE = """
brand: {name: Acme, domains: [acme.com]}
competitors: [{name: Globex}]
prompts: [best tools]
providers:
  - {id: m, type: mock}
  - {id: or, type: openrouter, model: openai/gpt-6.2-sol, enabled: false}
analysis: {provider: m}
storage: {db: data/s.db}
"""


class FakeKeyring:
    def __init__(self):
        self.store = {}

    def get_password(self, svc, name):
        return self.store.get((svc, name))

    def set_password(self, svc, name, value):
        self.store[(svc, name)] = value

    def delete_password(self, svc, name):
        self.store.pop((svc, name), None)


@pytest.fixture
def fake_keyring(monkeypatch):
    kr = FakeKeyring()
    monkeypatch.setattr(sec, "_keyring", lambda: kr)
    return kr


@pytest.fixture
def no_keyring(monkeypatch):
    monkeypatch.setattr(sec, "_keyring", lambda: None)


@pytest.fixture
def cfg_path(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    p = tmp_path / "config.yaml"
    p.write_text(textwrap.dedent(BASE))
    return p


def test_keys_in_config_file_are_rejected(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text(textwrap.dedent(BASE).replace("enabled: false}", "enabled: false, api_key: sk-abc}"))
    with pytest.raises(ConfigError, match="Never put keys in the config file"):
        load_config(p)


def test_lookup_order_env_file_keychain(tmp_path, monkeypatch, fake_keyring):
    monkeypatch.delenv("X_KEY", raising=False)
    assert sec.get_secret("X_KEY") is None
    fake_keyring.set_password("aivis", "X_KEY", "from-keychain")
    assert sec.get_secret("X_KEY") == "from-keychain" and sec.secret_source("X_KEY") == "keychain"
    f = tmp_path / "secret.txt"
    f.write_text("from-file\n")
    monkeypatch.setenv("X_KEY_FILE", str(f))
    assert sec.get_secret("X_KEY") == "from-file" and sec.secret_source("X_KEY") == "file"
    monkeypatch.setenv("X_KEY", "from-env")
    assert sec.get_secret("X_KEY") == "from-env" and sec.secret_source("X_KEY") == "env"


def test_dotenv_store_is_private_and_quoted(tmp_path, monkeypatch, no_keyring):
    env = tmp_path / ".env"
    env.write_text("# keep me\nOTHER=1\nY_KEY=old\n")
    os.chmod(env, 0o644)
    assert sec.insecure_permissions(env)
    assert sec.set_secret("Y_KEY", 'a b"c$', dotenv_path=env) == "dotenv"
    text = env.read_text()
    assert "# keep me" in text and "OTHER=1" in text and text.count("Y_KEY=") == 1
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    from dotenv import dotenv_values
    assert dotenv_values(env)["Y_KEY"] == 'a b"c$'
    assert sec.delete_secret("Y_KEY", env) == [".env"] and "Y_KEY" not in env.read_text()
    with pytest.raises(ValueError):
        sec.set_secret("bad name", "v", dotenv_path=env)
    with pytest.raises(ValueError):
        sec.set_secret("Z_KEY", "two\nlines", dotenv_path=env)
    monkeypatch.delenv("Y_KEY", raising=False)


def test_keychain_store(fake_keyring, monkeypatch):
    monkeypatch.delenv("K_KEY", raising=False)
    assert sec.set_secret("K_KEY", "v1") == "keychain"
    assert fake_keyring.store[("aivis", "K_KEY")] == "v1"
    monkeypatch.delenv("K_KEY")
    assert sec.delete_secret("K_KEY") == ["keychain"]


def test_redaction():
    out = sec.redact("GET /search?q=x&api_key=abc123 failed. Authorization: Bearer sk-or-v1-0123456789abcdefXYZ; "
                     "AIzaSyA1234567890abcdefghijk mysecretvalue", ["mysecretvalue"])
    assert "abc123" not in out and "sk-or" not in out and "AIza" not in out and "mysecretvalue" not in out
    assert "api_key=[redacted]" in out


def test_runner_redacts_errors(cfg_path, monkeypatch):
    from aivis.providers.mock import MockProvider
    from aivis.runner import run_tracking
    from aivis.store import Store

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-supersecretvalue-123456")

    def boom(self, prompt):
        raise RuntimeError("401 for key sk-or-v1-supersecretvalue-123456 at url?api_key=sk-or-v1-supersecretvalue-123456")
    monkeypatch.setattr(MockProvider, "_query", boom)
    logs = []
    cfg = load_config(cfg_path)
    cfg.run.retries = 0
    rid = run_tracking(cfg, log=logs.append)
    a = Store(cfg.db_path).answers(rid)[0]
    assert "supersecret" not in a["error"] and "[redacted]" in a["error"]
    assert not any("supersecret" in line for line in logs)


def test_only_web_links_are_kept():
    from aivis.providers.base import make_citation
    assert make_citation("javascript:alert(1)") is None
    assert make_citation("data:text/html,x") is None
    assert make_citation("https://ok.com/a").domain == "ok.com"


def _csrf(client):
    return re.search(r'name="csrf-token" content="([^"]+)"', client.get("/").get_data(as_text=True)).group(1)


def test_packaged_examples_match_repo_root():
    root = Path(__file__).resolve().parent.parent
    assert (root / "config.example.yaml").read_text() == (root / "aivis/examples/config.example.yaml").read_text()
    assert (root / ".env.example").read_text() == (root / "aivis/examples/env.example").read_text()


def test_library_api(tmp_path):
    import aivis
    cfg = aivis.config_from_dict({
        "brand": {"name": "Acme", "domains": ["acme.com"]},
        "competitors": [{"name": "Globex"}],
        "prompts": ["best tools", "top vendors"],
        "providers": [{"id": "m", "type": "mock"}],
        "storage": {"db": "lib.db"},
    }, base_dir=tmp_path)
    run_id = aivis.run(cfg)
    rep = aivis.report(cfg, run_id)
    assert rep["totals"]["answers"] == 2 and set(rep["ranking"]) == {"Acme", "Globex"}
    assert aivis.report(cfg)["run"]["id"] == run_id
    with pytest.raises(LookupError):
        aivis.report(cfg, "nope")
