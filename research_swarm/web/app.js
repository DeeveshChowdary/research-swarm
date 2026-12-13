"use strict";

const $ = (id) => document.getElementById(id);
const EXAMPLE = "Compare retrieval strategies for a small, frequently updated document collection.";
const TABS = [["swarm", "Swarm"], ["attempts", "Attempts"], ["artifacts", "Artifacts"],
  ["logs", "Logs"], ["verification", "Verification"]];
const LABELS = {
  demo: "Demo", live: "Live", simulated: "Simulated", unverified: "Provider unverified",
  mixed: "Mixed", native: "Real", omniroute: "OmniRoute", freellmapi: "FreeLLMAPI", aihorde: "AI Horde",
  historical_local: "Historical local inference",
  mock: "Mock", succeeded: "Completed", passed: "Passed", pending: "Pending", running: "Running",
  blocked: "Waiting", failed: "Failed", unavailable: "Unavailable", interrupted: "Interrupted",
};
const store = {
  page: "runs", id: null, tab: "swarm", filter: "all", runs: [], run: null, pool: null,
  cursor: 0, events: [], artifact: null, file: null, focusTask: null, epoch: 0,
  started: false, saving: false, catalog: null, draft: null, detailKey: "", historyKey: "",
};

function node(tag, attributes = {}, ...children) {
  const element = document.createElement(tag);
  for (const [key, value] of Object.entries(attributes)) {
    if (value !== null && value !== undefined) element.setAttribute(key, value);
  }
  element.append(...children.flat().filter((item) => item !== null && item !== undefined));
  return element;
}

function badge(kind, text = LABELS[kind] || kind, dot = false) {
  return node("span", {class: "badge " + kind + (dot ? " with-dot" : "")}, text);
}

function button(label, action, kind = "neutral", options = {}) {
  const element = node("button", {class: "button button-" + kind, type: "button", "data-action": action}, label);
  element.disabled = Boolean(options.disabled);
  return element;
}

function timeText(unix, full = false) {
  const date = new Date(unix * 1000);
  return full ? date.toLocaleString([], {dateStyle: "medium", timeStyle: "short"})
    : date.toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", second: "2-digit"});
}

function heading(text, ...end) {
  return node("div", {class: "section-heading"}, node("h2", {}, text), end);
}

function notice(text, kind = "", role = "status") {
  return node("p", {class: "notice " + kind, role}, text);
}

function empty(text, wide = false) {
  return node("p", {class: "empty" + (wide ? " large" : "")}, text);
}

function fail(element, message = "") {
  element.textContent = message;
  element.hidden = !message;
}

function announce(message) {
  $("announcement").textContent = message;
}

async function api(path, method = "GET", body) {
  const options = {method, cache: "no-store"};
  if (body !== undefined) {
    options.headers = {"Content-Type": "application/json"};
    options.body = JSON.stringify(body);
  }
  const response = await fetch("/api" + path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "The local server could not complete the request.");
  return data;
}

function active(run) {
  return run.status === "running" || ["execute", "resume"].includes(run.operation);
}

function resetRun(id) {
  Object.assign(store, {id, run: null, cursor: 0, events: [], artifact: null, file: null,
    focusTask: null, detailKey: ""});
}

