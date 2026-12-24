# aivis

Python 3.10+. An MCP server (`aivis mcp`) that Claude uses to run and read AI-visibility tracking through whatever the user has connected (`aivis/connections.py`: Claude or ChatGPT subscription, or an API key); the CLI shares the same code. `CONTRIBUTING.md` has the ground rules.

## Commands

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest -q                          # offline, a few seconds
pytest -q tests/test_security.py   # one file
aivis run --dry-run                # counts calls and cost, sends nothing
```

CI installs only `.[dev]`, on Python 3.10 to 3.13. Import optional SDKs (`anthropic`, `google-genai`, ...) inside the function that needs them.

**`aivis run`, `check`, `setup`, `suggest` and `reanalyse` call paid APIs**, and so do the matching MCP tools. Don't run them unless asked. Use the `mock` engine or `--dry-run`.

## Rules that are easy to break

- `config.example.yaml` and `aivis/examples/config.example.yaml` must be identical, and so must `.env.example` and `aivis/examples/env.example`. A test checks this.
- Read keys only through `aivis.secrets.get_secret`. Never log, store or return one.
- Tests never use the network. Test parsers with response fixtures shaped like the real API.
- Every MCP tool that starts a run or a batch of analyst calls requires `max_cost` for API keys and `max_plan_calls` for subscriptions. No tool returns or accepts a key.
- Subscription engines (`providers/cli_provider.py`) must stay isolated: no user settings, memory, skills, connectors, shell or API-key variables. A leak changes the measurement.
- `aivis mcp` speaks JSON-RPC on stdout: never print to stdout while serving.
- Existing databases must still open: put schema changes in the migration in `aivis/store.py`.
- Don't add a default cap on an engine's searches, tokens or cost. A cap changes the answer being measured, so limits stay opt-in.

## Code Review Rules

- Flag a key or raw provider error that could reach the database, an export, a log or an MCP tool result.
- Flag a changed metric definition that isn't updated in the README table.
- Flag a new engine without an offline parser test.
