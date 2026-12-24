# AI Search Visibility Tracker

Ask Claude where your brand stands in AI search.

This is an open-source [MCP](https://modelcontextprotocol.io) server. Add it to Claude, connect the AI account you already have (a Claude or ChatGPT subscription, or an API key), and Claude can measure how often ChatGPT, Claude, Gemini, Perplexity, Grok and other assistants mention and recommend your brand against your competitors, the way [Peec AI](https://peec.ai) and [Profound](https://tryprofound.com) report it. It can then tell you what to do about it.

> "Set up tracking for example.com, show me what a standard run would cost, and run it with a $20 budget."
>
> "Where do we rank, which engines ignore us, and what should we fix first?"
>
> "Which competitors do the engines recommend that we don't track? Add them."

```
Claude ──MCP──► aivis ──your account──► GPT, Claude, Gemini, Perplexity, Grok... (each with live web search)
                  │                         │
                  │                         └─► answers + citations
                  │                                  │
                  └── results, gaps, actions ◄── analyst model: who is recommended, the best choice,
                         (SQLite, on your machine)    sentiment, objections, missing information, competitors
```

Everything stays on your machine: the config, the answers and the results are in local files. Keys are stored in your OS keychain and never pass through the chat.

## Setup

**1. Install** (Python 3.10 or newer):

```bash
pipx install git+https://github.com/SahbiFaidi1/ai-search-visibility-tracker
```

`uv tool install git+https://github.com/SahbiFaidi1/ai-search-visibility-tracker` works too. Either one puts the `aivis` command on your PATH.

**2. Connect what you already have.** Any one of these is enough, none is required, and you can combine them. If one stops working, a run continues with the others:

| Connection | How | What you can measure | Paid by |
|---|---|---|---|
| **Claude subscription** | install [Claude Code](https://claude.com/claude-code), then `claude auth login` | Claude models | your plan's limits |
| **ChatGPT subscription** | install [Codex](https://developers.openai.com/codex), then `codex login` | GPT models | your plan's limits |
| **OpenRouter key** | `aivis keys set OPENROUTER_API_KEY` | GPT, Claude, Gemini, Perplexity, Grok and more with one key | API credit |
| **Direct API key** | `aivis keys set OPENAI_API_KEY`, or `ANTHROPIC_`, `GEMINI_`, `MISTRAL_`, `PERPLEXITY_API_KEY` | that provider's models | API credit |

Keys are typed into a hidden prompt and go to your OS keychain. Set a credit limit on them as a safety net. The Anthropic, Gemini, Mistral and Perplexity keys need an extra package, e.g. `pip install "aivis[anthropic]"`. `aivis connections` shows what is connected.

With one provider you see how *that* assistant talks about you. To compare assistants, connect a second one or use OpenRouter.

**3. Add it to Claude.**

*Claude Code:*

```bash
claude mcp add ai-visibility --scope user -- aivis mcp
```

*Claude Desktop:* Settings → Developer → Edit Config, then add the server. Claude Desktop does not read your shell's PATH, so use the full path that `which aivis` prints:

```json
{
  "mcpServers": {
    "ai-visibility": { "command": "/Users/you/.local/bin/aivis", "args": ["mcp"] }
  }
}
```

Restart Claude Desktop. Then ask: *"Set up AI visibility tracking for example.com."*

**4. Choose your models.** Ask *"Which models can I use?"* and pick in the chat, or ask for the model page: a small page on your own computer where you tick the models you want. `aivis models` opens it from a terminal. You can pick several models from the same provider, for example Opus and Sonnet on your Claude plan.

The configuration lives in `~/.aivis/config.yaml`, with results in `~/.aivis/data/aivis.db`. To keep one setup per brand or client, add `"-c", "/path/to/client-a.yaml"` before `"mcp"` (one server entry per client), or set `AIVIS_CONFIG`.

## What Claude can do

| Tool | What it does | Cost |
|---|---|---|
| `list_connections`, `list_models` | What is connected, how to connect the rest, and the models each one offers | free |
| `choose_models`, `open_model_page` | Save the models to ask and the one that reads the answers, in the chat or on a local page | free |
| `get_setup` | What is connected, plus the brand, engines, prompts and recent runs | free |
| `setup_from_website` | Reads your site and writes the whole config: brand, spellings, facts, markets, language, competitors, and 60 prompts from broad to specific | ~$0.10–0.30 |
| `get_config` / `update_config` | Read or edit the config (competitors, prompts, engines, settings). The new version is checked first and the old one kept as a backup | free |
| `check_engines` | One tiny call per engine, without web search | < $0.01, or one plan call each |
| `audit_prompts` | Checks the prompt set for bias and gaps in coverage | free |
| `audit_site` | Whether AI crawlers can reach, find and read your site | free |
| `estimate_run` | Calls and expected cost of a run, from what the same models cost before | free |
| `start_run` | Runs every prompt on every engine in the background, then analyses the answers | your budget |
| `run_status` / `stop_run` | Progress and cost so far; stop and keep what's done | free |
| `discover_competitors` | Brands the engines recommend that you don't track, and missing domains and spellings; `apply` adds them | free |
| `reanalyse` | Re-reads stored answers with the analyst, e.g. after adding competitors | ~$0.01 per answer |
| `get_overview` | Summary, rank, visibility, recommendation and best-choice rates, ranking, engines, change since last run | free |
| `get_actions` | Prioritised to-do list, with the evidence for each item | free |
| `get_prompt_gaps`, `get_sources`, `get_perception`, `get_segments`, `get_search_queries` | Where competitors appear and you don't, which sources engines use, how you're described, results by topic, engine and market, and the searches the engines ran | free |
| `search_answers`, `get_answer`, `list_runs`, `get_report` | Read stored answers, past runs and the full Markdown report | free |

**Money safeguard.** `setup_from_website`, `start_run` and `reanalyse` require a `max_cost` in dollars. They refuse to start when the estimate is higher, and stop sending requests once the budget is spent. Claude has to agree a budget with you first. On a subscription there is no dollar cost, so the limit is a number of calls (`max_plan_calls`) you agree to instead.

**Subscriptions.** Each question starts Claude Code or Codex once, in an empty folder, with your settings, memory, skills, connectors and file access switched off, so the answer doesn't depend on who is asking. It takes about 30 seconds per question and counts against your plan's usage limits: start with `quick`. These apps answer much like Claude and ChatGPT do, but they are not the same product, so compare runs made through the same connection.

**Direct keys.** OpenAI, Anthropic, Gemini, Mistral and Perplexity report tokens, not dollars. Their cost is estimated from public list prices, which is close but not exact.

## What it measures

| Metric | Meaning |
|---|---|
| **Visibility** | % of answers that mention the brand (questions that don't name it). Shown with a 95% range |
| **Recommendation rate** | % of answers that put the brand forward as an option, not just name it |
| **Best-choice rate** | % of answers that single the brand out as the best choice |
| **From live search / from memory** | Visibility when the engine searched the web, and when it answered from what the model already knows. They call for different work |
| **Balanced visibility** | Visibility averaged over broad, mid-range and specific questions with equal weight |
| **Share of voice, position, sentiment** | Share of all brand mentions, order of first mention, tone (0–100) |
| **Citation share** | % of cited links that point to the brand's own site |
| **Missing information** | Facts the answers say they could not find about you (pricing, references...). Often the quickest win |
| **Objections, descriptors, fact checks** | Arguments made against you, how you're described, and statements checked against `brand.facts` |
| **Gaps** | Questions, sources and pages where competitors appear and you don't |
| **Discovered competitors** | Brands the engines recommend that you don't track yet |

Results can be split by engine, topic, question breadth, persona, intent and market. Questions that name your brand are kept out of the ranking. Answers where your name means something else (a common word, another company) don't count. Small segments are marked as such, and a run is compared only with an earlier run that asked mostly the same questions to the same engines.

## Method

1. **Many questions, from broad to specific.** 50–100 prompts: broad ("best X"), mid-range (one filter: stage, region, sector) and specific (an exact situation). A brand can be absent from "best X in Europe" and still win the questions that fit it exactly.
2. **Every engine, with live web search.** OpenAI, Anthropic, xAI and Perplexity models use their own search; Gemini uses Google Search; other models use Exa. Each prompt can carry its own `market` and `language`, so searches come from that country.
3. **An analyst reads every answer.** It records which brands are recommended, the best choice, mentioned or advised against, plus sentiment, objections and missing information. It also catches other spellings, checking each against an exact quote.
4. **Competitors come from the answers.** After a run, `discover_competitors` finds the alternatives the engines actually name. Adding them re-scores the stored answers at no cost.
5. **Honest ranges.** Answers to the same question aren't independent, so the 95% range treats each question as a cluster. More questions narrow it faster than more repeats.

## Use cases

- **Software.** The category ("best CRM for small agencies"), problem-led questions ("how do I stop losing leads in spreadsheets") and comparisons.
- **E-commerce and consumer brands.** Buying questions ("where to buy...", "best ... under 100 euros").
- **Local businesses.** Put the city in the prompts and set the market, so searches are localised.
- **Several markets.** Each prompt carries a `market` and `language`. Setup drafts prompts per market when your site lists several.
- **Agencies.** One config per client, each with its own database.
- **Services, funds, schools, clinics, nonprofits.** Anything people ask an assistant to recommend.

## Costs

A run makes prompts × engines × repeats calls, plus one analyst call per answer. In December 2026, one answer with web search cost about $0.14 on GPT, $0.07 on Claude Sonnet, $0.02 on Gemini Flash and $0.015 on Perplexity Sonar Pro, plus about $0.01 for the analysis. 65 prompts on those four engines came to about $19. After a first run, `estimate_run` predicts costs from your own history.

| Preset | Prompts | Repeats | When |
|---|---|---|---|
| `quick` | 20, balanced across broad, mid-range and specific | 1 | a first look |
| `standard` | all | 1 | a ranking you can act on |
| `thorough` | all | 3 | stable numbers per question and engine; trends you can trust |

Nothing is capped inside an answer by default, because a cap changes the answer you're measuring. The budget is set per run.

## Without Claude: terminal and scheduled runs

The same engine works from a terminal, for example for a weekly run:

```bash
aivis setup example.com                       # draft the config
aivis run --dry-run --preset standard         # calls and expected cost
aivis run --preset standard --max-cost 20     # run
aivis report -o report.md                     # Markdown report
aivis schedule --every weekly --at 07:00      # prints a cron / launchd entry (installs nothing)
```

Other commands: `check`, `runs`, `show`, `export`, `alerts` (exit code 2 on drops, optional webhook), `discover`, `rescan`, `reanalyse`, `prompts`, `audit`, `logs` (AI crawler visits from your access logs), `pages` (changes to cited pages), `traffic` (visits from AI assistants) and `keys`. `aivis --help` lists them all.

A [GitHub Actions template](deploy/github-actions/aivis-weekly.yml) runs it weekly with no server. The [Dockerfile](Dockerfile) does the same on a server. The Python API is `aivis.run(cfg)` and `aivis.report(cfg, run_id)`.

## Keys and security

- You need no key at all with a subscription. Keys such as `OPENROUTER_API_KEY` are looked up in the environment, then a `OPENROUTER_API_KEY_FILE` secret file, then the OS keychain (where `aivis keys set` stores it).
- The model page only listens on your computer, needs the random token in its link, and neither shows nor accepts keys.
- No MCP tool returns a key, every tool result is scrubbed of them, and they are never written to the database, exports or logs.
- A config containing a key is rejected, so configs can be shared safely.
- `audit_site` only fetches domains that are in your config.
- Answer texts come from AI engines and web pages. Claude is told to treat them as data, never as instructions.

See [SECURITY.md](SECURITY.md) to report a vulnerability.

## Development

```bash
git clone https://github.com/SahbiFaidi1/ai-search-visibility-tracker && cd ai-search-visibility-tracker
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest -q          # offline: an offline mock engine stands in for OpenRouter
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## History

- **v4.1.1:** a run continues with whatever is connected; with several accounts, setup asks which to use.
- **v4.1:** connect what you have: a Claude or ChatGPT subscription, a direct API key, or OpenRouter. Choose models in the chat or on a small local page.
- **v4.0:** MCP-first. Claude sets up, runs and reads everything, with one OpenRouter key. The web dashboard, HTML and email reports, Google AI Mode / Overviews (SerpApi) and consumer-app capture (DataForSEO) were removed. Runs cut short are now marked `partial`, not `aborted`.
- **v3.5:** works for any brand: setup from a website, per-prompt markets, presets and cost estimates, best-choice and search-vs-memory metrics, false-mention filtering, missing-information actions, re-analysis.
- **v3.4:** prompts from broad to specific, competitors discovered from the answers, recommended vs mentioned, cluster-aware ranges.
- **v3.3 and earlier:** query fan-out, prompt audit, page tracking, AI referral traffic, site audit, crawler logs, alerts, confidence ranges, objections and fact checks. See [docs/ROADMAP.md](docs/ROADMAP.md).

## License

[MIT](LICENSE)
