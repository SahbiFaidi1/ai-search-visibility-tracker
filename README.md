# AI Search Visibility Tracker

An open-source GEO (generative engine optimisation) tracker, run with the `aivis` command. Find out where your brand stands in AI search, the way [Peec AI](https://peec.ai) and [Profound](https://tryprofound.com) report it. You get:

- how often each engine mentions you vs. your competitors, and in what position
- which sources the engines rely on, and which of them recommend competitors but not you
- what to do about it

It asks ChatGPT, Claude, Gemini, Perplexity, Grok, DeepSeek, Meta AI, Mistral, Qwen, Kimi, Google AI Mode and Google AI Overviews the questions your buyers ask. It reads every answer and stores everything in SQLite. A local dashboard shows the results.

```
prompts x engines x repeats ──► answers + citations ──► mentions, positions, source types
                                        │
                                        └─► analyst LLM: sentiment, how you are described, other brands named
                                                                    │
            dashboard ◄── metrics, gaps, actions, trends ◄──────────┘
```

> **Status.** The test suite (92 tests) runs on recorded and mock data. The live engine paths are new: start with `aivis check` and a two-prompt run (`aivis run -n 2`) and look at the stored answers before you trust a full run.

## How a measurement works

1. **Write the questions.** 50 to 100 prompts your buyers would ask, from wide ("best X") to niche ("X for my exact situation"). `aivis suggest` drafts them and `aivis prompts` checks the set for bias.
2. **Ask the engines.** Every prompt goes to every engine with live web search, several times, because answers differ from one request to the next.
3. **Read every answer.** Brand names are matched in the text, and an analyst model labels each brand as recommended, mentioned in passing or advised against, with sentiment and objections.
4. **Find the real competitors.** `aivis discover --apply` adds the alternatives the engines named that you did not track, and re-scores the stored answers without new calls.
5. **Act.** The dashboard and report show the ranking, the prompts and sources where competitors appear and you do not, and a prioritised to-do list.

## What it measures

| Metric | Definition |
|---|---|
| **Visibility** | % of answers (non-branded prompts) that mention the brand |
| **Recommendation rate** | % of answers that put the brand forward as an option, not just name it (analyst) |
| **Balanced visibility** | visibility averaged over wide, segment and niche prompts with equal weight |
| **Share of voice** | brand's mentioning answers ÷ all tracked brands' mentioning answers |
| **Average position** | order of first mention among tracked brands (1 = named first) |
| **First-mention rate** | % of answers where the brand is named first |
| **Sentiment** | 0–100: (positive + ½ neutral) ÷ graded mentions, judged by the analyst LLM |
| **Citation share** | % of all cited URLs pointing at the brand's own domains |
| **Perception** | recurring phrases engines use to describe each brand |
| **Discovered competitors** | brands the engines recommend that you don't track yet |

Every metric can be viewed in four ways:

- **per engine**
- **per topic**
- **from any brand's perspective**, using the brand switcher
- **over time**, across runs

Branded prompts (questions that name your brand) are stored and shown. They are left out of the ranking, because you'd always appear in them.

### Brand perception

- **Descriptors.** The phrases engines use for each brand.
- **Objections.** The arguments answers make against you, with the sources cited alongside them.
- **Fact check.** List verified statements under `brand.facts`. Every answer that mentions you is checked against them, and the report shows which facts engines get wrong, the wrong claim, and the sources behind it.

### Segments

Give prompts a `breadth` (wide, segment, niche), `persona`, `intent`, `market` or `tags`, and the report breaks visibility and rank down by each, next to the per-topic and per-engine views.

### Gap analysis and actions

- **Prompt gaps.** Questions where at least one competitor is mentioned and you are not, with the engines you are missing from.
- **Source types.** Every cited domain is classed as `you`, `competitor`, `editorial`, `news`, `ugc` (Reddit, forums), `social`, `video`, `reference` (Wikipedia, Crunchbase), `review` (G2, Trustpilot) or `institutional`. You can add your own rules in config.
- **Source and URL gaps.** Domains and pages cited in answers that recommend competitors but not you. They are ranked by a gap score: the number of competitors mentioned, summed over those answers.
- **Actions.** A prioritised to-do list built from the above, in three kinds:
  - **owned**: content on your own site, and making it citable
  - **earned**: third-party sources to get onto
  - **tracking**: competitors to add

  Each action shows the evidence behind it.

## Engines

Each engine is one column in the report. Any engine whose key is missing is skipped, so you only need keys for the engines you want.

| `type` | What it is | Key |
|---|---|---|
| `openrouter` | **Any model on OpenRouter** with live web search (`openrouter:web_search`). Give a `models:` list and each model becomes its own engine. OpenAI, Anthropic, xAI and Perplexity models use their own native search. Gemini uses Google Search grounding. Other models use Exa. | `OPENROUTER_API_KEY` |
| `serpapi` | Real **Google AI Mode** (`engine: google_ai_mode`) and **AI Overviews** (`engine: google_ai_overview`). If Google shows no overview, the answer is recorded as "no AI Overview". | `SERPAPI_API_KEY` |
| `dataforseo` | Answers scraped from the **ChatGPT** or **Gemini** consumer apps (`engine: chat_gpt / gemini`), and Google AI Mode (`ai_mode`). | `DATAFORSEO_LOGIN` + `DATAFORSEO_PASSWORD` |
| `openai` | OpenAI Responses API with web search | `OPENAI_API_KEY` |
| `anthropic` | Claude Messages API with the web search tool | `ANTHROPIC_API_KEY` |
| `gemini` | Gemini with Google Search grounding | `GEMINI_API_KEY` |
| `perplexity` | Perplexity Agent API (preset) or Sonar chat | `PERPLEXITY_API_KEY` |
| `mistral` | Mistral Conversations API with web search | `MISTRAL_API_KEY` |
| `openai_compatible` | Any OpenAI-compatible endpoint (Groq, Together, Ollama…) | `api_key_env` |
| `mock` | Offline fake answers, for tests and demos | none |

**API vs. UI.** The `openrouter` and vendor-API engines call each model with web search turned on, which closely approximates what the product would say. The `serpapi` and `dataforseo` engines capture what users actually see in the product. Peec and Profound use the second approach. Using both is the most complete picture.

Microsoft Copilot has no public API, so it isn't covered.

The **analyst** is a cheap model that reads every answer once. It extracts sentiment and how each brand is described, and lists every other brand named. Set it with `analysis.provider`. Any provider entry works, including a disabled one. By default this is `openai/gpt-6-luna` via OpenRouter.

## Quick start

```bash
git clone https://github.com/SahbiFaidi1/ai-search-visibility-tracker && cd ai-search-visibility-tracker
python -m venv .venv && source .venv/bin/activate
pip install -e ".[all]"
aivis init                 # creates config.yaml and a private .env from the examples
```

1. Fill in `brand`, `competitors` and `prompts` in `config.yaml`.
2. Add your keys. Input is hidden, and the key goes to your OS keychain (or `.env` if there is none). An OpenRouter key alone covers ten engines.

```bash
aivis keys set OPENROUTER_API_KEY
aivis keys                 # which keys each engine needs, and whether they are set. Never the values.
```

```bash
aivis run --dry-run        # engines, call counts, which keys are missing
aivis check                # one tiny live call per engine
aivis run --summary        # the real run: ranking + top actions in the terminal
aivis dashboard            # http://127.0.0.1:5050
```

To explore the dashboard with no keys at all, use the demo. It writes mock answers for *your* brand to `data/demo.db`:

```bash
aivis demo && aivis dashboard --db data/demo.db
```

## API keys

You bring your own keys. You only pay the providers you choose, and aivis never sends keys anywhere except the provider's own API.

aivis looks for each key (for example `OPENROUTER_API_KEY`) in this order:

1. **Environment variable.** Your shell, CI secrets, `docker run -e`, or `.env` (loaded at start, without overriding real env vars).
2. **`<NAME>_FILE`.** A path to a file holding the key, for Docker and Kubernetes secrets (`OPENROUTER_API_KEY_FILE=/run/secrets/openrouter`).
3. **The OS keychain.** macOS Keychain, Windows Credential Manager, or Secret Service on Linux. This is where `aivis keys set` stores keys.

How keys are protected:

- **Never in the config file.** `config.yaml` names the variable (`api_key_env`), not the value. A literal `api_key:` in it is rejected with an error, so a config can be shared or committed safely.
- **`.env` is private.** `aivis keys set` and `aivis init` create it owner-only (`chmod 600`), and aivis warns if it becomes readable by others. It is gitignored.
- **Never printed or stored.** Keys are not written to the database, exports or logs. Provider errors are scrubbed of key values and key-like strings before they are stored or shown.
- **Write-only in the dashboard.** The Keys tab shows whether a key is set and where, never its value. You can only set keys from it when the dashboard is bound to localhost.

```bash
aivis keys set SERPAPI_API_KEY                  # prompt, input hidden
aivis keys set SERPAPI_API_KEY --store dotenv   # force .env instead of the keychain
printf %s "$KEY" | aivis keys set X --stdin     # from a script or password manager CLI
aivis keys delete SERPAPI_API_KEY
```

## Ways to run it

| How | Good for | Keys come from |
|---|---|---|
| **CLI** (`aivis run`) | ad-hoc runs on your machine | keychain, `.env` or env vars |
| **Dashboard** (`aivis dashboard`) | exploring results, Run now | same |
| **Cron / launchd** (`aivis schedule`) | weekly runs on your machine | same; prints the entry, installs nothing |
| **Docker** | isolated runs, servers | `-e` env vars or `*_FILE` secrets |
| **Docker Compose** ([`docker-compose.yml`](docker-compose.yml)) | an always-on dashboard | files in a read-only `secrets/` mount, via `*_FILE` |
| **GitHub Actions** ([`deploy/github-actions/aivis-weekly.yml`](deploy/github-actions/aivis-weekly.yml)) | scheduled tracking with no server | repository secrets |
| **Python library** | your own pipelines, notebooks, BI | anything above, or passed in code |

**Docker**

```bash
docker build -t aivis .
docker run --rm --user "$(id -u):$(id -g)" -v "$PWD:/work" -e OPENROUTER_API_KEY aivis run --summary
# -e NAME passes the value from your shell; --user lets the container write ./data as you
export AIVIS_UID=$(id -u) AIVIS_GID=$(id -g)
docker compose up -d     # dashboard on http://localhost:5050, keys from ./secrets/<name> files (see the compose file)
```

**GitHub Actions.** Copy the workflow into a repo that holds your `config.yaml`, and add your keys as repository secrets. Each run keeps history in the Actions cache, writes a ranking table to the run summary, and uploads the database, a JSON report and CSV as an artifact.

**As a library**

```python
import aivis

cfg = aivis.config_from_dict({
    "brand": {"name": "Acme", "domains": ["acme.com"]},
    "competitors": [{"name": "Globex"}],
    "prompts": ["best project management tools"],
    "providers": [{"id": "or", "type": "openrouter", "models": ["openai/gpt-6.2-sol", "perplexity/sonar-pro"]}],
})
run_id = aivis.run(cfg)               # keys from env / *_FILE / keychain
report = aivis.report(cfg, run_id)    # the same metrics the dashboard shows
print(report["ranking"], report["actions"][:3])
```

For scripts, `aivis run --json` and `aivis show --json` print the metrics to stdout. Logs go to stderr.

## Dashboard security

The dashboard can start paid runs and set keys, so it is locked down by default:

- **Localhost only.** It binds to `127.0.0.1`, and requests with any other `Host` header are refused, which blocks DNS-rebinding attacks.
- **Token required off localhost.** Serving on any other address requires an access token (`AIVIS_DASHBOARD_TOKEN`, at least 16 characters); it won't start without one. Browsers get a sign-in page. Scripts can send `Authorization: Bearer <token>`.
- **Write protection.** Every state-changing request needs a same-origin CSRF token. Responses carry a strict Content-Security-Policy, `X-Frame-Options: DENY` and `no-store` on the API. Only `http(s)` links from answers are rendered.
- **`--read-only`.** Disables Run now, deleting runs and key editing, for a dashboard you share with your team.
- **Key editing stays local.** Keys can never be edited from a dashboard bound to a non-loopback address.

```bash
export AIVIS_DASHBOARD_TOKEN=$(openssl rand -hex 24)
aivis dashboard --host 0.0.0.0 --read-only      # put HTTPS (a reverse proxy) in front before exposing it
```

`pip install "aivis[server]"` adds waitress, which the dashboard then uses instead of Flask's development server.

## Site audit, crawler logs, reports and alerts

**Can engines read your site?** `aivis audit` requests your own domain the way AI crawlers do and scores it:

- **Reachable.** The homepage loads quickly, and a request with an AI crawler user agent gets the same page as a browser (firewalls and bot protection often block them).
- **Findable.** robots.txt rules for 25 AI bots, split into training, search-index and live user-request bots; sitemap; llms.txt.
- **Readable.** The text is in the HTML without JavaScript; title, description, one h1, canonical; no `noindex` / `nosnippet`.
- **Structured.** schema.org JSON-LD that parses, with an Organization or Product entity.

```bash
aivis audit                       # the first brand domain in config.yaml
aivis audit example.com --page /pricing --page /docs --strict   # exit 2 on failures, for CI
```

**Which AI bots visit you?** `aivis logs` reads your own access logs (nginx / Apache combined format, or JSON lines from Cloudflare, Vercel, CloudFront; `.gz` works) and reports hits per bot, the pages they read, and the errors they were served. Nothing leaves your machine.

```bash
aivis logs /var/log/nginx/access.log*
```

**Reports.** `aivis report -o report.md` writes a Markdown report: where you stand, changes since the previous run, ranking, engines, segments, gaps, objections, fact checks and next actions.

**Alerts.** `aivis alerts` compares the latest run with the previous one and exits with code 2 when visibility, rank or sentiment drops, a competitor jumps, or a fact is contradicted repeatedly. A visibility drop only counts when it is outside the margin of error. Store a Slack-compatible webhook URL as a key to be notified:

```bash
aivis keys set AIVIS_WEBHOOK_URL
aivis run && aivis alerts --visibility-drop 5 --rank-drop 1
```

## Query fan-out, social channels and shopping

- **Searches the engines ran.** Engines turn a prompt into several web searches before they answer. aivis stores them (OpenAI, Anthropic, Gemini and DataForSEO report them) and lists the searches where your site was never cited: those are the queries to rank for.
- **Social channels.** Cited links on Reddit, YouTube, LinkedIn, X, Medium, GitHub and others are grouped by subreddit, channel or company page, with the number of answers that recommended a competitor and not you.
- **Product cards and ads.** SerpApi (AI Mode, AI Overviews) and DataForSEO (ChatGPT) return the product cards and ads shown with an answer. aivis reports which brands own them and in which slot.

All three appear in the dashboard's Sources tab, in `aivis report`, and as actions.

## Prompt audit

`aivis prompts` checks the prompt set before you spend money on a run: prompts that name your brand but count as discovery, leading wording, near-duplicates, too few unbranded prompts for a stable score, and lopsided topic, persona or intent coverage. `--strict` exits 2 on a biased prompt.

## Page-change tracking

```bash
aivis run && aivis pages snapshot    # stores the text of your pages that the run cited
aivis pages diff                     # what changed since the previous snapshot, next to the citation count
```

Only readable text is stored, in the same SQLite file as the runs. Use it to connect an edit to a gain or loss in citations.

## Traffic from AI assistants

```bash
aivis traffic --logs /var/log/nginx/access.log*        # visits referred by ChatGPT, Perplexity, Gemini, Claude, ...
aivis traffic --ga4-csv ga4.csv --gsc-csv Pages.csv    # CSV exports from GA4 and Search Console
aivis traffic --ga4-property 123456 --gsc-site sc-domain:example.com   # the Google APIs
```

With Search Console data it also lists the pages Google ranks that no AI answer cited. The API route needs `pip install "aivis[google]"` and a service-account file named by `GOOGLE_APPLICATION_CREDENTIALS`, with Viewer access to the property. Access is read-only.

## Use it from Claude, Cursor or n8n (MCP)

`aivis mcp` is a read-only [Model Context Protocol](https://modelcontextprotocol.io) server over stdio, with no extra dependency. It exposes runs, the overview, gaps, sources, actions, perception, search queries, segments, stored answers, and the site and prompt audits. It never returns API keys, and the site audit only accepts domains from your config.

```json
{"mcpServers": {"aivis": {"command": "aivis", "args": ["-c", "/path/to/config.yaml", "mcp"]}}}
```

## Reports by email

```bash
aivis report -o report.html                 # HTML (print to PDF from a browser)
aivis keys set SMTP_HOST                    # also SMTP_USER, SMTP_PASSWORD; optional SMTP_PORT, SMTP_FROM
aivis run && aivis report --email team@example.com
```

The connection is always encrypted (TLS on port 465, STARTTLS otherwise). Put the last line in the cron entry that `aivis schedule` prints to get a report after every run.

## Method: getting a result you can rely on

1. **A funnel of prompts, not a handful.** Mark each prompt `breadth: wide` (the whole category), `segment` (one filter: stage, region, sector) or `niche` (a specific situation). Visibility is reported per level, because a brand can be absent from "best X in Europe" and still win the questions that fit it exactly. Aim for 50 to 100 prompts, about 25% wide, 40% segment, 35% niche. `aivis suggest` drafts such a set and `aivis prompts` checks it.
2. **Competitors come from the answers.** Start with the competitors you know. After a run, `aivis discover` lists the alternatives the engines actually named that you do not track, with spelling variants merged. `aivis discover --apply` adds them to config.yaml and re-scores the stored answers, so the ranking reflects the market the engines describe, at no extra cost. `aivis rescan` re-scores any stored run after you edit the brand list by hand.
3. **Honest ranges.** Several engines answering one prompt are not independent samples. The 95% range treats each prompt as a cluster, so it is as wide as the data justifies. More prompts narrow it faster than more repeats.

## Accuracy first, with optional limits

By default nothing is capped: each model searches and reasons the way it normally does, because a cap changes the answer you are trying to measure.

- **Recommended vs mentioned.** The analyst labels every tracked brand in an answer as recommended, mentioned in passing or advised against. "Recommended" is the share of answers that put you forward as an option; visibility counts any mention.
- **Names the match missed.** If an answer uses another spelling or an abbreviation, the analyst reports it with an exact quote. It is counted only when that quote is found in the answer.
- **Balanced funnel score.** Visibility is also averaged across the wide, segment and niche levels with equal weight, so the mix of prompts does not tilt the headline.
- **Repeats.** `run.repeats: 3` asks every prompt three times per engine; answers differ from one request to the next.
- **Reliability.** An engine that fails five times in a row is skipped, and `aivis run --resume RUN_ID` finishes an interrupted run without repeating stored answers.
- **Optional limits.** `aivis run --max-cost 50` stops at a budget; `max_searches`, `max_output_tokens` and `reasoning_effort` on an OpenRouter entry cap a single answer. `aivis run -n 2` is a two-prompt smoke test.

## Trusting the numbers

AI answers vary from one request to the next, so a single run is a sample. aivis shows a 95% range next to visibility, flags runs with fewer than 10 ranked answers, and marks a change against the previous run as within the margin of error when the two ranges overlap. Raise `run.repeats` or add prompts to narrow the range.

## Configuration

See [`config.example.yaml`](config.example.yaml); every field is commented. The parts specific to GEO:

```yaml
prompts:
  - text: best Jira alternatives for software teams
    topic: Issue tracking          # dashboard breaks visibility down by topic
    category: comparison           # discovery | comparison | branded
    tags: [bottom-funnel]

providers:
  - id: or
    type: openrouter
    models: [openai/gpt-6.2-sol, anthropic/claude-sonnet-5.5, google/gemini-3.8-flash, x-ai/grok-4.7, perplexity/sonar-pro]
    # search_engine: auto          # auto | native | exa | parallel | perplexity | firecrawl
  - id: google-ai-mode
    type: serpapi
    engine: google_ai_mode

run:
  country: DE                      # localised search where the engine supports it
  language: en

analysis:
  provider: analyst                # cheap model id from providers
sources:
  categories:                      # override / extend source types
    news.ycombinator.com: ugc
```

Running `aivis suggest` drafts 25 more prompts and suggests competitors, based on your brand's `description`. It writes them to `suggestions.yaml` for you to review.

## Commands

| Command | What it does |
|---|---|
| `aivis init` | create `config.yaml` and a private `.env` from the examples |
| `aivis keys [set\|delete NAME]` | list which keys are needed and set, or store / remove one (hidden input) |
| `aivis providers` | list engine types, surfaces and key variables |
| `aivis run --dry-run` | show what a run would call and which keys are missing |
| `aivis check [-p ids]` | live smoke test per engine |
| `aivis run [-p ids] [-n N] [-r R] [--no-analysis] [--summary] [--json]` | run prompts × engines × repeats. `-p or` selects every model in the `or` entry. |
| `aivis run --resume RUN_ID [-r R]` | finish an interrupted run, or add repeats to it, without repeating stored answers |
| `aivis run --max-cost USD` | stop sending requests once the cost reported by providers reaches the budget |
| `aivis runs` / `aivis show [run] [--json]` | list runs / print a ranking |
| `aivis export [run] -f csv\|json` | export answers and metrics |
| `aivis report [run] [-o file.md]` | Markdown report with changes since the previous run |
| `aivis alerts [run] [--visibility-drop N] [--rank-drop N]` | exit 2 (and call a webhook) when you lose ground |
| `aivis audit [domain] [--page P] [--strict]` | check that AI engines can reach, find and read your site |
| `aivis logs FILES...` | AI crawler analytics from your access logs |
| `aivis prompts [--strict]` | check the prompt set for bias and coverage problems |
| `aivis pages snapshot\|diff` | track changes to the pages engines cite |
| `aivis traffic [--logs F] [--ga4-csv F] [--gsc-csv F]` | visits from AI assistants; Google pages never cited |
| `aivis mcp` | read-only MCP server for Claude, Cursor, n8n |
| `aivis discover [--apply]` | propose competitors from what the engines recommended; re-score the run |
| `aivis rescan [run]` | re-score a stored run with the current brand list, without calling engines |
| `aivis report --html / --email ADDR` | HTML report, or send it by email |
| `aivis suggest [-n 60]` | draft a wide-to-niche prompt set and competitors from the brand description |
| `aivis demo` | mock data for your brand in `data/demo.db` |
| `aivis schedule --every weekly --at 07:00 [--format cron\|launchd]` | print a cron line or launchd plist. It installs nothing. |
| `aivis dashboard [--port 5050] [--db path] [--host H --token T] [--read-only]` | web dashboard |

## Dashboard

The header has selectors for run, brand perspective, engine and topic. Below it are six tabs:

- **Overview.** KPIs, ranking, trend over time, an engine heat map, a topic breakdown and the top actions.
- **Competitors.** All tracked brands, how engines describe each one, and discovered competitors.
- **Prompts.** Prompt gaps, and the full prompt × engine matrix. Click any cell to read the answer, with brands highlighted, plus sentiment, perception, sources, tokens and cost.
- **Sources.** Source-type mix, source gaps, every cited domain, and the gap URLs.
- **Actions.** The prioritised list of owned, earned and tracking actions.
- **Engines.** Surface, model, errors, latency, tokens, searches and cost per engine.
- **Keys.** Which keys each engine needs and where each is stored. Values are never shown.

**Run now** starts a run from the browser and shows its progress.

## Costs

One run makes prompts × engines × repeats engine calls, plus up to one analyst call per answer. `aivis run --dry-run` prints the counts before you spend anything.

Nothing is capped by default, so a full run with web search on frontier models can cost tens of dollars; a two-prompt run (`-n 2`) shows the real cost per call first. `--max-cost` sets a budget and `--resume` continues a stopped run.

Where providers report usage, the dashboard shows tokens, search counts and cost per engine. OpenRouter and DataForSEO report cost directly. `run.per_provider_concurrency` throttles requests per engine. Failed calls are retried with backoff and stored as errors, so they don't abort the run.

## Adding an engine

Subclass `aivis.providers.base.Provider`. Implement `_query(prompt) -> (text, citations, raw, usage)` and optionally `_complete(prompt)` (needed to act as the analyst). Then register it in `aivis/providers/__init__.py`.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Report vulnerabilities privately, as described in [SECURITY.md](SECURITY.md).

## Development

```bash
pip install -e ".[all,dev]"
pytest
```

The tests cover:

- mention detection and source categorisation
- the analyst parser and every engine's response parsing (using SDK-shaped fixtures)
- `models:` expansion, database migration and metrics, gaps and actions
- a full mock run through to the dashboard API, including Run now
- key lookup order, keychain and `.env` storage, redaction, and the dashboard's CSRF, host, token and read-only guards

## Repository history

- **v1 (June 2025):** a single-engine prototype.
- **v2:** a multi-provider rewrite.
- **v3:** the GEO platform described above, adding OpenRouter, Google AI Mode / Overviews, ChatGPT UI scraping, the analyst, source types, gaps, actions and topics.
- **v3.4:** the method rework: wide-to-niche prompt funnel, competitors discovered from the answers, recommended vs mentioned, cluster-aware ranges, balanced funnel score, resume and budget.
- **v3.3:** query fan-out, social channels, product cards and ads, prompt audit, page-change tracking, AI referral traffic (logs, GA4, Search Console), MCP server, HTML and email reports.
- **v3.2:** confidence ranges and run-over-run changes, citation position, segments, objections, fact checks, `audit`, `logs`, `report` and `alerts`. See [docs/ROADMAP.md](docs/ROADMAP.md) for the comparison with commercial tools and what comes next.
- **v3.1:** open-source hardening: keychain / `*_FILE` key storage, `aivis keys`, redaction, dashboard auth, CSRF and read-only mode, Docker, GitHub Actions, the library API and CI.

## License

[MIT](LICENSE)
