import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest


@pytest.fixture(autouse=True)
def _no_real_keychain(monkeypatch):
    """Tests never read or write the developer's real OS keychain (a stored key would change their results)."""
    import aivis.secrets as sec
    monkeypatch.setattr(sec, "_keyring", lambda: None)


@pytest.fixture(autouse=True)
def _no_real_apps(monkeypatch):
    """Tests never start the developer's own Claude Code or Codex; tests that need them set up a fake."""
    from aivis.providers import cli_provider
    monkeypatch.setattr(cli_provider, "find_app", lambda name: None)
    monkeypatch.setattr(cli_provider, "_status", {})
