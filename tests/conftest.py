import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest


@pytest.fixture(autouse=True)
def _no_real_keychain(monkeypatch):
    """Tests never read or write the developer's real OS keychain (a stored key would change their results)."""
    import aivis.secrets as sec
    monkeypatch.setattr(sec, "_keyring", lambda: None)