function changeRoute() {
  const route = location.hash;
  if (route === "#main") return;
  store.epoch += 1;
  store.page = route === "#pool" ? "pool" : /^#verification(?:\/|$)/.test(route) ? "verification"
    : /^#campaigns(?:\/|$)/.test(route) ? "campaigns" : "runs";
  const match = route.match(/^#run\/([0-9a-f]{16})$/);
  if (store.page === "runs" && match && match[1] !== store.id) {
    resetRun(match[1]);
    store.tab = "swarm";
  } else if (store.page === "runs" && !match && !store.run) {
    resetRun(null);
  }
  $("runs-view").hidden = store.page !== "runs";
  $("pool-view").hidden = store.page !== "pool";
  $("campaigns-view").hidden = store.page !== "campaigns";
  $("breadcrumb").textContent = {pool: "Model pool", runs: "Research runs", verification: "Verification",
    campaigns: "Research campaigns"}[store.page];
  for (const name of ["runs", "pool", "campaigns"]) {
    if (name === store.page) $(name + "-link").setAttribute("aria-current", "page");
    else $(name + "-link").removeAttribute("aria-current");
  }
  fail($("page-error"));
  if (store.page === "pool") loadPool();
  else if (store.page === "runs") {
    renderHistory();
    renderDetail();
  }
}

function renderHistory() {
  const key = JSON.stringify([store.runs, store.id, store.filter]);
  if (key === store.historyKey) return;
  store.historyKey = key;
  const ongoing = store.runs.filter(active).length;
  const values = [
    [ongoing, "Active runs", "⌁"],
    [store.runs.filter((item) => item.status === "succeeded").length, "Completed runs", "▤"],
    [store.runs.filter((item) => item.verified && item.status === "succeeded").length, "Verified results", "✓"],
  ];
  $("metrics").replaceChildren(...values.map(([number, label, symbol]) =>
    node("div", {class: "panel metric"}, node("span", {class: "metric-icon", "aria-hidden": "true"}, symbol),
      node("div", {}, node("strong", {}, String(number)), node("span", {}, label)))));
  $("run-count").textContent = String(store.runs.length);
  const items = store.runs.filter((run) => store.filter === "all" || active(run) === (store.filter === "active"));
  const list = $("run-list");
  const position = [list.scrollLeft, list.scrollTop];
  list.replaceChildren(...(items.length ? items.map((run) =>
    node("a", {href: "#run/" + run.id, class: "run-entry", "aria-current": run.id === store.id ? "true" : null},
      node("span", {class: "row"}, badge(run.execution === "mock" ? "demo" : run.execution || "unverified"),
        run.mode === "mixed" ? badge("mixed") : null, badge(run.status, undefined, true)),
      node("strong", {}, run.objective), node("time", {}, timeText(run.created, true))))
    : [empty(store.filter === "all" ? "Your runs will appear here." : "No runs match this filter.")]));
  [list.scrollLeft, list.scrollTop] = position;
}

function metaPhase(run) {
  if (run.status === "succeeded") return 4;
  if (run.verification?.passed) return 3;
  if (run.verification || run.stages.some((stage) => stage === "verification" || stage.startsWith("verify-round:"))) return 2;
  if (run.plan) return 1;
  return 0;
}

function stageRail(run) {
  const phase = metaPhase(run);
  const rail = node("div", {class: "stage-rail", "aria-label": "Execution stages"});
  ["Planning", "Execution", "Verification", "Publication"].forEach((name, index) => {
    if (index) rail.append(node("span", {"aria-hidden": "true"}, "›"));
    const state = index < phase ? "done" : index === phase ? "current" : "";
    rail.append(node("strong", {class: state, "aria-current": state === "current" ? "step" : null}, name));
  });
  return rail;
}

function renderDetail(force = false) {
  const run = store.run;
  const key = JSON.stringify([run, store.tab, store.file, store.artifact, store.focusTask, store.cursor, store.saving]);
  if (!force && key === store.detailKey) return;
  store.detailKey = key;
  if (!run) {
    $("detail-head").replaceChildren();
    $("detail-tabs").replaceChildren();
    $("detail-body").replaceChildren(empty(store.id ? "Loading this run…" : "Start a run to see its agents and results.", true));
    return;
  }
  const isMoving = active(run) || Boolean(run.operation) || store.saving;
  const resume = run.status === "succeeded" || run.inference_mode === "historical_local"
    ? null : button("Resume run", "resume", "neutral", {disabled: isMoving});
  const head = node("div", {class: "run-header"},
    node("div", {class: "row"}, badge(run.execution === "mock" ? "demo" : run.execution || "unverified",
      run.execution === "mock" ? "Demo · Mock agents" : undefined), run.mode === "mixed" ? badge("mixed") : null,
      badge(run.status, undefined, true), badge("neutral", run.inference_mode),
      run.supervisor_usage === "included_subscription" ? badge("neutral", "Included supervisor allowance") : null,
      node("span", {class: "mono subtle run-id"}, run.id)),
    node("div", {class: "run-heading"}, node("h2", {}, run.objective), resume),
    stageRail(run));
  $("detail-head").replaceChildren(head);
  $("detail-tabs").replaceChildren(node("div", {class: "tabbar", role: "tablist", "aria-label": "Run details"},
    TABS.map(([key, name]) =>
      node("button", {id: "tab-" + key, type: "button", role: "tab", "aria-selected": String(key === store.tab),
        "aria-controls": "run-panel", "data-tab": key, tabindex: key === store.tab ? "0" : "-1"}, name))));
  const retained = $("detail-body").querySelector(".event-feed, .swarm-board");
  const panel = node("div", {class: "detail-content", role: "tabpanel", id: "run-panel",
    "aria-labelledby": "tab-" + store.tab, tabindex: "0"});
  if (run.error) panel.append(notice(run.error, "error"));
  if (run.metrics?.calls) {
    const {calls, failed_calls, reported_tokens, retries, elapsed_seconds, peak_verified_api_concurrency, providers, models} = run.metrics;
    const completed = run.verified ? run.tasks.filter((task) => task.status === "passed").length : 0;
    const duration = elapsed_seconds !== null ? " · " + elapsed_seconds + " s" : "";
    const throughput = completed && elapsed_seconds > 0
      ? " · " + (60 * completed / elapsed_seconds).toFixed(1) + " verified tasks/min" : "";
    panel.append(node("p", {class: "subtle"}, calls + " API calls · " + failed_calls + " failed calls · " +
      retries + " retries/revisions · " + reported_tokens + " reported tokens" + duration + throughput));
    if (peak_verified_api_concurrency) {
      panel.append(node("p", {class: "subtle"}, peak_verified_api_concurrency + " peak overlapping verified API calls · " +
        providers.length + " providers · " + models.length + " models"));
    }
  }
  if (run.operation_error && run.operation_error.error !== run.error && run.operation_error.action !== "replay") {
    panel.append(notice(run.operation_error.error, "error"));
  }
  const views = {swarm: swarmView, attempts: attemptsView, artifacts: artifactsView, logs: logsView, verification: verificationView};
  panel.append(views[store.tab](run));
  $("detail-body").replaceChildren(panel);
  const scroll = panel.querySelector(".event-feed, .swarm-board");
  if (retained && scroll && retained.className === scroll.className) {
    scroll.scrollTop = retained.scrollTop;
    scroll.scrollLeft = retained.scrollLeft;
  }
}

function agentsById(run) {
  return new Map(run.agents.map((agent) => [agent.id, agent]));
}

function agentName(agent) {
  if (!agent) return "Unknown agent";
  if (agent.role === "worker" && agent.kind !== "mock") return agent.model || agent.name;
  return agent.name;
}

function taskNode(task, agents) {
  const attempt = task.attempts.at(-1);
  const agent = agents.get(attempt?.agent);
  const name = task.id.replaceAll("-", " ");
  return node("button", {class: "task-node " + task.status, type: "button", "data-task": task.id},
    node("strong", {}, name), badge(task.status, undefined, true),
    attempt ? node("span", {class: "node-agent"},
      agentName(agent) + " · " + (LABELS[agent?.kind] || "Unknown") + (attempt.number > 1 ? " · Retry " + (attempt.number - 1) : "")) : null,
    task.depends_on.length ? node("span", {class: "sr-only"}, " Depends on " + task.depends_on.join(", ")) : null);
}

function drawEdges(layout, canvas, tasks, positions) {
  if (!layout.isConnected) return;
  const bounds = layout.getBoundingClientRect();
  const scale = devicePixelRatio || 1;
  canvas.width = Math.round(bounds.width * scale);
  canvas.height = Math.round(bounds.height * scale);
  const context = canvas.getContext("2d");
  context.scale(scale, scale);
  for (const task of tasks) {
    const to = positions.get(task.id).getBoundingClientRect();
    for (const source of task.depends_on) {
      const from = positions.get(source).getBoundingClientRect();
      const x1 = from.right - bounds.left, y1 = from.top + from.height / 2 - bounds.top;
      const x2 = to.left - bounds.left, y2 = to.top + to.height / 2 - bounds.top;
      const middle = (x1 + x2) / 2;
      context.strokeStyle = task.status === "running" ? "#6653d8" : "#8d9abd";
      context.fillStyle = context.strokeStyle;
      context.lineWidth = 1.4;
      context.setLineDash(task.status === "blocked" ? [4, 3] : []);
      context.beginPath();
      context.moveTo(x1, y1);
      context.bezierCurveTo(middle, y1, middle, y2, x2 - 3, y2);
      context.stroke();
      context.beginPath();
      context.moveTo(x2 - 1, y2);
      context.lineTo(x2 - 7, y2 - 3.5);
      context.lineTo(x2 - 7, y2 + 3.5);
      context.fill();
    }
  }
}

let graphObserver;
function graph(run, agents) {
  const tasks = new Map(run.tasks.map((task) => [task.id, task]));
  const depths = new Map();
  function depth(id) {
    if (!depths.has(id)) depths.set(id, Math.max(0, ...tasks.get(id).depends_on.map((parent) => 1 + depth(parent))));
    return depths.get(id);
  }
  const positions = new Map();
  const columns = new Map();
  for (const task of run.tasks) {
    const column = depth(task.id);
    if (!columns.has(column)) columns.set(column, node("div", {class: "graph-column"}));
    const card = taskNode(task, agents);
    positions.set(task.id, card);
    columns.get(column).append(card);
  }
  const canvas = node("canvas", {class: "graph-lines", "aria-hidden": "true"});
  const layout = node("div", {class: "graph-layout"}, canvas,
    [...columns].sort(([a], [b]) => a - b).map(([, element]) => element));
  const wrapper = node("div", {class: "swarm-board", "aria-label": "Task dependency graph"}, layout);
  graphObserver?.disconnect();
  graphObserver = new ResizeObserver(() => drawEdges(layout, canvas, run.tasks, positions));
  graphObserver.observe(layout);
  return wrapper;
}

function swarmView(run) {
  const agents = agentsById(run);
  const jobs = new Map();
  for (const task of run.tasks) {
    const latest = task.attempts.at(-1);
    if (task.status === "running" && latest) {
      const assignments = jobs.get(latest.agent) || [];
      assignments.push(task.id);
      jobs.set(latest.agent, assignments);
    }
  }
  for (const stage of run.stages) {
    const [phase, label] = stage.split(":");
    if (agents.has(label)) jobs.set(label, [phase === "plan" || phase === "plan-revision" ? "Planning" : "Reviewing"]);
  }
  const chips = run.agents.map((agent) =>
    node("div", {class: "agent-chip" + (jobs.has(agent.id) ? " active" : "")},
      node("strong", {}, agentName(agent)), badge(agent.kind),
      agent.simulation ? badge("simulated") : null,
      agent.kind === "native" && agent.model ? node("span", {}, agent.model) : null,
      jobs.has(agent.id) ? node("em", {}, " · " + jobs.get(agent.id).join(", ")) : null));
  const count = run.tasks.reduce((sum, item) => sum + item.depends_on.length, 0);
  return node("div", {},
    heading("Swarm activity", jobs.size ? badge("running", jobs.size + " active", true) : null),
    run.tasks.length ? graph(run, agents) : node("div", {class: "swarm-board placeholder-board"},
      node("div", {class: "board-empty"}, node("strong", {}, active(run) ? "Waiting for the task plan" : "No task plan yet"),
        "Assignments will appear here after supervisor planning.")),
    run.tasks.length ? node("p", {class: "graph-summary"},
      run.tasks.length + " tasks · " + count + (count === 1 ? " dependency" : " dependencies")) : null,
    node("div", {class: "section-heading agent-heading"}, node("h3", {}, "Run agents")),
    node("div", {class: "agent-chips"}, chips));
}

function attemptsView(run) {
  const agents = agentsById(run);
  if (!run.tasks.length) return empty("Attempts appear after tasks have been assigned.");
  return node("div", {class: "stack"}, run.tasks.map((task) => {
    const items = task.attempts.map((attempt) => {
      const agent = agents.get(attempt.agent);
      const attemptStatus = run.status === "interrupted" && attempt.status === "running" ? "interrupted" : attempt.status;
      return node("div", {class: "attempt-row"},
        node("span", {}, "Attempt " + attempt.number), badge(attemptStatus),
        node("span", {class: "row"}, node("strong", {}, agentName(agent)), agent ? badge(agent.kind) : null),
        node("span", {class: "attempt-meta"}, timeText(attempt.updated, true),
          attempt.identity ? " · " + [attempt.identity.gateway, attempt.identity.provider, attempt.identity.model]
            .filter(Boolean).join(" / ") : ""),
        attempt.error ? node("span", {class: "attempt-message"}, attempt.error) : null);
    });
    return node("article", {class: "record" + (task.id === store.focusTask ? " highlight" : ""), id: "attempts-" + task.id},
      node("div", {class: "section-heading"}, node("strong", {}, task.id), badge(task.status)),
      node("p", {}, task.instruction),
      node("div", {class: "row deps"}, node("span", {class: "subtle"}, "Dependencies"),
        task.depends_on.length ? task.depends_on.map((dep) => badge("neutral", dep)) : node("span", {class: "subtle"}, "None")),
      items.length ? node("div", {class: "attempts-list"}, items) : node("p", {}, "No attempts yet."));
  }));
}

function inlineMarkup(text) {
  const pattern = /(\*\*[^*]+\*\*|\x60[^\x60]+\x60|\[[^\]]+\]\(https?:\/\/[^)\s]+\))/g;
  return text.split(pattern).map((segment) => {
    if (/^\*\*[^*]+\*\*$/.test(segment)) return node("strong", {}, segment.slice(2, -2));
    if (/^\x60[^\x60]+\x60$/.test(segment)) return node("code", {}, segment.slice(1, -1));
    const link = segment.match(/^\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)$/);
    if (link) return node("a", {href: link[2], target: "_blank", rel: "noopener noreferrer"}, link[1]);
    return segment;
  });
}

