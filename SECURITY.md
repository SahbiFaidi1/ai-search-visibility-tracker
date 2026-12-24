# Security policy

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub: **Security → Report a vulnerability** on this repository. Do not open a public issue. Include steps to reproduce and the version (`aivis --version`). You should get a reply within a week.

Never include real API keys in a report, issue, log excerpt or pull request. If you have pasted one somewhere public, revoke it at the provider straight away.

## How aivis handles secrets

- Keys are read from environment variables, `<NAME>_FILE` secret files, or the OS keychain (`aivis keys set`). Config files only name the variable and are rejected if they contain a key.
- `.env` files created by aivis are owner-only (`0600`), and aivis warns when one is readable by others.
- Keys are only sent to the provider they belong to. They are never written to the SQLite database, exports or logs, and provider error messages are redacted before they are stored or displayed.
- The MCP server never returns the key: no tool exposes it, every tool result is scrubbed of it, and the key is set in a terminal (`aivis keys set`), never through the chat.
- Subscription engines run Claude Code or Codex in an empty temporary folder with user settings, connectors and shell access switched off. aivis never reads or copies their login.
- The model page binds to `127.0.0.1`, checks the `Host` header, and needs a random token for every request.
- MCP tools that spend money require a dollar budget (`max_cost`) and refuse to start above their estimate. `audit_site` only fetches domains in your config, and `update_config` refuses a config that contains a key.

## Your responsibilities

- Set a credit limit on your OpenRouter key. A run can make hundreds of paid calls; `estimate_run` (or `aivis run --dry-run`) shows how many and the expected cost before you start.
- The database contains model answers about the brands you track. Treat `data/` as internal data.

## Supported versions

Only the latest release on `main` receives security fixes.
