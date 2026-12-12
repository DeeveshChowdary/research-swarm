"use strict";
// Verification page. Self-contained: it listens for the same hash changes as app.js, shows its own view for
// `#verification` and `#verification/<run id>`, and builds the DOM from text nodes only.
(() => {
  const view = document.getElementById("verification-view");
  if (!view) return;
  const state = {data: null, id: null, detail: null, status: "all", group: "all", error: null, loading: false};
  const STATUS_TEXT = {verified: "Verified", rejected: "Rejected", inconclusive: "Inconclusive"};
  const EXECUTION = {mock: "Mock agents", simulated: "Simulated gateway", live: "Live execution",
    unverified: "Provider unverified", offline: "Offline checks"};

  const el = (tag, attributes = {}, ...children) => {
    const element = document.createElement(tag);
    for (const [key, value] of Object.entries(attributes)) {
      if (value !== null && value !== undefined) element.setAttribute(key, value);
    }
    element.append(...children.flat().filter((child) => child !== null && child !== undefined && child !== false));
    return element;
  };
  const badge = (status) => el("span", {class: "badge vstatus " + status}, STATUS_TEXT[status] || status);
  const shown = (value) => (typeof value === "string" ? value : JSON.stringify(value));
  const percent = (value) => (value === null || value === undefined ? "n/a" : (100 * value).toFixed(1) + "%");

  async function get(path) {
    const response = await fetch("/api/verification" + path, {headers: {Accept: "application/json"}});
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || "Request failed");
    return body;
  }

  function metric(value, label) {
    return el("div", {class: "panel metric"}, el("span", {},
      el("strong", {}, String(value)), el("span", {}, label)));
  }

  function table(headers, rows, attributes = {}) {
    return el("div", {class: "vtable-wrap"}, el("table", {class: "vtable", ...attributes},
      el("thead", {}, el("tr", {}, headers.map((header) => el("th", {scope: "col"}, header)))),
      el("tbody", {}, rows)));
  }

  function renderAggregate(data) {
    const a = data.aggregate;
    return el("div", {class: "vmetrics", "aria-label": "Verification summary"},
      metric(a.runs, "evaluations"), metric(a.status.verified, "verified"), metric(a.status.rejected, "rejected"),
      metric(a.status.inconclusive, "inconclusive"),
      metric(`${a.tests_passed} / ${a.tests_failed}`, "tests passed / failed"),
      metric(a.counterexamples, "counterexamples"), metric(a.unresolved_claims, "unresolved claims"),
      metric(a.disagreements, "supervisor disagreements"));
  }

  function renderFilters(data) {
    const groups = ["all", ...new Set(data.runs.map((run) => run.group).filter(Boolean))];
    const bar = (name, values, label) => el("div", {class: "filters", role: "group", "aria-label": label},
      values.map((value) => {
        const button = el("button", {type: "button", "data-filter": name, "data-value": value,
          "aria-pressed": String(state[name] === value)}, value === "all" ? "All" : STATUS_TEXT[value] || value);
        return button;
      }));
    return el("div", {class: "vfilters"}, bar("status", ["all", "verified", "rejected", "inconclusive"], "Filter by status"),
      groups.length > 1 ? bar("group", groups, "Filter by group") : null);
  }

  function renderRuns(data) {
    const runs = data.runs.filter((run) => (state.status === "all" || run.summary.status === state.status)
      && (state.group === "all" || run.group === state.group));
    if (!runs.length) return el("p", {class: "empty"}, data.runs.length
      ? "No evaluations match these filters."
      : "No verification runs yet. Run `research-swarm verify demo` or `research-swarm verify suite` to create some.");
    const rows = runs.map((run) => {
      const s = run.summary;
      const link = el("a", {href: "#verification/" + run.id}, run.title);
      return el("tr", {"aria-current": run.id === state.id ? "true" : null},
        el("td", {}, link, el("div", {class: "vsub mono"}, run.id)),
        el("td", {}, run.kind, el("div", {class: "vsub"}, EXECUTION[run.execution] || "Offline checks")),
        el("td", {}, badge(s.status)), el("td", {}, s.assurance),
        el("td", {class: "num"}, `${s.tests_passed} / ${s.tests_failed}`), el("td", {class: "num"}, String(s.counterexamples)),
        el("td", {}, s.evidence_quality), el("td", {}, (s.reproducibility || []).join(", ") || "not assessed"),
        el("td", {class: "num"}, String((s.unresolved_claims || []).length + (s.unresolved || []).length)),
        el("td", {class: "num"}, String((s.disagreements || []).length)));
    });
    return table(["Task", "Kind", "Status", "Assurance", "Tests pass / fail", "Counter-examples", "Evidence", "Reproducibility",
      "Unresolved", "Disagree-ments"], rows);
  }

  function renderSuite(suite) {
    if (!suite || !suite.full) return null;
    const rows = [];
    for (const [split, groups] of Object.entries(suite.full)) {
      for (const [category, m] of Object.entries(groups)) {
        rows.push(el("tr", {}, el("td", {}, split), el("td", {}, category), el("td", {class: "num"}, String(m.flawed)),
          el("td", {class: "num"}, String(m.valid)), el("td", {class: "num"}, percent(m.detection_rate)),
          el("td", {class: "num"}, String(m.false_verified)), el("td", {class: "num"}, percent(m.false_alarm_rate)),
          el("td", {class: "num"}, percent(m.exact_status_rate))));
      }
    }
    const systems = [];
    for (const [name, splits] of Object.entries(suite.systems || {})) {
      const m = (splits.all || {}).code;
      if (m) systems.push(el("tr", {}, el("td", {}, name), el("td", {class: "num"}, percent(m.detection_rate)),
        el("td", {class: "num"}, percent(m.false_alarm_rate))));
    }
    if (suite.model_approval) systems.push(el("tr", {}, el("td", {}, "model approval (approves everything)"),
      el("td", {class: "num"}, percent(suite.model_approval.detection_rate)), el("td", {class: "num"}, percent(suite.model_approval.false_alarm_rate))));
    return el("section", {class: "panel vsection"},
      el("div", {class: "section-heading"}, el("h2", {}, "Adversarial benchmark")),
      el("p", {class: "vsub"}, "Flawed units are marked verified in "
        + `${(suite.misses || []).length} case(s); valid controls are flagged in ${(suite.false_alarms || []).length}.`),
      table(["Split", "Category", "Flawed", "Valid", "Detected", "False verified", "False alarm", "Exact status"], rows),
      el("h3", {class: "vh3"}, "Code: test-generation strategies (detected = rejected)"),
      table(["System", "Detected", "False alarm"], systems));
  }

  function list(items, empty) {
    return items.length ? el("ul", {class: "vlist"}, items) : el("p", {class: "vsub"}, empty);
  }

  function renderDetail(record) {
    const decision = record.decision;
    const reports = record.reports || [record.final_report].filter(Boolean);
    const findings = reports.flatMap((report) => report.findings.map((f) => ({...f, contract: report.contract})));
    const counterexamples = reports.flatMap((report) => report.counterexamples);
    const failures = reports.flatMap((report) => report.tests.failures.slice(0, 8));
    const unresolved = reports.flatMap((report) => (report.claims || []).filter((c) => c.status !== "verified"));
    const opinions = decision.opinions || [];
    const head = el("div", {class: "section-heading"}, el("h2", {}, record.task ? record.task.title : record.id),
      badge(decision.status));
    const criteria = table(["Rule", "Criterion", "Met", "Detail"], decision.criteria.map((c) => el("tr", {},
      el("td", {}, c.rule), el("td", {}, c.description), el("td", {}, c.met ? "yes" : "no"), el("td", {}, c.detail || ""))));
    const rounds = (record.rounds || []).length ? table(["Round", "Implementation", "Status", "Counterexamples"],
      record.rounds.map((round) => el("tr", {}, el("td", {class: "num"}, String(round.round)),
        el("td", {class: "mono"}, round.proposal.implementation_sha256.slice(0, 12)), el("td", {}, badge(round.report.status)),
        el("td", {class: "num"}, String(round.report.counterexamples.length))))) : null;
    const candidates = record.candidates ? table(["Source run", "Puzzle", "Provider/model", "Attempt", "Verification"],
      record.candidates.map((candidate) => el("tr", {},
        el("td", {}, el("a", {href: "#run/" + candidate.source_run}, candidate.source_run)),
        el("td", {}, candidate.problem), el("td", {}, candidate.provider + " / " + candidate.model),
        el("td", {}, String(candidate.attempt)), el("td", {}, badge(candidate.scientific_status))))) : null;
    return el("section", {class: "panel vsection", "aria-label": "Selected verification run"}, head,
      el("p", {class: "vsub"}, EXECUTION[record.execution] || (record.group === "demo" ? "Mock agents" : "Offline checks"),
        record.run_id ? el("a", {href: "#run/" + record.run_id}, " · Open swarm run") : null),
      el("p", {class: "vsub"}, `Assurance: ${decision.assurance}. Decision ${decision.sha256.slice(0, 12)}. `
        + "Status is derived from deterministic findings and tests; model opinions are recorded and never counted."),
      (decision.reasons || []).length ? el("ul", {class: "vlist"}, decision.reasons.map((r) => el("li", {}, r))) : null,
      el("h3", {class: "vh3"}, "Acceptance criteria"), criteria,
      candidates ? el("h3", {class: "vh3"}, "Recorded candidates") : null,
      candidates ? el("p", {class: "vsub"}, "The comparison counts candidates with verified scientific evidence.") : null,
      candidates,
      candidates ? el("a", {href: "/api/verification/runs/" + record.id + "/artifact"},
        "Open verified solutions and artifact hashes") : null,
      rounds ? el("h3", {class: "vh3"}, "Revision rounds") : null, rounds,
      el("h3", {class: "vh3"}, "Findings"),
      list(findings.map((f) => el("li", {}, el("strong", {}, f.code), ` [${f.severity}, ${f.verifiability}] ${f.message}`)),
        "No findings."),
      el("h3", {class: "vh3"}, "Counterexamples"),
      list(counterexamples.slice(0, 20).map((c) => el("li", {}, el("code", {}, shown(c.input)),
        ` expected ${shown(c.expected)}, observed ${shown(c.observed)} (${c.code}${c.shrunk ? ", shrunk" : ""})`)), "None."),
      record.challenges && Object.keys(record.challenges).length ? el("h3", {class: "vh3"}, "Independent challengers") : null,
      record.challenges && Object.keys(record.challenges).length ? list(Object.entries(record.challenges).map(([id, packet]) =>
        el("li", {}, id + " · " + (packet.challenger ? packet.challenger.provider + " / " + packet.challenger.model
          + " · " + packet.cases.length + " inputs" : "No independent in-domain inputs"))), "") : null,
      failures.length ? el("h3", {class: "vh3"}, "Failed tests") : null,
      failures.length ? list(failures.map((f) => el("li", {}, el("code", {}, shown(f.input ?? f.id)), " " + (f.note || ""))), "") : null,
      el("h3", {class: "vh3"}, "Unresolved claims"),
      list(unresolved.map((c) => el("li", {}, el("strong", {}, c.id), ` ${c.status}: ${c.text || ""} (${(c.reasons || []).join(", ")})`)),
        "None."),
      el("h3", {class: "vh3"}, "Supervisor disagreements"),
      list(decision.disagreements.map((d) => el("li", {}, el("strong", {}, d.model), ` ${d.type}: ${d.rationale} `,
        el("em", {}, d.resolution))), "None."),
      opinions.length ? el("p", {class: "vsub"}, `${opinions.length} model opinion(s) recorded, 0 counted.`) : null,
      el("h3", {class: "vh3"}, "Reproducibility"),
      list(reports.map((r) => el("li", {}, `${r.contract}: ${r.reproducibility.status || "not assessed"}`
        + (r.evidence_quality ? `; evidence ${r.evidence_quality.tier}` + (r.evidence_quality.missing.length ? `, missing ${r.evidence_quality.missing.join(", ")}` : "") : ""))), ""),
      el("p", {class: "vsub"}, "Replay ", el("code", {}, record.source_runs
        ? `research-swarm algorithm-evidence ${record.source_runs.join(" ")}` : record.run_id
        ? `research-swarm replay ${record.run_id}` : `research-swarm verify replay ${record.id}`)));
  }

  function render() {
    view.replaceChildren();
    view.append(el("section", {class: "page-heading"}, el("div", {},
      el("h1", {}, "Verification"),
      el("p", {}, "Deterministic checks of code, mathematics, statistics, benchmarks, claims and references. "
        + "Nothing is verified because a model said so."))));
    if (state.error) view.append(el("div", {class: "notice error", role: "alert"}, state.error));
    if (!state.data) {
      view.append(el("p", {class: "empty"}, state.loading ? "Loading verification results…" : ""));
      return;
    }
    view.append(renderAggregate(state.data), el("section", {class: "panel vsection"},
      el("div", {class: "section-heading"}, el("h2", {}, "Evaluations"), el("span", {class: "count"}, String(state.data.runs.length))),
      renderFilters(state.data), renderRuns(state.data)));
    if (state.detail) view.append(renderDetail(state.detail));
    const suite = renderSuite(state.data.suite);
    if (suite) view.append(suite);
  }

  async function load() {
    state.loading = true;
    state.error = null;
    render();
    try {
      state.data = await get("");
      state.detail = state.id ? await get("/runs/" + encodeURIComponent(state.id)) : null;
    } catch (error) {
      state.error = error.message;
      state.detail = null;
    }
    state.loading = false;
    render();
  }

  function route() {
    const match = location.hash.match(/^#verification(?:\/([a-z0-9][a-z0-9_.-]{0,80}))?$/);
    const active = Boolean(match);
    view.hidden = !active;
    const link = document.getElementById("verification-link");
    if (link) {
      if (active) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
    if (!active) return;
    for (const id of ["runs-view", "pool-view"]) {
      const section = document.getElementById(id);
      if (section) section.hidden = true;
    }
    for (const id of ["runs-link", "pool-link"]) {
      const link = document.getElementById(id);
      if (link) link.removeAttribute("aria-current");
    }
    const crumb = document.getElementById("breadcrumb");
    if (crumb) crumb.textContent = "Verification";
    state.id = match[1] || null;
    load();
  }

  view.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-filter]");
    if (!button) return;
    state[button.dataset.filter] = button.dataset.value;
    render();
  });
  window.addEventListener("hashchange", route);
  route();
})();
