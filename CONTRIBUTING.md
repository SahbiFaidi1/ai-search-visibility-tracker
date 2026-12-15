# Contributing

Thanks for helping. Bug reports, new engines, metrics and dashboard improvements are all welcome.

## Setup

```bash
git clone https://github.com/SahbiFaidi1/ai-search-visibility-tracker && cd ai-search-visibility-tracker
python -m venv .venv && source .venv/bin/activate
pip install -e ".[all,dev]"
pytest
aivis init && aivis demo && aivis dashboard --db data/demo.db   # no keys needed
```

## Ground rules

- **No keys in the repo, tests or issues.** Tests must run offline: use the `mock` engine or SDK-shaped fixtures, as in `tests/test_v3.py`. CI has no API keys.
- **Keys only through `aivis.secrets.get_secret`.** Never read them from config values, and never log, store or return them. A new engine that needs more than one secret should list it in `ProviderConfig.secret_names`.
- **Every dashboard write goes through the CSRF guard.** New state-changing routes must respect `read_only`, and anything touching keys must stay loopback-only.
- **Keep it dependency-light.** Provider SDKs are optional extras, imported lazily inside the adapter.
- Add or update a test with each change, and keep `pytest` green.

## Adding an engine

1. Subclass `aivis.providers.base.Provider` and implement `_query(prompt) -> (text, citations, raw, usage)`. Add `_complete(prompt)` if it can act as the analyst.
2. Register it in `aivis/providers/__init__.py`, and add its key variable to `DEFAULT_KEY_ENV` in `aivis/config.py`.
3. Add a parser test with a response fixture shaped like the real API, and document the engine in the README and `config.example.yaml`. Keep `aivis/examples/config.example.yaml` identical; a test checks this.

## Pull requests

Keep PRs focused, describe what changed and how you tested it, and mention any change to stored data (the SQLite schema migrates in `aivis/store.py`).
