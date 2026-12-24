# Roadmap: how aivis compares with commercial GEO platforms

> **Since v4.0** the tracker is used through Claude (MCP) with a single OpenRouter key. The web dashboard,
> HTML and email reports, Google AI Mode / AI Overviews (SerpApi), consumer-app capture (DataForSEO) and
> (until v4.1) the direct vendor APIs were removed; the tables below describe the earlier versions.

Researched December 2026 from the public product pages and changelogs of Peec AI, Profound and Otterly.
Vendor claims are theirs; "aivis" columns describe this repository.

## What the commercial tools do

| Capability | Peec | Profound | Otterly | aivis before v3.2 | aivis v3.2 |
|---|---|---|---|---|---|
| Visibility, share of voice, position, sentiment per engine | yes | yes | yes | yes | yes |
| Many engines incl. Google AI Mode / Overviews, consumer-app answers | yes | yes | yes (11) | yes (OpenRouter, SerpApi, DataForSEO) | yes |
| Source / citation analysis, source types, gap analysis | yes | yes | yes | yes | yes |
| Citation position, retrieved vs cited | yes | partly | link position | no | **yes** |
| Topics, tags, personas, intent, markets | yes | yes | markets | topics only | **yes** (persona, intent, tags, per-prompt country) |
| Change vs previous period | yes | yes | yes | trend chart only | **yes** (deltas on every KPI) |
| Statistical confidence on small samples | dash under 5 checks | not stated | not stated | no | **yes** (95% intervals, low-sample flag) |
| Brand perception: attributes | yes | narratives | brand profiling | descriptor phrases | yes |
| Objections (recurring arguments against the brand) | yes | no | no | no | **yes** |
| Fact-checking against user-defined facts | yes | no | no | no | **yes** |
| Actions / recommendations with evidence | yes | agents | yes | yes | yes (+ fact, objection and site actions) |
| Site audit: robots.txt for AI bots, llms.txt, sitemap, schema, readable HTML | agent readiness, site checks | technical optimization | crawlability checker, content audit | no | **yes** (`aivis audit`) |
| AI crawler analytics from server logs | yes | yes | yes | no | **yes** (`aivis logs`) |
| Reports and alerts | agent routines, PDF | reports | CSV, Data Studio | CSV / JSON export | **yes** (`aivis report`, `aivis alerts`, webhook) |
| API | yes | yes | yes | dashboard JSON API + bearer token | yes |
| MCP server | yes | yes | yes | no | planned (phase 2) |
| Query fan-out (searches the model ran) | yes | no | yes | no | planned (phase 2) |
| AI referral traffic (GA4), Search Console | yes | yes | yes | no | planned (phase 3) |
| Prompt volumes from real user conversations | no | yes (licensed panel) | no | no | out of scope: needs licensed panel data |
| Shopping / ads tracking | catalog actions | yes | yes | no | planned (phase 3) |
| Content optimizer / writing agent | yes | yes | briefs | no | out of scope for now |
| Teams, SSO, workspaces | yes | yes | yes | single user, token | out of scope: self-hosted tool |

## Phase 1 (v3.2, this release)

Goal: make the numbers trustworthy and add the three analyses that need no third-party data.

1. **Trust in the numbers.** 95% Wilson intervals on visibility, a low-sample flag, and deltas against the
   previous comparable run for every KPI, engine and prompt.
2. **Sources.** Citation position (average rank of a domain or URL among an answer's sources), and
   retrieved vs cited counts where the engine reports the difference.
3. **Segments.** `persona`, `intent` and `country` on prompts, with a breakdown by any of them or by tag.
4. **Brand perception.** The analyst also extracts objections, and checks claims against `brand.facts`.
5. **Site audit.** `aivis audit` fetches your site the way AI agents do and checks robots.txt rules per AI
   bot, llms.txt, sitemap, structured data, and whether the content is readable without JavaScript.
6. **Crawler analytics.** `aivis logs access.log` reports which AI bots visit, what they read, errors they
   hit, split into training, search-index and user-request bots.
7. **Reports and alerts.** `aivis report` writes a Markdown report; `aivis alerts` exits non-zero and
   can call a webhook when visibility or rank drops, for cron and CI.

## Phase 2 (shipped in v3.3)

- MCP server (`aivis mcp`): runs, metrics, gaps, actions, perception, search queries and the audits for Claude, Cursor and n8n.
- Query fan-out: the web searches each engine ran, and the ones where your site is never cited.
- Prompt auditor (`aivis prompts`): biased wording, duplicates, coverage across topics, personas and intents.
- Social breakdown: subreddits, YouTube channels and LinkedIn pages behind the cited URLs.
- Page-change tracking (`aivis pages`): snapshots of your cited pages, diffed between runs.

## Phase 3 (shipped in v3.3)

- AI referral traffic (`aivis traffic`) from access logs, GA4 and Search Console (CSV exports or the Google APIs); pages that rank in Google but are never cited.
- Product cards and ads in ChatGPT, AI Mode and AI Overviews, from SerpApi and DataForSEO fields.
- HTML reports and reports by email over SMTP. PDF: print the HTML report from a browser.

## Next

- Verify the engine adapters against live APIs for every provider, including the product and search-query fields.
- Show the audit, crawler logs, traffic and page changes in the dashboard (today they are CLI and MCP only).
- OAuth sign-in for the Google APIs as an alternative to a service account.

## Not planned

- Prompt volumes. Profound's figures come from licensed consumer panels; there is no open source of this data.
- Hosted multi-tenant features (SSO, workspaces, billing). aivis is self-hosted: one config per brand.
