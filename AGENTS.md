# aivis

Python 3.10+. `CONTRIBUTING.md` has the ground rules and the steps for adding an engine.

## Commands

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[all,dev]"
pytest -q                          # offline, a few seconds
pytest -q tests/test_security.py   # one file
aivis init && aivis demo && aivis dashboard --db data/demo.db    # try it without keys
```

CI installs only `.[dev]`, on Python 3.10 to 3.13. A provider SDK imported at module level passes locally and fails there, so import SDKs inside the adapter.

**`aivis run` and `aivis check` call paid APIs.** Don't run them unless asked. Use the `mock` engine, `aivis demo` or `aivis run --dry-run`.

## Rules that are easy to break

- `config.example.yaml` and `aivis/examples/config.example.yaml` must be identical, and so must `.env.example` and `aivis/examples/env.example`. A test checks this.
- Read keys only through `aivis.secrets.get_secret`. Never log, store or return one.
- Tests never use the network. Test parsers with response fixtures shaped like the real API.
- Every state-changing dashboard route goes through the CSRF guard and respects `read_only`. Anything that touches keys works on localhost only.
- Existing databases must still open: put schema changes in the migration in `aivis/store.py`.
- Don't add a default cap on searches, tokens or cost. A cap changes the answer being measured, so limits stay opt-in.

## Code Review Rules

- Flag a key or raw provider error that could reach the database, an export, a log or the dashboard.
- Flag a changed metric definition that isn't updated in the README table.
- Flag a new engine without an offline parser test.
