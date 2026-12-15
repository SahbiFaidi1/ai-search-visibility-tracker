# Security policy

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub: **Security → Report a vulnerability** on this repository. Do not open a public issue. Include steps to reproduce and the version (`aivis --version`). You should get a reply within a week.

Never include real API keys in a report, issue, log excerpt or pull request. If you have pasted one somewhere public, revoke it at the provider straight away.

## How aivis handles secrets

- Keys are read from environment variables, `<NAME>_FILE` secret files, or the OS keychain (`aivis keys set`). Config files only name the variable and are rejected if they contain a key.
- `.env` files created by aivis are owner-only (`0600`), and aivis warns when one is readable by others.
- Keys are only sent to the provider they belong to. They are never written to the SQLite database, exports or logs, and provider error messages are redacted before they are stored or displayed.
- The dashboard binds to `127.0.0.1` by default, checks the `Host` header, requires a CSRF token for every write, and requires an access token on any other address. The key API is write-only, and key editing is disabled unless the dashboard is bound to loopback.

## Your responsibilities when self-hosting

- Put the dashboard behind HTTPS (a reverse proxy) before exposing it beyond your machine, and use `--read-only` for shared views.
- Generate the dashboard token randomly (`openssl rand -hex 24`) and keep it in a secret store, not in shell history.
- Set spending limits with your providers. A run can make hundreds of paid calls; `aivis run --dry-run` shows how many before you start.
- The database contains model answers about the brands you track. Treat `data/` as internal data.

## Supported versions

Only the latest release on `main` receives security fixes.
