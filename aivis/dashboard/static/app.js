/* AI Search Visibility Tracker dashboard: fetches /api/run/<id>?providers=&topics=&target= and renders the report. */
(function () {
  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));
  const state = { runs: [], runId: null, provider: "", topic: "", target: "", tab: "overview", data: null, charts: {}, empty: false, settings: {} };
  const CSRF = document.querySelector('meta[name="csrf-token"]')?.content || "";
  const COLORS = ["#6b47ff", "#0ea5e9", "#f59e0b", "#10b981", "#ef4444", "#8b5cf6", "#14b8a6", "#f97316", "#64748b", "#a855f7", "#22c55e", "#e11d48"];
  const CAT_COLORS = { you: "#6b47ff", competitor: "#ef4444", editorial: "#0ea5e9", news: "#3b82f6", ugc: "#f59e0b", social: "#ec4899",
    video: "#dc2626", reference: "#10b981", review: "#14b8a6", institutional: "#64748b" };

  const fmt = (v, suffix = "") => (v === null || v === undefined ? "–" : `${v}${suffix}`);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const when = (iso) => (iso ? new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "");
  const num = (v) => (v === null || v === undefined ? "–" : Number(v).toLocaleString());
  const money = (v) => (v === null || v === undefined ? "–" : "$" + Number(v).toFixed(v < 1 ? 4 : 2));
  const youTag = (b) => (b === state.data.target ? ' <span class="tag you">you</span>' : "");

  // Only ever link to web URLs: answers and citations come from the open web.
  const safeUrl = (u) => (/^https?:\/\//i.test(String(u || "")) ? esc(u) : "#");

  async function getJSON(url, opts) {
    const r = await fetch(url, { credentials: "same-origin", ...(opts || {}) });
    if (r.status === 401) { location.href = "/login"; throw new Error("signed out"); }
    if (!r.ok) throw new Error(`${r.status} ${url}`);
    return r.json();
  }

  async function send(url, method, body) {
    const r = await fetch(url, { method, credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF }, body: body === undefined ? undefined : JSON.stringify(body) });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || `${r.status} ${r.statusText}`);
    return data;
  }

  function query() {
    const q = new URLSearchParams();
    if (state.provider) q.set("providers", state.provider);
    if (state.topic) q.set("topics", state.topic);
    if (state.target) q.set("target", state.target);
    return q.toString();
  }

  // ---- data ---------------------------------------------------------------
  async function loadRuns() {
    state.runs = await getJSON("/api/runs");
    const sel = $("#run-select");
    sel.innerHTML = state.runs.map((r) => `<option value="${esc(r.id)}">${esc(r.brand)} · ${when(r.started_at)} · ${r.n_ok}/${r.n_answers} ok${r.status !== "done" ? " · " + r.status : ""}</option>`).join("");
    state.empty = !state.runs.length;
    if (state.empty) {
      $("#run-subtitle").textContent = "No runs stored yet";
      showTab(state.tab);
      return;
    }
    if (!state.runId || !state.runs.some((r) => r.id === state.runId)) state.runId = state.runs[0].id;
    sel.value = state.runId;
    await loadRun();
  }

  async function loadRun() {
    state.data = await getJSON(`/api/run/${state.runId}?${query()}`);
    const f = state.data.filters || {};
    const staleProvider = state.provider && !(f.all_providers || []).some((p) => p.id === state.provider);
    const staleTopic = state.topic && !(f.all_topics || []).includes(state.topic);
    if (staleProvider || staleTopic) {
      if (staleProvider) state.provider = "";
      if (staleTopic) state.topic = "";
      state.data = await getJSON(`/api/run/${state.runId}?${query()}`);
    }
    showTab(state.tab);
    const d = state.data;
    $("#provider-select").innerHTML = `<option value="">All engines</option>` + d.filters.all_providers.map((p) => `<option value="${esc(p.id)}">${esc(p.label)}</option>`).join("");
    $("#provider-select").value = state.provider;
    $("#topic-select").innerHTML = `<option value="">All topics</option>` + d.filters.all_topics.map((t) => `<option>${esc(t)}</option>`).join("");
    $("#topic-select").value = state.topic;
    $("#target-select").innerHTML = d.brands.map((b) => `<option value="${esc(b.name)}">${esc(b.name)}${b.is_target ? " (you)" : ""}</option>`).join("");
    $("#target-select").value = d.target;
    render();
    loadTrend().catch(console.error);
  }

  // ---- rendering ----------------------------------------------------------
  function render() {
    const d = state.data, r = d.run;
    const filt = [state.provider && "engine: " + (d.providers[0]?.label || state.provider), state.topic && "topic: " + state.topic].filter(Boolean).join(" · ");
    $("#run-subtitle").textContent = `${d.target} · ${when(r.started_at)} · ${d.totals.ok}/${d.totals.answers} answers ok · ${d.totals.eligible} ranked${filt ? " · " + filt : ""}`;
    $$(".target-name").forEach((el) => (el.textContent = d.target));
    $("#actions-count").textContent = d.actions.length || "";
    renderKpis(); renderRankingChart(); renderEngineTable(); renderTopics(); renderActions();
    renderBrandTable(); renderPerception(); renderDiscovered(); renderSegments(); renderObjections();
    renderGaps(); renderMatrix();
    renderCategories(); renderSourceGaps(); renderSources(); renderUrlGaps(); renderFanout(); renderSocial(); renderShopping();
    renderProviders();
  }

  function renderKpis() {
    const d = state.data, t = d.overall[d.target] || {};
    const leader = d.leader, lead = d.overall[leader] || {};
    const gap = t.visibility != null && lead.visibility != null ? (t.visibility - lead.visibility).toFixed(1) : null;
    const dl = d.delta || {}, dy = (dl.brands || {})[d.target] || {};
    // change vs the previous run; `lower` marks metrics where a lower number is better
    const chg = (v, unit, lower) => {
      if (v == null || Math.abs(v) < 0.05) return "";
      const good = lower ? v < 0 : v > 0;
      return ` <span class="delta ${good ? "up" : "down"}" title="vs previous run">${good ? "▲" : "▼"} ${v > 0 ? "+" : ""}${v}${unit || ""}</span>`;
    };
    const ci = t.visibility_ci ? ` · 95% range ${t.visibility_ci[0]}–${t.visibility_ci[1]}%` : "";
    $("#sample-note")?.remove();
    if (t.low_sample && d.totals.eligible) $("#kpis").insertAdjacentHTML("beforebegin", `<p id="sample-note" class="muted note">Small sample: ${d.totals.eligible} ranked answers. Numbers are indicative; add prompts or repeats to narrow the range.</p>`);
    const kpis = [
      { label: "Rank", delta: chg(dl.target_rank, "", true), value: d.target_rank ? `#${d.target_rank}` : "–", sub: `of ${d.ranking.length} tracked brands${leader && leader !== d.target ? ` · leader: ${leader}` : ""}`, target: true },
      { label: "Visibility", delta: chg(dy.visibility, " pts"), value: fmt(t.visibility, "%"), sub: `in ${t.mentioned ?? 0} of ${t.answers ?? 0} answers${t.recommendation_rate != null ? ` · recommended in ${t.recommendation_rate}%` : ""}${(d.funnel || {}).balanced_visibility != null ? ` · ${d.funnel.balanced_visibility}% balanced across wide/segment/niche` : ""}${ci}${dy.visibility != null && Math.abs(dy.visibility) >= 0.05 && !dy.significant ? " · change within margin of error" : ""}` },
      { label: "Share of voice", delta: chg(dy.share_of_voice, " pts"), value: fmt(t.share_of_voice, "%"), sub: "of all tracked-brand mentions" },
      { label: "Avg. position", delta: chg(dy.avg_position, "", true), value: fmt(t.avg_position), sub: `named first in ${fmt(t.first_rate, "%")} of answers` },
      { label: "Sentiment", delta: chg(dy.sentiment), value: fmt(t.sentiment), sub: t.sentiment_counts && (t.sentiment_counts.positive + t.sentiment_counts.neutral + t.sentiment_counts.negative) ? `${t.sentiment_counts.positive} pos · ${t.sentiment_counts.neutral} neu · ${t.sentiment_counts.negative} neg` : "not judged" },
      { label: "Citation share", delta: chg(dy.citation_share, " pts"), value: fmt(t.citation_share, "%"), sub: `${t.own_citations ?? 0} links to your domains` },
      { label: "Prompt gaps", value: d.prompt_gaps.length, sub: `of ${d.totals.prompts} prompts` },
      { label: "Run cost", value: d.usage.cost_usd != null ? money(d.usage.cost_usd) : "–", sub: `${num(d.usage.searches)} searches · ${num((d.usage.input_tokens || 0) + (d.usage.output_tokens || 0))} tokens` },
    ];
    $("#kpis").innerHTML = kpis.map((k) => `<div class="kpi${k.target ? " target" : ""}"><div class="label">${esc(k.label)}</div><div class="value">${esc(k.value)}${k.delta || ""}</div><div class="sub">${esc(k.sub)}</div></div>`).join("");
  }

  function renderSegments() {
    const d = state.data, seg = d.segments || {};
    $("#segments").innerHTML = Object.keys(seg).map((dim) => `<h3 class="sub-head">By ${esc(dim)}</h3><table class="table"><thead><tr><th>${esc(dim)}</th><th class="num">Answers</th><th>Your visibility</th><th class="num">Rank</th><th>Leader</th></tr></thead><tbody>` +
      seg[dim].map((r) => `<tr><td>${esc(r.name)}</td><td class="num">${r.answers}</td><td><div class="cellbar"><div class="bar"><span style="width:${r.visibility ?? 0}%"></span></div><span>${fmt(r.visibility, "%")}</span></div></td><td class="num">${r.target_rank ? "#" + r.target_rank : "–"}</td><td>${r.leader === d.target ? '<span class="tag you">you</span>' : esc(r.leader || "–")}</td></tr>`).join("") + "</tbody></table>").join("");
  }

  function renderObjections() {
    const d = state.data, rows = ((d.objections || {})[d.target] || []).slice(0, 12);
    let html = `<thead><tr><th>Objection</th><th class="num">Answers</th><th class="num">Engines</th><th>Cited alongside</th></tr></thead><tbody>`;
    for (const o of rows) html += `<tr><td class="wrap">${o.answer_ids.length ? `<a href="#" data-answer="${o.answer_ids[0]}">${esc(o.objection)}</a>` : esc(o.objection)}</td><td class="num">${o.count}</td><td class="num" title="${esc(o.providers.join(", "))}">${o.providers.length}</td><td class="muted wrap">${esc(o.domains.join(", "))}</td></tr>`;
    $("#objection-table").innerHTML = html + (rows.length ? "" : `<tr><td colspan="4" class="muted">No objections found (or the analyst is off).</td></tr>`) + "</tbody>";
    const facts = d.facts || [];
    let fh = `<thead><tr><th>Fact</th><th class="num">Supported</th><th class="num">Contradicted</th><th>Wrong claim seen</th></tr></thead><tbody>`;
    for (const f of facts) {
      const c = f.claims[0];
      fh += `<tr><td class="wrap">${esc(f.fact)}</td><td class="num">${f.supported}</td><td class="num">${f.contradicted ? `<span class="status-missing">${f.contradicted}</span>` : 0}</td><td class="wrap muted">${c ? `<a href="#" data-answer="${c.answer_id}">${esc(c.claim || "open answer")}</a> · ${esc(c.provider)}` : "–"}</td></tr>`;
    }
    $("#fact-table").innerHTML = fh + (facts.length ? "" : `<tr><td colspan="4" class="muted">Add verified statements under <code>brand.facts</code> in config.yaml to have every answer checked against them.</td></tr>`) + "</tbody>";
    $$("#objection-table a[data-answer], #fact-table a[data-answer]").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); openAnswer([Number(a.dataset.answer)]); }));
  }

  function chart(id, config) {
    if (state.charts[id]) state.charts[id].destroy();
    state.charts[id] = new Chart(document.getElementById(id), config);
  }

  function renderRankingChart() {
    const d = state.data, ranking = d.ranking.slice(0, 15);
    chart("ranking-chart", {
      type: "bar",
      data: {
        labels: ranking,
        datasets: [
          { label: "Visibility %", data: ranking.map((b) => d.overall[b].visibility ?? 0), backgroundColor: ranking.map((b) => (b === d.target ? "#6b47ff" : "#c7cbd8")), borderRadius: 6 },
          { label: "Share of voice %", data: ranking.map((b) => d.overall[b].share_of_voice ?? 0), backgroundColor: ranking.map((b) => (b === d.target ? "#b39cff" : "#e3e5ec")), borderRadius: 6 },
        ],
      },
      options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true, max: 100, ticks: { callback: (v) => v + "%" } } }, plugins: { legend: { position: "bottom" } } },
    });
  }

  function heat(v) {
    if (v === null || v === undefined) return "";
    const a = Math.min(1, v / 100) * 0.75 + 0.05;
    return `style="background: rgba(107,71,255,${a.toFixed(2)}); color:${v > 55 ? "#fff" : "#222"}"`;
  }

  function renderEngineTable() {
    const d = state.data, provs = d.providers;
    let html = `<thead><tr><th>Brand</th>${provs.map((p) => `<th class="num" title="${esc(p.model || "")}">${esc(p.label)}${p.surface === "ui" ? ' <span class="tag">ui</span>' : ""}</th>`).join("")}<th class="num">All</th></tr></thead><tbody>`;
    for (const b of d.ranking) {
      html += `<tr class="${b === d.target ? "target" : ""}"><td>${esc(b)}${youTag(b)}</td>`;
      for (const p of provs) {
        const s = d.by_provider[p.id]?.brands[b];
        html += `<td class="heat" ${heat(s?.visibility)}>${fmt(s?.visibility, "%")}</td>`;
      }
      html += `<td class="heat" ${heat(d.overall[b].visibility)}>${fmt(d.overall[b].visibility, "%")}</td></tr>`;
    }
    $("#engine-table").innerHTML = html + "</tbody>";
  }

  function renderTopics() {
    const d = state.data;
    let html = `<thead><tr><th>Topic</th><th class="num">Answers</th><th>Your visibility</th><th class="num">Rank</th><th>Leader</th></tr></thead><tbody>`;
    for (const t of d.by_topic) {
      const you = t.brands[d.target] || {}, lead = t.brands[t.leader] || {};
      html += `<tr><td><a href="#" data-topic="${esc(t.topic)}">${esc(t.topic)}</a></td><td class="num">${t.answers}</td>
        <td><div class="cellbar"><div class="bar"><span style="width:${you.visibility ?? 0}%"></span></div><span>${fmt(you.visibility, "%")}</span></div></td>
        <td class="num">${t.target_rank ? "#" + t.target_rank : "–"}</td><td>${t.leader === d.target ? '<span class="tag you">you</span>' : `${esc(t.leader || "–")} <span class="muted">${fmt(lead.visibility, "%")}</span>`}</td></tr>`;
    }
    $("#topic-table").innerHTML = html + "</tbody>";
    $$("#topic-table a[data-topic]").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); state.topic = a.dataset.topic; loadRun().catch(showError); }));
  }

  function actionCard(a) {
    return `<div class="action ${a.priority}"><div class="action-head"><span class="tag ${a.type}">${a.type}</span><span class="prio ${a.priority}">${a.priority}</span><b>${esc(a.title)}</b></div>
      <div class="action-detail">${esc(a.detail)}</div>
      ${a.evidence.length ? `<ul class="evidence">${a.evidence.map((e) => `<li>${/^https?:\/\//.test(e) ? `<a href="${safeUrl(e)}" target="_blank" rel="noopener noreferrer">${esc(e)}</a>` : esc(e)}</li>`).join("")}</ul>` : ""}</div>`;
  }

  function renderActions() {
    const acts = state.data.actions;
    const empty = '<p class="muted">No actions: either there is no data yet, or you lead everywhere.</p>';
    $("#actions").innerHTML = acts.length ? acts.map(actionCard).join("") : empty;
    $("#actions-preview").innerHTML = acts.length ? acts.slice(0, 3).map(actionCard).join("") : empty;
  }

  function renderBrandTable() {
    const d = state.data;
    let html = `<thead><tr><th>#</th><th>Brand</th><th>Visibility</th><th class="num">Mentioned</th><th class="num">Share of voice</th><th class="num">Avg. position</th><th class="num">First</th><th class="num">Sentiment</th><th class="num">Citation share</th></tr></thead><tbody>`;
    d.ranking.forEach((b, i) => {
      const s = d.overall[b];
      html += `<tr class="${b === d.target ? "target" : ""}"><td>${i + 1}</td><td>${esc(b)}${youTag(b)}</td>
        <td><div class="cellbar"><div class="bar ${b === d.target ? "" : "other"}"><span style="width:${s.visibility ?? 0}%"></span></div><span>${fmt(s.visibility, "%")}</span></div></td>
        <td class="num">${s.mentioned}/${s.answers}</td><td class="num">${fmt(s.share_of_voice, "%")}</td><td class="num">${fmt(s.avg_position)}</td>
        <td class="num">${fmt(s.first_rate, "%")}</td><td class="num">${fmt(s.sentiment)}</td><td class="num">${fmt(s.citation_share, "%")}</td></tr>`;
    });
    $("#brand-table").innerHTML = html + "</tbody>";
  }

  function renderPerception() {
    const d = state.data;
    const rows = d.ranking.filter((b) => (d.perception[b] || []).length).slice(0, 10);
    $("#perception").innerHTML = rows.length ? rows.map((b) => `<div class="perc"><div class="perc-brand">${esc(b)}${youTag(b)}</div><div class="chips">${d.perception[b].map((p) => `<span class="chip">${esc(p.phrase)} <span class="muted">×${p.count}</span></span>`).join("")}</div></div>`).join("")
      : '<p class="muted">No perception data. It is collected by the analyst (analysis.provider in config.yaml).</p>';
  }

  function renderDiscovered() {
    const d = state.data;
    let html = `<thead><tr><th>Name</th><th class="num">Answers</th><th class="num">Visibility</th><th class="num">Prompts</th><th class="num">Engines</th></tr></thead><tbody>`;
    for (const x of d.discovered.slice(0, 25)) html += `<tr><td>${esc(x.name)}</td><td class="num">${x.answers}</td><td class="num">${fmt(x.visibility, "%")}</td><td class="num">${x.prompts}</td><td class="num" title="${esc(x.providers.join(", "))}">${x.providers.length}</td></tr>`;
    $("#discovered-table").innerHTML = html + (d.discovered.length ? "" : `<tr><td colspan="5" class="muted">None found (or the analyst is off).</td></tr>`) + "</tbody>";
  }

  function renderGaps() {
    const d = state.data;
    const label = (pid) => d.providers.find((p) => p.id === pid)?.label || pid;
    let html = `<thead><tr><th>Prompt</th><th>Topic</th><th class="num">Your visibility</th><th>Missing on</th><th>Shown instead</th></tr></thead><tbody>`;
    for (const g of d.prompt_gaps.slice(0, 40)) html += `<tr><td class="prompt">${esc(g.text)}</td><td>${esc(g.topic)}</td><td class="num">${fmt(g.visibility, "%")}</td><td class="muted wrap">${esc(g.missing_engines.map(label).join(", "))}</td><td class="wrap">${esc(g.competitors.map((c) => c.brand).join(", "))}</td></tr>`;
    $("#gap-table").innerHTML = html + (d.prompt_gaps.length ? "" : `<tr><td colspan="5" class="muted">No gaps: wherever a competitor appears, you appear too.</td></tr>`) + "</tbody>";
  }

  function renderMatrix() {
    const d = state.data, provs = d.providers;
    let html = `<thead><tr><th>Prompt</th><th>Topic</th><th class="num">Visibility</th>${provs.map((p) => `<th>${esc(p.label)}</th>`).join("")}<th>Leader</th></tr></thead><tbody>`;
    for (const row of d.prompts) {
      html += `<tr><td class="prompt">${esc(row.text)} ${row.category === "branded" ? '<span class="tag branded">branded</span>' : ""}</td><td class="muted">${esc(row.topic)}</td><td class="num">${fmt(row.visibility, "%")}</td>`;
      for (const p of provs) {
        const c = row.cells[p.id];
        if (!c) { html += `<td></td>`; continue; }
        if (c.runs === 0 && c.errors) { html += `<td class="cell err" data-ids="${c.answer_ids.join(",")}">error</td>`; continue; }
        const cls = c.mention_rate === 100 ? "yes" : c.mention_rate > 0 ? "partial" : "no";
        const lbl = c.mentioned ? `#${fmt(c.position)}${c.runs > 1 ? ` · ${c.mention_rate}%` : ""}` : "–";
        html += `<td class="cell ${cls}" data-ids="${c.answer_ids.join(",")}" title="${c.mentioned}/${c.runs} answers mention ${esc(d.target)}; brands: ${esc(c.brands.join(", "))}">${lbl}</td>`;
      }
      html += `<td>${row.leader ? esc(row.leader) + youTag(row.leader) : "–"}</td></tr>`;
    }
    const tbl = $("#matrix-table");
    tbl.innerHTML = html + "</tbody>";
    tbl.querySelectorAll("td.cell").forEach((td) => td.addEventListener("click", () => { const ids = td.dataset.ids.split(",").filter(Boolean); if (ids.length) openAnswer(ids.map(Number)); }));
  }

  function catTag(c) { return `<span class="tag cat" style="--c:${CAT_COLORS[c] || "#64748b"}">${esc(c)}</span>`; }

  function renderCategories() {
    const cats = state.data.source_categories;
    chart("category-chart", {
      type: "doughnut",
      data: { labels: cats.map((c) => c.category), datasets: [{ data: cats.map((c) => c.citations), backgroundColor: cats.map((c) => CAT_COLORS[c.category] || "#94a3b8") }] },
      options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { position: "right", labels: { boxWidth: 10 } },
        tooltip: { callbacks: { label: (ctx) => `${ctx.label}: ${ctx.raw} citations (${cats[ctx.dataIndex].share}%)` } } } },
    });
  }

  function renderFanout() {
    const f = state.data.fanout || { queries: [], total: 0 };
    $("#fanout-note").textContent = f.total ? `${f.total} distinct web searches` : "";
    let html = `<thead><tr><th>Search query</th><th class="num">Times</th><th class="num">Engines</th><th>Your site</th></tr></thead><tbody>`;
    for (const q of f.queries.slice(0, 25)) html += `<tr><td class="wrap">${esc(q.query)}</td><td class="num">${q.count}</td><td class="num" title="${esc(q.providers.join(", "))}">${q.providers.length}</td><td>${q.target_cited ? '<span class="tag you">cited</span>' : q.names_target ? '<span class="muted">names you</span>' : '<span class="status-missing">not cited</span>'}</td></tr>`;
    $("#fanout-table").innerHTML = html + (f.queries.length ? "" : `<tr><td colspan="4" class="muted">No search queries reported. OpenAI, Anthropic, Gemini and DataForSEO engines report them when web search is on.</td></tr>`) + "</tbody>";
  }

  function renderSocial() {
    const rows = ((state.data.social || {}).channels || []).slice(0, 25);
    let html = `<thead><tr><th>Platform</th><th>Channel</th><th class="num">Citations</th><th class="num">Gap answers</th></tr></thead><tbody>`;
    for (const s of rows) {
      html += `<tr><td>${esc(s.platform)}</td><td class="wrap"><a href="${safeUrl(s.urls[0])}" target="_blank" rel="noopener noreferrer">${esc(s.channel)}</a></td><td class="num">${s.citations}</td><td class="num">${s.gap_answers}</td></tr>`;
    }
    $("#social-table").innerHTML = html + (rows.length ? "" : `<tr><td colspan="4" class="muted">No social or community sources cited in this run.</td></tr>`) + "</tbody>";
  }

  function renderShopping() {
    const d = state.data, s = d.shopping || {}, rows = [...(s.products || []).map((p) => ({ ...p, kind: "product" })), ...(s.ads || []).map((p) => ({ ...p, kind: "ad" }))];
    $("#shopping-card").classList.toggle("hidden", !rows.length);
    if (!rows.length) return;
    $("#shopping-note").textContent = `${s.answers_with_products} answers with product cards · ${s.target_products} cards are yours`;
    let html = `<thead><tr><th>Product</th><th>Type</th><th>Brand</th><th class="num">Shown</th><th class="num">Avg. slot</th><th class="num">Price</th><th>Merchant</th></tr></thead><tbody>`;
    for (const p of rows.slice(0, 30)) html += `<tr><td class="wrap">${esc(p.title)}</td><td>${p.kind}</td><td>${p.brand === d.target ? '<span class="tag you">you</span>' : esc(p.brand)}</td><td class="num">${p.count}</td><td class="num">${p.position}</td><td class="num">${p.price != null ? esc(`${p.price} ${p.currency || ""}`) : "–"}</td><td>${esc(p.merchant || "–")}</td></tr>`;
    $("#shopping-table").innerHTML = html + "</tbody>";
  }

  function renderSourceGaps() {
    const rows = state.data.source_gaps.slice(0, 15);
    let html = `<thead><tr><th>Domain</th><th>Type</th><th class="num">Gap score</th><th class="num">Gap answers</th><th class="num" title="Average rank among each answer's sources">Position</th><th>Recommends</th></tr></thead><tbody>`;
    for (const s of rows) html += `<tr><td><a href="https://${esc(s.domain)}" target="_blank" rel="noopener">${esc(s.domain)}</a></td><td>${catTag(s.category)}</td><td class="num">${s.gap_score}</td><td class="num">${s.gap_answers}</td><td class="num">${fmt(s.position)}</td><td class="wrap">${esc(s.competitors.join(", "))}</td></tr>`;
    $("#source-gap-table").innerHTML = html + (rows.length ? "" : `<tr><td colspan="6" class="muted">No source gaps.</td></tr>`) + "</tbody>";
  }

  function renderSources() {
    const d = state.data, rows = d.sources.slice(0, 60);
    let html = `<thead><tr><th>Domain</th><th>Type</th><th class="num" title="Used in the answer / fetched but not used">Cited / retrieved</th><th class="num" title="Average rank among each answer's sources">Position</th><th class="num">% of answers</th><th class="num">With you</th><th class="num">With competitors</th><th>Engines</th></tr></thead><tbody>`;
    for (const s of rows) {
      const owner = s.owner !== "other" ? ` <span class="muted">${esc(s.owner)}</span>` : "";
      html += `<tr><td><a href="https://${esc(s.domain)}" target="_blank" rel="noopener">${esc(s.domain)}</a></td><td>${catTag(s.category)}${owner}</td><td class="num">${s.cited} / ${s.retrieved}</td><td class="num">${fmt(s.position)}</td><td class="num">${fmt(s.answer_pct, "%")}</td><td class="num">${s.with_target}</td><td class="num">${s.with_competitors}</td><td class="muted">${s.providers.length}</td></tr>`;
    }
    $("#sources-table").innerHTML = html + (rows.length ? "" : `<tr><td colspan="8" class="muted">No sources captured. Engines without web search return none.</td></tr>`) + "</tbody>";
  }

  function renderUrlGaps() {
    const rows = state.data.url_gaps.slice(0, 30);
    let html = `<thead><tr><th>URL</th><th>Type</th><th class="num">Gap answers</th><th class="num">Citations</th><th>Recommends</th></tr></thead><tbody>`;
    for (const u of rows) html += `<tr><td class="wrap url"><a href="${safeUrl(u.url)}" target="_blank" rel="noopener noreferrer">${esc(u.title || u.url)}</a><div class="muted">${esc(u.url)}</div></td><td>${catTag(u.category)}</td><td class="num">${u.gap_answers}</td><td class="num">${u.citations}</td><td class="wrap">${esc(u.competitors.join(", "))}</td></tr>`;
    $("#url-gap-table").innerHTML = html + (rows.length ? "" : `<tr><td colspan="5" class="muted">No gap URLs.</td></tr>`) + "</tbody>";
  }

  function renderProviders() {
    const d = state.data;
    let html = `<thead><tr><th>Engine</th><th>Model</th><th>Surface</th><th class="num">Answers</th><th class="num">Errors</th><th class="num">Your visibility</th><th class="num">Your rank</th><th class="num">Latency</th><th class="num">Tokens in/out</th><th class="num">Searches</th><th class="num">Cost</th></tr></thead><tbody>`;
    for (const p of d.providers) html += `<tr><td>${esc(p.label)} <span class="muted">${esc(p.id)}</span></td><td>${esc(p.model || "–")}</td><td><span class="tag">${esc(p.surface)}</span></td><td class="num">${p.ok}/${p.answers}${p.no_overview ? ` <span class="muted" title="queries where Google showed no AI answer">(${p.no_overview} none)</span>` : ""}</td><td class="num">${p.errors}</td><td class="num">${fmt(p.target_visibility, "%")}</td><td class="num">${p.target_rank ? "#" + p.target_rank : "–"}</td><td class="num">${p.avg_latency_ms ? p.avg_latency_ms + " ms" : "–"}</td><td class="num">${num(p.input_tokens)} / ${num(p.output_tokens)}</td><td class="num">${num(p.searches)}</td><td class="num">${money(p.cost_usd)}</td></tr>`;
    $("#provider-table").innerHTML = html + "</tbody>";
  }

  async function loadTrend() {
    const d = state.data;
    const t = await getJSON(`/api/trend?brand=${encodeURIComponent(d.run.brand)}&${query()}`);
    const labels = t.points.map((p) => when(p.started_at));
    const brands = Object.keys(t.series).filter((b) => b === d.target || d.ranking.indexOf(b) < 6);
    chart("trend-chart", {
      type: "line",
      data: { labels, datasets: brands.map((b, i) => ({ label: b, data: t.series[b], borderColor: b === d.target ? "#6b47ff" : COLORS[(i + 1) % COLORS.length], borderWidth: b === d.target ? 3 : 1.5, tension: 0.25, pointRadius: 3, spanGaps: true })) },
      options: { responsive: true, maintainAspectRatio: false, scales: { y: { beginAtZero: true, max: 100, ticks: { callback: (v) => v + "%" } } }, plugins: { legend: { position: "bottom", labels: { boxWidth: 10 } } } },
    });
  }

  // ---- answer modal --------------------------------------------------------
  async function openAnswer(ids) {
    const answers = await Promise.all(ids.map((id) => getJSON(`/api/answer/${id}`)));
    const d = state.data;
    const names = d.brands.map((b) => [b.name, ...(b.aliases || [])]).flat().filter(Boolean).sort((a, b) => b.length - a.length);
    const re = names.length ? new RegExp(`(?<![\\w])(${names.map((b) => b.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/[\s-]+/g, "[\\s-]+")).join("|")})(?![\\w])`, "gi") : null;
    const targetNames = new Set([d.target, ...(d.brands.find((b) => b.name === d.target)?.aliases || [])].map((s) => s.toLowerCase().replace(/[\s-]+/g, " ")));
    const body = answers.map((a) => {
      const text = re ? esc(a.text).replace(re, (m) => `<mark class="${targetNames.has(m.toLowerCase().replace(/[\s-]+/g, " ")) ? "" : "other"}">${m}</mark>`) : esc(a.text);
      const ment = a.mentions.map((m) => `${esc(m.brand)} <span class="muted">#${m.position} ×${m.count}</span>${a.sentiment[m.brand] ? ` <span class="sent-${a.sentiment[m.brand]}">${a.sentiment[m.brand]}</span>` : ""}`).join(" · ");
      const cites = a.citations.map((c) => `<a href="${safeUrl(c.url)}" target="_blank" rel="noopener noreferrer" title="${esc(c.title || c.url)}">${esc(c.domain)} <span class="muted">${esc(c.category || "")}</span></a>`).join("");
      const disc = (a.analysis?.discovered || []).join(", ");
      const perc = Object.entries(a.analysis?.perception || {}).map(([b, ps]) => `<div><b>${esc(b)}:</b> ${esc(ps.join("; "))}</div>`).join("");
      const u = a.usage || {};
      const usage = [u.input_tokens != null && `${u.input_tokens}/${u.output_tokens} tokens`, u.searches && `${u.searches} searches`, u.cost_usd != null && money(u.cost_usd)].filter(Boolean).join(" · ");
      return `<h3 style="margin:0 0 4px">${esc(a.provider_label)} <span class="muted">${esc(a.model || "")}${a.repeat_index ? " · repeat " + (a.repeat_index + 1) : ""} · ${a.latency_ms} ms${usage ? " · " + usage : ""}</span></h3>
        <div class="muted">${esc(a.prompt_text)}</div>
        ${a.error ? `<pre>${esc(a.error)}</pre>` : `<div class="answer-text">${text}</div>`}
        <div><b>Tracked brands:</b> ${ment || '<span class="muted">none</span>'}</div>
        ${disc ? `<div><b>Other brands named:</b> ${esc(disc)}</div>` : ""}
        ${perc ? `<div style="margin-top:4px">${perc}</div>` : ""}
        <div style="margin-top:4px"><b>Sources (${a.citations.length}):</b><div class="chips">${cites || '<span class="muted">none</span>'}</div></div>`;
    }).join("<hr style='border:0;border-top:1px solid #e6e8ef;margin:16px 0'>");
    $("#modal-body").innerHTML = body;
    $("#modal").classList.remove("hidden");
  }


  // ---- keys (write-only) --------------------------------------------------
  async function loadKeys() {
    const k = await getJSON("/api/keys");
    const missing = k.keys.filter((x) => x.needed && !x.source).length;
    $("#keys-missing").textContent = missing || "";
    $("#keys-note").textContent = k.can_edit ? `Stored in ${k.keychain ? "your OS keychain" : ".env (chmod 600)"}`
      : "Read-only here: set keys with `aivis keys set NAME`, environment variables or *_FILE secrets";
    let html = `<thead><tr><th>Key</th><th>Status</th><th>Used by</th>${k.can_edit ? "<th>Set / replace</th><th></th>" : ""}</tr></thead><tbody>`;
    for (const x of k.keys) {
      if (!x.needed && !x.source && !x.used_by.length && !k.can_edit) continue;
      const status = x.source ? `<span class="status-set">set</span> <span class="muted">(${esc(x.source)})</span>`
        : x.needed ? '<span class="status-missing">missing</span>' : '<span class="muted">not set</span>';
      html += `<tr><td><code>${esc(x.name)}</code></td><td>${status}</td><td class="muted">${esc(x.used_by.join(", ") || "-")}</td>`;
      if (k.can_edit) {
        html += `<td><form class="key-form" data-name="${esc(x.name)}" autocomplete="off"><input type="password" autocomplete="new-password" spellcheck="false" placeholder="paste key" required><button class="btn small primary">Save</button></form></td>`;
        html += `<td>${x.source === "keychain" || x.source === ".env" ? `<button class="btn small danger" data-del="${esc(x.name)}">Remove</button>` : ""}</td>`;
      }
      html += "</tr>";
    }
    $("#keys-table").innerHTML = html + "</tbody>";
    $$("#keys-table form.key-form").forEach((f) => f.addEventListener("submit", async (e) => {
      e.preventDefault();
      const input = f.querySelector("input");
      try {
        const r = await send("/api/keys", "POST", { name: f.dataset.name, value: input.value });
        input.value = ""; await loadKeys();
        if (r.warning) alert(r.warning);
      }
      catch (err) { input.value = ""; alert(err.message); }
    }));
    $$("#keys-table [data-del]").forEach((b) => b.addEventListener("click", async () => {
      if (!confirm(`Remove ${b.dataset.del}?`)) return;
      try { await send(`/api/keys/${encodeURIComponent(b.dataset.del)}`, "DELETE"); await loadKeys(); } catch (err) { alert(err.message); }
    }));
  }

  // ---- tabs ---------------------------------------------------------------
  function showTab(name) {
    state.tab = name;
    $$("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
    const noData = state.empty && name !== "keys";
    $("#empty-state").classList.toggle("hidden", !noData);
    $("#content").classList.toggle("hidden", noData);
    $$(".tab").forEach((t) => t.classList.toggle("hidden", t.dataset.tab !== name));
    if (name === "keys") loadKeys().catch(showError);
    Object.values(state.charts).forEach((c) => c.resize());
    history.replaceState(null, "", "#" + name);
  }

  // ---- run now ------------------------------------------------------------
  let poll = null;
  async function pollJob() {
    const j = await getJSON("/api/job");
    if (!j.can_run) $("#run-now-btn").classList.add("hidden");
    const bar = $("#job-bar");
    if (j.running || j.error) {
      bar.classList.remove("hidden");
      const pct = j.total ? Math.round((100 * j.done) / j.total) : 0;
      $("#job-progress").style.width = pct + "%";
      $("#job-text").textContent = j.error ? "Run failed: " + j.error : `Running… ${j.done}/${j.total || "?"} calls · ${j.log[j.log.length - 1] || ""}`;
      $("#run-now-btn").disabled = j.running;
    }
    if (!j.running && poll) {
      clearInterval(poll); poll = null; $("#run-now-btn").disabled = false;
      if (!j.error) { bar.classList.add("hidden"); state.runId = j.run_id || null; await loadRuns(); }
    }
    return j;
  }
  $("#run-now-btn").addEventListener("click", async () => {
    if (!confirm("Run all prompts on all enabled engines now? This uses your API credits.")) return;
    try { await send("/api/job", "POST", {}); } catch (e) { alert("Could not start the run: " + e.message); return; }
    $("#run-now-btn").disabled = true;
    poll = setInterval(() => pollJob().catch(console.error), 1500);
  });

  // ---- wiring -------------------------------------------------------------
  $("#run-select").addEventListener("change", (e) => { state.runId = e.target.value; loadRun().catch(showError); });
  $("#provider-select").addEventListener("change", (e) => { state.provider = e.target.value; loadRun().catch(showError); });
  $("#topic-select").addEventListener("change", (e) => { state.topic = e.target.value; loadRun().catch(showError); });
  $("#target-select").addEventListener("change", (e) => { state.target = e.target.value; loadRun().catch(showError); });
  $$("#tabs button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
  document.addEventListener("click", (e) => { const g = e.target.closest("[data-goto]"); if (g) { e.preventDefault(); showTab(g.dataset.goto); } });
  $("#modal-close").addEventListener("click", () => $("#modal").classList.add("hidden"));
  $("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") $("#modal").classList.add("hidden"); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("#modal").classList.add("hidden"); });
  function showError(e) { console.error(e); $("#run-subtitle").textContent = "Error: " + e.message; }

  window.addEventListener("hashchange", () => { const h = location.hash.slice(1); if (h !== state.tab && document.querySelector(`.tab[data-tab="${h}"]`)) showTab(h); });
  const initial = location.hash.slice(1);
  if (initial && document.querySelector(`.tab[data-tab="${initial}"]`)) showTab(initial);
  getJSON("/api/settings").then((st) => {
    state.settings = st;
    if (!st.can_run) $("#run-now-btn").classList.add("hidden");
    getJSON("/api/keys").then((k) => { const m = k.keys.filter((x) => x.needed && !x.source).length; $("#keys-missing").textContent = m || ""; }).catch(() => {});
  }).catch(console.error);
  loadRuns().catch(showError);
  pollJob().then((j) => { if (j.running) poll = setInterval(() => pollJob().catch(console.error), 1500); }).catch(console.error);
})();