function markdown(text) {
  const body = node("div", {class: "markdown"});
  let list = null;
  let code = null;
  for (const line of text.split("\n")) {
    if (line.startsWith(String.fromCharCode(96).repeat(3))) {
      if (code) {
        body.append(node("pre", {}, code.join("\n")));
        code = null;
      } else code = [];
      list = null;
      continue;
    }
    if (code) {
      code.push(line);
      continue;
    }
    if (line.startsWith("- ")) {
      if (!list) {
        list = node("ul");
        body.append(list);
      }
      list.append(node("li", {}, inlineMarkup(line.slice(2))));
      continue;
    }
    list = null;
    const heading = line.match(/^(#{1,6}) (.+)$/);
    if (heading) body.append(node(heading[1].length === 1 ? "h2" : "h3", {}, inlineMarkup(heading[2])));
    else if (line.startsWith("> ")) body.append(node("blockquote", {}, inlineMarkup(line.slice(2))));
    else if (line.trim()) body.append(node("p", {}, inlineMarkup(line)));
  }
  if (code) body.append(node("pre", {}, code.join("\n")));
  return body;
}

function artifactsView(run) {
  const literature = run.literature_snapshot ? node("a", {href: "/api/runs/" + run.id + "/literature",
    target: "_blank", rel: "noopener"}, "Open retrieved literature snapshot") : null;
  if (!run.artifacts.length) return node("div", {}, literature, empty("Verified artifacts appear after publication."));
  const file = store.file;
  const artifact = store.artifact;
  return node("div", {},
    literature,
    run.discovery_report ? node("div", {class: "row"},
      node("a", {class: "button button-primary", href: "/api/runs/" + run.id + "/discovery",
        target: "_blank", rel: "noopener"}, "Open cited opportunity report"),
      node("a", {href: "/api/runs/" + run.id + "/discovery?download=1"}, "Download Markdown")) : null,
    node("div", {class: "file-list", role: "group", "aria-label": "Published files"},
      run.artifacts.map(({name}) => node("button", {type: "button", "data-file": name,
        "aria-pressed": String(name === file)}, name))),
    artifact?.error ? notice(artifact.error, "error") : null,
    artifact?.content !== undefined
      ? node("article", {class: "artifact-preview"},
        node("div", {class: "section-heading preview-head"}, node("strong", {class: "mono"}, artifact.name),
          node("a", {class: "button button-neutral",
            href: "/api/runs/" + run.id + "/artifact?download=1&name=" + encodeURIComponent(artifact.name)}, "Download")),
        artifact.name.endsWith(".md") ? markdown(artifact.content) : node("pre", {}, artifact.content))
      : artifact?.error ? null : empty("Loading verified artifact…"));
}

async function openArtifact(name) {
  const runId = store.id;
  store.file = name;
  store.artifact = null;
  renderDetail();
  try {
    const artifact = await api("/runs/" + runId + "/artifact?name=" + encodeURIComponent(name));
    if (store.id === runId && store.file === name) store.artifact = artifact;
  } catch (error) {
    if (store.id === runId && store.file === name) store.artifact = {error: error.message};
  }
  renderDetail();
}

function describeEvent(event) {
  const phase = (event.name || "").replaceAll(":", " / ").replaceAll("-", " ");
  switch (event.event) {
    case "run_created": return "Run queued";
    case "run_running": return "Run started";
    case "run_succeeded": return "Run completed";
    case "stage_started": return "Started " + phase;
    case "stage_failed": return "Stage failed · " + phase;
    case "checkpoint_saved": return "Checkpoint saved · " + phase;
    case "attempt_started": return event.agent + " assigned to " + event.task + " · attempt " + event.attempt;
    case "attempt_passed": return event.task + " · attempt " + event.attempt + " passed";
    case "attempt_unavailable": return event.task + " · attempt " + event.attempt + " unavailable";
    case "check_started": return "Checking " + event.check + " · " + event.phase;
    case "check_finished": return event.check + (event.passed ? " passed" : " failed") + " · " + event.phase;
    case "tool_completed": return event.tool + (event.passed ? " completed" : " failed") + " · " + event.task;
    case "gateway_call": return event.provider + " / " + event.model + " via " + event.gateway + " · " + event.status;
    case "worker_failover": return "Worker failover · " + event.from_agent + " → " + event.to_agent;
    case "supervisor_disagreement": return "Supervisor disagreement · " + event.stage;
    case "supervisor_agreement": return "Supervisor agreement · " + event.stage;
    case "artifacts_published": return "Verified artifacts published";
    case "replay_passed": return "Replay reproduced the result";
    default: return event.event.replaceAll("_", " ") + (event.task ? " · " + event.task : "");
  }
}

function logsView(run) {
  if (!store.events.length) return empty("Run events will appear here.");
  const agents = agentsById(run);
  const attempts = new Map(run.tasks.flatMap((task) => task.attempts.map(
    (attempt) => [task.id + ":" + attempt.number, attempt.agent])));
  function eventAgent(event) {
    return agents.get(event.agent || event.name?.split(":")[1] || attempts.get(event.task + ":" + event.attempt));
  }
  return node("div", {class: "event-feed", "aria-label": "Run event log"},
    [...store.events].reverse().map((event) => {
      const agent = eventAgent(event);
      return node("details", {open: store.openEvents?.has(event.seq) ? "" : null, "data-seq": event.seq},
        node("summary", {}, node("time", {}, timeText(event.time)),
          node("span", {class: "row" + (event.error || event.passed === false ? " event-error" : "")},
            describeEvent(event), event.error ? " · " + event.error : "", agent ? badge(agent.kind) : null)),
        node("pre", {}, JSON.stringify(event, null, 2)));
    }));
}

function verificationView(run) {
  const receipt = run.verification;
  const evidence = run.scientific_verification;
  if (!receipt) return empty("Verification starts after the worker outputs are ready.");
  const replaying = run.operation === "replay" || store.saving;
  return node("div", {},
    evidence ? node("p", {class: "notice"},
      "Evidence decision · " + evidence.status + " · " +
        (evidence.scope === "operator-checks" ? "Operator checks only. Research claims remain unverified." : "Declared scientific contracts."),
      evidence.assurance && evidence.assurance !== "none" ?
        " " + evidence.tests_passed.toLocaleString() + " checks passed · " + evidence.assurance + " assurance." : null,
      " ", node("a", {href: "#verification/" + evidence.id}, "View evidence and counterexamples")) :
      node("p", {class: "notice"}, "Historical operator check receipt. Scientific evidence was not assessed."),
    node("div", {class: "section-heading replay-row"}, node("h2", {}, "Verification result"),
      run.status === "succeeded" ? button(replaying ? "Replaying…" : "Replay checks", "replay", "neutral",
        {disabled: replaying}) : null),
    node("div", {class: "row"}, badge(receipt.passed ? "passed" : "failed"),
      node("span", {class: "subtle"}, receipt.verifier)),
    node("code", {class: "hash"}, "SHA-256 " + receipt.result_sha256),
    run.last_replay && !replaying
      ? notice(run.last_replay.passed ? "Replay reproduced the result hash." : run.last_replay.error,
        run.last_replay.passed ? "success" : "error") : null,
    run.operation_error?.action === "replay" && !run.last_replay ? notice(run.operation_error.error, "error") : null,
    node("div", {class: "stack"}, receipt.checks.map((check) =>
      node("article", {class: "record"},
        node("div", {class: "section-heading"}, node("div", {class: "row"}, node("strong", {}, check.id),
          badge("neutral", check.kind)), badge(check.passed ? "passed" : "failed")),
        check.stdout ? node("pre", {}, check.stdout) : null,
        check.errors.map((error) => node("p", {}, error))))),
    node("div", {class: "section-heading agent-heading"}, node("h3", {}, "Supervisor reviews")),
    node("div", {class: "stack"}, run.agents.filter((agent) => agent.role === "supervisor").map((agent) => {
      const review = run.reviews[agent.id];
      return node("article", {class: "record"},
        node("div", {class: "section-heading"},
          node("div", {class: "row"}, node("strong", {}, agent.name), badge(agent.kind)),
          badge(review ? review.approve ? "passed" : "failed" : "pending",
            review ? review.approve ? "Approved" : "Rejected" : "Pending")),
        review ? node("p", {}, review.reason) : null);
    })));
}

function modelStatus() {
  const pool = store.pool;
  $("live-option").disabled = !pool?.live_ready;
  $("hosted-option").disabled = !pool?.hosted_ready;
  if ([$("live-option"), $("hosted-option")].some((input) => input.disabled && input.checked)) {
    $("objective-form").elements.mode.value = "demo";
    $("approve-cost").checked = false;
  }
  updateForm();
}

async function loadPool() {
  try {
    [store.pool, store.onboarding] = await Promise.all([api("/pool"), api("/onboarding")]);
    modelStatus();
    if (store.page === "pool") {
      renderPool();
      if (onboardingBusy(store.onboarding)) watchHostedTrial();
    }
  } catch (error) {
    fail($("page-error"), error.message);
  }
}

function onboardingSection() {
  const data = store.onboarding;
  if (!data) return null;
  const {capacity, providers: observed} = data.managed;
  const codingCapacity = data.managed.algorithm_capacity;
  const liveTrial = data.trial;
  const codingTrial = data.algorithm_experiment || {};
  const readyPublic = Object.values(observed).flatMap((provider) =>
    provider.routes.filter((route) => route.status === "ready" && route.capabilities.includes("math")));
  function providerRow(row) {
    const snapshot = observed[row.id];
    const scanning = data.scanning.includes(row.id);
    const connected = data.connected_keys.includes(row.id);
    const label = scanning ? "Checking" : snapshot?.ready ? snapshot.ready + " ready routes"
      : snapshot?.connected ? "Connected · no ready routes" : snapshot?.connected === false ? "Connection failed"
        : row.action === "connect" ? "Key needed" : row.action === "keyless" ? "Not yet checked" : row.integration;
    const keyForm = row.action === "connect" ? node("form",
      {class: "provider-key-form stack", "data-provider": row.id, method: "post"},
      node("label", {class: "field"}, row.credential, node("input", {
        name: "credential", type: "password", autocomplete: "off", maxlength: 4096, required: "",
      })),
      row.account ? node("label", {class: "field"}, "Account ID",
        node("input", {name: "account", autocomplete: "off", required: "", maxlength: 32})) : null,
      node("label", {class: "approval"}, node("input", {name: "confirm_free", type: "checkbox", required: ""}),
        "This key has no paid billing or overages."),
      node("div", {class: "row"}, node("button", {class: "button button-neutral", type: "submit",
        disabled: scanning ? "" : null}, connected ? "Replace key" : "Connect and benchmark"),
        connected ? node("button", {class: "button button-neutral", type: "button", "data-action": "disconnect-provider",
          "data-provider": row.id, disabled: scanning ? "" : null}, "Disconnect") : null)) : null;
    return node("article", {class: "provider-card"}, node("strong", {}, row.name),
      node("div", {class: "row"}, badge("neutral", row.tier), badge(snapshot?.ready ? "ready" : "neutral", label)),
      node("p", {}, "Billing · " + row.billing),
      node("p", {}, "Allowance · " + row.quota),
      node("p", {}, "Models · " + row.models),
      node("p", {}, "Integration · " + row.integration),
      row.action !== "keyless" && row.action !== "connect" ? node("p", {}, "Credentials · " + row.credential) : null,
      row.signup ? node("a", {href: row.signup, target: "_blank", rel: "noopener noreferrer"}, row.action === "keyless"
        ? "Provider API information" : "Signup / API keys") : null,
      row.source ? node("a", {href: row.source, target: "_blank", rel: "noopener noreferrer"}, "Free-tier terms") : null,
      snapshot?.error ? notice(snapshot.error, "error") : null,
      snapshot?.diagnostic ? node("p", {class: "subtle"},
        "Provider excluded from scheduling · " + snapshot.diagnostic.stage + " · " +
        snapshot.diagnostic.category.replaceAll("_", " ")) : null,
      snapshot?.routes.length ? node("details", {class: "record"},
        node("summary", {}, snapshot.routes.length + " discovered routes"),
        snapshot.routes.map((route) => node("div", {class: "model-entry"},
          node("div", {class: "row"}, node("code", {}, route.model), badge(route.status),
            route.capabilities.length ? node("span", {class: "subtle"}, route.capabilities.join(", ")) : null),
          route.benchmark ? Object.values(route.benchmark.errors).map((error) => node("p", {}, error)) : null,
          route.algorithm_benchmark ? node("div", {class: "row"},
            badge(route.algorithm_status || "unverified",
              "Coding route · " + (route.algorithm_status || "unverified").replaceAll("-", " ")),
            Object.entries(route.algorithm_benchmark.checks).map(([name, passed]) =>
              badge(passed ? "passed" : "failed", name.replaceAll("_", " ") + (passed ? " passed" : " unverified")))) : null,
          route.algorithm_benchmark ? Object.values(route.algorithm_benchmark.errors).map((error) => node("p", {}, error)) : null))) : null,
      keyForm);
  }
  const accountRows = data.providers.filter((row) => row.action === "connect" || row.action === "register");
  const pending = data.providers.filter((row) => row.action !== "keyless" && !accountRows.includes(row));
  return node("section", {class: "panel pool-section"},
    heading("Provider onboarding", badge("neutral", data.inference_mode)),
    node("p", {}, capacity.verified_models + " verified models · " + capacity.distinct_models + " available now · " +
      capacity.available_worker_slots + " available concurrent worker slots"),
    Object.keys(data.managed.models).length ? node("details", {class: "record"},
      node("summary", {}, "Verified models and independent routes"),
      Object.entries(data.managed.models).map(([model, routes]) => node("div", {class: "model-entry"},
        node("code", {}, model), node("p", {}, routes.map((route) => route.provider + " via " + route.gateway).join(" · "))))) : null,
    node("div", {class: "row"}, button("Check keyless connections", "check-keyless"),
      node("label", {}, "Trial worker limit ",
        node("select", {id: "trial-limit", "aria-label": "Trial worker limit"},
          data.limits.map((limit) => node("option", {value: limit}, String(limit))))),
      button("Run hosted math trial", "hosted-trial", "primary",
        {disabled: liveTrial.state === "benchmarking" || readyPublic.length < 2})),
    liveTrial.state === "queued" ? node("a", {href: "#run/" + liveTrial.id}, "Open hosted trial") : null,
    liveTrial.error ? notice(liveTrial.error, "error") : null,
    data.algorithm_experiment ? node("div", {class: "row"},
      button("Benchmark coding and tools", "algorithm-benchmark", "neutral", {disabled: codingTrial.state === "benchmarking"}),
      button("Run algorithm experiment", "algorithm-trial", "primary", {disabled: codingTrial.state === "benchmarking"})) : null,
    codingCapacity ? node("p", {class: "subtle"}, codingCapacity.distinct_models + " coding models available · " +
      codingCapacity.available_worker_slots + " coding worker slots now") : null,
    codingTrial.state === "benchmarking" ? notice("Checking reachable coding and tool routes…") : null,
    codingTrial.state === "queued" ? node("a", {href: "#run/" + codingTrial.id}, "Open algorithm experiment") : null,
    codingTrial.error ? notice(codingTrial.error, "error") : null,
    data.discovery_experiment ? node("div", {class: "row"},
      button("Run research discovery acceptance", "discovery", "primary",
        {disabled: data.discovery_experiment.state === "retrieving"}),
      data.discovery_experiment.state === "retrieving" ? notice("Retrieving published literature…") : null,
      data.discovery_experiment.state === "queued" ?
        node("a", {href: "#run/" + data.discovery_experiment.id}, "Open research discovery run") : null,
      data.discovery_experiment.error ? notice(data.discovery_experiment.error, "error") : null) : null,
    node("div", {class: "provider-grid"}, data.providers.filter((row) => row.action === "keyless").map(providerRow)),
    heading("Accounts and API keys"),
    node("p", {}, data.credential_storage === "keychain" ? "Provider keys are saved in the macOS login Keychain." :
      "Provider keys are kept in this dashboard session."),
    data.credential_storage_error ? notice(data.credential_storage_error, "error") : null,
    node("div", {class: "provider-grid"}, accountRows.map(providerRow)),
    Object.keys(data.gateways).length ? heading("Existing gateway tokens") : null,
    Object.entries(data.gateways).map(([name, gateway]) => node("form",
      {class: "row credential-form", "data-gateway": name, method: "post"},
      node("label", {class: "field"}, name + " gateway token",
        node("input", {name: "credential", type: "password", autocomplete: "off", maxlength: 4096,
          placeholder: gateway.credential_present ? "Token present" : "Paste gateway token"})),
      node("button", {class: "button button-neutral", type: "submit"}, "Set session token"))),
    node("details", {class: "record"}, node("summary", {}, "Other offers and onboarding blockers"),
      node("div", {class: "provider-grid"}, pending.map(providerRow))),
    node("a", {href: "/api/onboarding/audit", download: "provider-audit.json"}, "Download the complete upstream audit"));
}

function updateForm() {
  const mode = $("objective-form").elements.mode.value;
  const live = mode === "live";
  $("cost-label").hidden = !live;
  $("approval-text").textContent = store.pool?.subscription_opt_in ?
    "Use included subscription allowance. I confirm paid credits, overages and auto-reload are disabled." :
    "I approve potential supervisor charges for this run.";
  $("start-run").disabled = store.started || live && !$("approve-cost").checked;
  $("start-run").textContent = store.started ? "Starting…" : "▷ Start " + mode + " run";
  $("mode-note").textContent = {
    live: "Claude Code and Codex supervise. Workers use pinned free hosted routes.",
    hosted: "Free hosted workers write the worksheet. Scripted supervisors delegate and independent checks verify deliverables.",
    demo: "Mock agents build a worksheet for your objective. No credentials needed.",
  }[mode];
}

function providerStatus(agent) {
  if (agent.auth === "session" && agent.configured) {
    if (agent.authenticated === true) return badge("ready", "CLI session authenticated");
    if (agent.authenticated === false) return badge("unavailable", "No supported CLI session");
    return badge("neutral", "Session unchecked");
  }
  return agent.configured ? agent.credential_ready ? badge("ready", "Credential available") : badge("unavailable", "Credential missing")
    : badge("neutral", "Unconfigured");
}

function exactPoolSection(pool) {
  const exact = pool.exact_pool;
  const toolbar = node("div", {class: "row"},
    button("Check connections", "catalog"), button("Benchmark free models", "benchmark"));
  const gatewayCards = Object.entries(exact.gateways).map(([name, gateway]) =>
    node("article", {class: "provider-card"},
      node("strong", {}, name),
      node("div", {class: "row"}, badge(gateway.kind), gateway.simulation ? badge("simulated") : null,
        gateway.connected === true ? badge("ready", "Catalog connected") : gateway.connected === false
          ? badge("failed", "Unreachable") : badge("neutral", "Unchecked")),
      gateway.error ? node("p", {}, gateway.error) : null,
      Object.keys(gateway.inventory || {}).length ? node("details", {},
        node("summary", {}, Object.keys(gateway.inventory).length + " advertised entries"),
        Object.entries(gateway.inventory).filter(([, row]) => row.available && !row.price_conflict)
          .slice(0, 100).map(([id, row]) => node("div", {class: "row"}, node("code", {}, id),
            badge("unverified", row.free_advertised ? "Advertised free · unchecked" : "Price unchecked")))) : null));
  const modelCards = exact.models.map((model) =>
    node("article", {class: "record"}, node("strong", {class: "mono"}, model.provider + " / " + model.model),
      model.routes.map((route) => {
        const status = route.status.replaceAll("-", " ");
        const benchmark = route.benchmark;
        const quota = route.quota;
        const limit = (used, max) => max ? used + " / " + max : used + " / unknown";
        return node("div", {class: "model-entry"},
          node("div", {class: "row"}, badge(route.status, status), badge("neutral", route.gateway),
            node("span", {class: "subtle"}, route.capabilities.join(", "))),
          node("p", {}, (route.context_limit ? route.context_limit.toLocaleString() + " context tokens" : "Context unknown") +
            " · " + route.successes + " / " + route.attempts + " successful attempts"),
          node("p", {}, "Local quota: " + limit(quota.minute_used, quota.rpm) + " per minute · " +
            limit(quota.day_used, quota.rpd) + " per day"),
          route.provider_limits ? node("p", {}, "Provider cap: " + route.provider_limits.concurrency +
            " concurrent requests" + (route.provider_limits.rpm ? " · " + route.provider_limits.rpm + " RPM" : "") +
            (route.provider_limits.rpd ? " · " + route.provider_limits.rpd + " RPD" : "")) : null,
          quota.retry_until * 1000 > Date.now()
            ? node("p", {}, "Provider retry after " + timeText(quota.retry_until, true)) : null,
          Object.keys(route.provider_quota).length ? node("p", {}, "Reported quota: " +
            Object.entries(route.provider_quota).map(([name, value]) => name.replaceAll("_", " ") + " " + value).join(" · ")) : null,
          route.last_provider_failure ? node("p", {}, "Last provider failure: " + route.last_provider_failure) : null,
          benchmark ? node("div", {class: "row"}, Object.entries(benchmark.checks).map(([name, passed]) =>
            badge(passed ? "passed" : "failed", name + (passed ? " passed" : " failed")))) : null,
          benchmark ? Object.values(benchmark.errors).map((error) => node("p", {}, error)) : null);
      })));
  const draft = store.draft || pool.workers;
  return node("section", {class: "panel pool-section"}, heading("Gateway model pool", toolbar),
    node("p", {}, "Free workers only. Primary gateway: " + exact.policy.primary +
      ". Gateway failover " + (exact.policy.cross_gateway_failover ? "enabled." : "disabled.") +
      " Actual provider/model identity is checked on every generation."),
    node("div", {class: "provider-grid"}, gatewayCards),
    node("div", {class: "stack model-cards"}, modelCards),
    node("form", {id: "worker-form"},
      node("div", {class: "worker-head", "aria-hidden": "true"},
        ["Worker ID", "Pinned route", "Capabilities", "Priority", "Enabled"].map((label) => node("span", {}, label))),
      node("div", {class: "worker-list"}, draft.map((worker, index) =>
        node("div", {class: "worker-fields", "data-index": index},
          workerField("Worker ID", node("input", {name: "id", value: worker.id, readonly: ""})),
          workerField("Pinned route", node("input", {name: "route", value: worker.route || "", readonly: ""})),
          workerField("Capabilities", node("input", {name: "capabilities", value: worker.capabilities.join(", "), required: ""})),
          workerField("Priority", node("input", {name: "priority", type: "number", min: -100, max: 100, value: worker.priority, required: ""})),
          workerField("Enabled", node("input", {name: "enabled", type: "checkbox", checked: worker.enabled ? "" : null}))))),
      node("div", {class: "row pool-actions"}, node("button", {type: "submit", class: "button button-primary"}, "Save pool"))));
}

function workerField(name, input) {
  input.setAttribute("aria-label", name);
  return node("label", {class: "field"}, node("span", {class: "mobile-label"}, name), input);
}

function workerFields(worker, index, routes) {
  const route = node("select", {name: "route", required: ""},
    routes.map((item) => node("option", {value: item, selected: item === (worker.route ?? worker.model) ? "" : null}, item)));
  return node("div", {class: "worker-fields", "data-index": index},
    workerField("Worker ID", node("input", {name: "id", value: worker.id, required: "", pattern: "[a-z][a-z0-9_\\-]{0,63}"})),
    workerField("Free route", route),
    workerField("Capabilities", node("input", {name: "capabilities", value: worker.capabilities.join(", "), required: ""})),
    workerField("Priority", node("input", {name: "priority", type: "number", value: worker.priority, min: "-100", max: "100", required: ""})),
    workerField("Enabled", node("input", {name: "enabled", type: "checkbox", checked: worker.enabled ? "" : null})),
    node("button", {type: "button", class: "remove-worker", "data-remove": index,
      "aria-label": "Remove worker " + (worker.id || String(index + 1))}, "×"));
}

function renderPool(message = "", kind = "") {
  const pool = store.pool;
  if (!pool || store.page !== "pool") return;
  const agents = node("section", {class: "panel pool-section"}, heading("Native supervisors"),
    node("p", {}, pool.subscription_opt_in ?
      "Native supervisors use the included allowance after account confirmation." :
      "Starting a native run requires an explicit supervisor usage policy."),
    node("div", {class: "provider-grid"}, pool.supervisors.map((agent) =>
      node("article", {class: "provider-card"}, node("strong", {}, agent.name),
        node("div", {class: "row"}, badge("native"), providerStatus(agent)),
        agent.model ? node("p", {class: "mono"}, agent.model) : null))));
  const gateway = pool.exact_pool ? exactPoolSection(pool) : node("section", {class: "panel pool-section"},
    heading("OmniRoute free pool", pool.gateway.configured
      ? button("Refresh catalog", "catalog", "neutral", {disabled: !pool.gateway.credential_ready}) : null));
  if (!pool.exact_pool && !pool.gateway.configured) {
    gateway.append(node("p", {}, "OmniRoute is unconfigured. Start the server with a provider config to see and manage allowlisted routes."),
      node("pre", {class: "setup-command"}, "python3 -m research_swarm serve --config examples/live-providers.json"),
      node("p", {}, "Credentials are read from the server environment."));
  } else if (!pool.exact_pool) {
    gateway.append(node("p", {}, "Only free routes approved in the server configuration appear here. Worker changes apply to new runs."),
      node("ul", {class: "routes"}, pool.gateway.routes.map((name) =>
        node("li", {}, node("span", {class: "mono"}, name), store.catalog
          ? store.catalog.includes(name) ? badge("ready", "Advertised") : badge("unavailable", "Not advertised")
          : badge("omniroute", "Allowlisted")))));
    const draft = store.draft || pool.workers;
    gateway.append(node("form", {id: "worker-form"},
      node("div", {class: "worker-head", "aria-hidden": "true"},
        ["Worker ID", "Free route", "Capabilities", "Priority", "Enabled"].map((label) => node("span", {}, label))),
      node("div", {class: "worker-list"}, draft.map((worker, index) => workerFields(worker, index, pool.gateway.routes))),
      node("div", {class: "row pool-actions"}, button("+ Add worker", "add-worker"),
        node("button", {type: "submit", class: "button button-primary"}, "Save pool"))));
  }
  if (message) gateway.append(node("div", {class: "pool-notice"}, notice(message, kind)));
  const mocks = node("section", {class: "panel pool-section"},
    heading("Demo agents", badge("mock", "Mock only")),
    node("p", {}, "The demo uses simulated Claude Code and Codex supervisors plus these mock workers."),
    node("div", {class: "agent-chips"}, pool.mock_workers.map((worker) =>
      node("div", {class: "agent-chip"}, node("strong", {}, worker.name), badge("mock")))));
  $("pool-content").replaceChildren(node("div", {class: "pool-stack"}, onboardingSection(), agents, gateway, mocks));
}

function readDraft() {
  const form = $("worker-form");
  if (!form) return [];
  const source = store.draft || store.pool.workers;
  return [...form.querySelectorAll(".worker-fields")].map((row) => {
    const value = (name) => row.querySelector('[name="' + name + '"]').value.trim();
    const original = source[Number(row.dataset.index)] || {};
    return {
      id: value("id"), route: value("route"), capabilities: value("capabilities").split(",").map((cap) => cap.trim()).filter(Boolean),
      priority: Number(value("priority")), enabled: row.querySelector('[name="enabled"]').checked,
      cooldown_seconds: original.cooldown_seconds ?? 30, concurrency: original.concurrency ?? 1,
    };
  });
}

function setTab(tab, focusTask = null, focus = false) {
  store.tab = tab;
  store.focusTask = focusTask;
  if (tab === "artifacts" && !store.file && store.run?.artifacts.length) {
    openArtifact(preferredArtifact(store.run));
  } else renderDetail();
  if (focus) $("tab-" + tab)?.focus();
}

function preferredArtifact(run) {
  return (run.artifacts.find((artifact) => artifact.name === "summary.md") || run.artifacts[0]).name;
}

async function poll() {
  const epoch = store.epoch;
  try {
    if (store.page === "runs") {
      const result = await api("/runs");
      if (epoch !== store.epoch) return;
      store.runs = result.runs.filter((run) => run.kind !== "campaign");
      if (!store.id && store.runs.length) resetRun(store.runs[0].id);
      renderHistory();
      if (store.id) {
        try {
          const id = store.id;
          const {events, cursor, ...run} = await api("/runs/" + id + "?after=" + store.cursor);
          if (epoch !== store.epoch || id !== store.id) return;
          if (run.kind === "campaign") {
            location.hash = "#campaigns/" + id;
            return;
          }
          store.events.push(...events);
          store.cursor = cursor;
          if (store.run && store.run.status !== run.status) announce("Run " + (LABELS[run.status] || run.status));
          store.run = run;
          if (store.tab === "artifacts" && !store.file && run.artifacts.length) openArtifact(preferredArtifact(run));
          else renderDetail();
        } catch (error) {
          if (epoch === store.epoch) {
            fail($("page-error"), error.message);
            if (!store.run) $("detail-body").replaceChildren(empty("Select a run from history.", true));
          }
        }
      } else renderDetail();
    }
    $("connection").classList.remove("offline");
    $("connection").replaceChildren(node("i"), " Local server");
  } catch (error) {
    if (epoch === store.epoch) fail($("page-error"), error.message);
    $("connection").classList.add("offline");
    $("connection").replaceChildren(node("i"), " Reconnecting");
  } finally {
    setTimeout(poll, store.page === "runs" && store.runs.some(active) ? 350 : 750);
  }
}

async function runAction(action) {
  const run = store.run;
  if (!run || store.saving) return;
  const native = action === "resume" && run.agents.some((agent) => agent.kind === "native");
  const subscription = store.pool?.subscription_opt_in;
  if (native && !window.confirm(subscription ?
    "Use included subscription allowance with paid credits, overages and auto-reload disabled?" :
    "Resume this run using native supervisors that may incur charges?")) return;
  store.saving = true;
  fail($("page-error"));
  renderDetail();
  try {
    await api("/runs/" + run.id + "/" + action, "POST",
      native ? {[subscription ? "approve_subscription" : "approve_cost"]: true} : {});
    if (store.id === run.id) store.run = {...run, operation: action};
    announce(action === "replay" ? "Replaying verification" : "Run resumed");
  } catch (error) {
    fail($("page-error"), error.message);
  } finally {
    store.saving = false;
    renderDetail();
  }
}

$("objective-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (store.started) return;
  const mode = event.currentTarget.elements.mode.value;
  const objective = $("objective").value.trim();
  if (!objective) {
    fail($("form-error"), "Enter a research objective.");
    $("objective").focus();
    return;
  }
  store.started = true;
  fail($("form-error"));
  updateForm();
  try {
    const approval = store.pool?.subscription_opt_in ? "approve_subscription" : "approve_cost";
    const {id} = await api("/runs", "POST", {objective, mode, [approval]: $("approve-cost").checked,
      workers: Number(event.currentTarget.elements.workers.value)});
    $("objective").value = "";
    $("approve-cost").checked = false;
    store.filter = "all";
    for (const filter of $("history-filters").querySelectorAll("button")) {
      filter.setAttribute("aria-pressed", String(filter.dataset.filter === "all"));
    }
    location.hash = "#run/" + id;
    announce("Research run started");
  } catch (error) {
    fail($("form-error"), error.message);
  } finally {
    store.started = false;
    updateForm();
  }
});
$("objective-form").addEventListener("change", updateForm);
$("fill-example").addEventListener("click", () => {
  $("objective").value = EXAMPLE;
  $("objective").focus();
});
$("history-filters").addEventListener("click", (event) => {
  const selected = event.target.closest("[data-filter]");
  if (!selected) return;
  store.filter = selected.dataset.filter;
  for (const filter of $("history-filters").querySelectorAll("button")) {
    filter.setAttribute("aria-pressed", String(filter === selected));
  }
  renderHistory();
});
$("run-detail").addEventListener("click", (event) => {
  const control = event.target.closest("[data-tab], [data-file], [data-task], [data-action]");
  if (!control) return;
  if (control.dataset.tab) setTab(control.dataset.tab, null, true);
  else if (control.dataset.file) openArtifact(control.dataset.file);
  else if (control.dataset.task) {
    setTab("attempts", control.dataset.task);
    $("attempts-" + control.dataset.task)?.scrollIntoView({block: "nearest"});
  } else runAction(control.dataset.action);
});
$("detail-tabs").addEventListener("keydown", (event) => {
  if (!["ArrowRight", "ArrowLeft", "Home", "End"].includes(event.key)) return;
  const index = TABS.findIndex(([key]) => key === store.tab);
  if (index < 0) return;
  const next = {"Home": 0, "End": TABS.length - 1, "ArrowRight": (index + 1) % TABS.length,
    "ArrowLeft": (index + TABS.length - 1) % TABS.length}[event.key];
  event.preventDefault();
  setTab(TABS[next][0], null, true);
});
$("detail-body").addEventListener("toggle", (event) => {
  if (!event.target.dataset.seq) return;
  store.openEvents ??= new Set();
  const key = Number(event.target.dataset.seq);
  if (event.target.open) store.openEvents.add(key);
  else store.openEvents.delete(key);
}, true);

$("pool-content").addEventListener("click", async (event) => {
  const control = event.target.closest("[data-action], [data-remove]");
  if (!control) return;
  const action = control.dataset.action;
  store.draft = readDraft();
  if (control.dataset.remove !== undefined) {
    store.draft.splice(Number(control.dataset.remove), 1);
    renderPool();
  } else if (action === "add-worker") {
    store.draft.push({id: "", route: store.pool.gateway.routes[0], capabilities: [], priority: 0, enabled: true});
    renderPool();
    $("worker-form").querySelector(".worker-fields:last-child [name=id]").focus();
  } else if (action === "check-keyless" || action === "hosted-trial" || action === "discovery" || action.startsWith("algorithm-")) {
    control.disabled = true;
    try {
      if (action === "check-keyless") {
        store.onboarding = await api("/onboarding/check", "POST", {});
        renderPool();
        watchHostedTrial();
      } else if (action === "hosted-trial") {
        store.onboarding.trial = await api("/onboarding/trial", "POST", {workers: Number($("trial-limit").value)});
        renderPool();
        watchHostedTrial();
      } else if (action === "discovery") {
        store.onboarding.discovery_experiment = await api("/onboarding/discovery", "POST", {});
        renderPool();
        watchHostedTrial();
      } else {
        store.onboarding.algorithm_experiment = await api("/onboarding/" + action, "POST",
          {workers: Number($("trial-limit").value)});
        renderPool();
        watchHostedTrial();
      }
    } catch (error) {
      renderPool(error.message, "error");
    }
  } else if (action === "disconnect-provider") {
    try {
      store.onboarding = await api("/onboarding/provider", "PUT", {provider: control.dataset.provider, credential: ""});
      await loadPool();
    } catch (error) {
      renderPool(error.message, "error");
    }
  } else if (action === "catalog" || action === "benchmark") {
    control.disabled = true;
    control.textContent = action === "benchmark" ? "Benchmarking…" : "Refreshing…";
    try {
      const result = await api("/pool/" + action, "POST", {});
      if (result.exact_pool) {
        store.pool = result;
        modelStatus();
      } else store.catalog = result.available;
      renderPool(action === "benchmark" ? "Benchmarks complete." : "Connection checks complete.", "success");
    } catch (error) {
      renderPool(error.message, "error");
    }
  }
});
function onboardingBusy(state) {
  return state.scanning.length || state.trial.state === "benchmarking" ||
    state.algorithm_experiment?.state === "benchmarking" || state.discovery_experiment?.state === "retrieving";
}

async function watchHostedTrial() {
  if (store.page !== "pool" || store.watchingPool) return;
  store.watchingPool = true;
  try {
    [store.onboarding, store.pool] = await Promise.all([api("/onboarding"), api("/pool")]);
    modelStatus();
    if (!document.activeElement.closest(".provider-key-form, .credential-form")) renderPool();
    if (onboardingBusy(store.onboarding))
      setTimeout(watchHostedTrial, 1800);
  } catch (error) {
    renderPool(error.message, "error");
  } finally {
    store.watchingPool = false;
  }
}
$("pool-content").addEventListener("submit", async (event) => {
  if (event.target.matches(".provider-key-form")) {
    event.preventDefault();
    const {provider} = event.target.dataset;
    const fields = event.target.elements;
    const input = fields.credential;
    const request = api("/onboarding/provider", "PUT", {provider, credential: input.value,
      account: fields.account?.value || "", confirm_free: fields.confirm_free.checked});
    input.value = "";
    try {
      store.onboarding = await request;
      renderPool("Provider key accepted for checks.", "success");
      watchHostedTrial();
    } catch (error) {
      renderPool(error.message, "error");
    }
    return;
  }
  if (event.target.matches(".credential-form")) {
    event.preventDefault();
    const {gateway} = event.target.dataset;
    const input = event.target.elements.credential;
    const request = api("/onboarding/credential", "PUT", {gateway, credential: input.value});
    input.value = "";
    try {
      store.onboarding = await request;
      renderPool("Session token updated. Check connections to verify access.", "success");
    } catch (error) {
      renderPool(error.message, "error");
    }
    return;
  }
  if (!event.target.matches("#worker-form")) return;
  event.preventDefault();
  const submit = event.target.querySelector("[type=submit]");
  submit.disabled = true;
  submit.textContent = "Saving…";
  store.draft = readDraft();
  try {
    const settings = store.pool.exact_pool ? store.draft.map(({id, priority, enabled, capabilities}) =>
      ({id, priority, enabled, capabilities})) : store.draft;
    store.pool = await api("/pool/workers", "PUT", {workers: settings});
    store.draft = null;
    modelStatus();
    renderPool("Pool saved for future runs.", "success");
  } catch (error) {
    renderPool(error.message, "error");
  }
});
window.addEventListener("hashchange", changeRoute);
const theme = $("theme-toggle");
const mediaTheme = window.matchMedia("(prefers-color-scheme: dark)");
function colorTheme(mode) {
  document.documentElement.dataset.theme = mode;
  theme.textContent = mode === "dark" ? "Light mode" : "Dark mode";
  theme.setAttribute("aria-pressed", String(mode === "dark"));
}
colorTheme(localStorage.getItem("swarm-theme") || (mediaTheme.matches ? "dark" : "light"));
theme.addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  localStorage.setItem("swarm-theme", next);
  colorTheme(next);
});
changeRoute();
if (store.page !== "pool") loadPool();
poll();
