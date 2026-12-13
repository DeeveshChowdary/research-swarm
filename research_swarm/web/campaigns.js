"use strict";

(() => {
  const state = {id: null, cursor: 0, events: [], run: null, listKey: "", detailKey: "", file: null,
    preview: null, busy: false, pending: false, enabled: false, section: "topics", eventFilter: "all"};
  const form = $("campaign-form");
  const select = () => location.hash.match(/^#campaigns\/([0-9a-f]{16})$/)?.[1];
  const statusText = (status) => ({blocked: "Blocked", waiting: "Waiting for dependency",
    rejected: "Rejected", preflight: "Free preflight", cleanup_pending: "Cleanup pending", paused: "Paused"}[status] ||
    LABELS[status] || status?.replaceAll("_", " ") || "Recorded");
  const evidenceLink = (url, label) => {
    try {
      const address = new URL(url);
      if (address.protocol === "https:") return node("a", {href: address.href, target: "_blank", rel: "noopener"}, label);
    } catch (_) { /* Records without a valid public URL have only a local preview. */ }
    return null;
  };

  function owner(actor) {
    const names = {claude: "Claude Code", codex: "Codex", cpu: "CPU executor", colab: "Colab controller",
      verifier: "Independent verifier", operator: "Research operator", worker: "Worker"};
    const name = actor?.kind === "native" ? names[actor.id] || actor.id
      : actor?.provider || names[actor?.id] || actor?.id || "Unknown";
    return actor?.model ? [name, actor.kind === "native" ? actor.provider : null, actor.model].filter(Boolean).join(" · ") : name;
  }

  function updateControls() {
    form.querySelector('[type="submit"]').disabled = state.busy || !state.enabled || !form.elements.subscription.checked;
  }

  async function request(endpoint, body) {
    if (state.busy) return;
    state.busy = true;
    updateControls();
    fail($("campaign-request-error"));
    try {
      const value = await api(endpoint, "POST", body);
      if (endpoint === "/campaigns") location.hash = "#campaigns/" + value.id;
      state.detailKey = "";
    } catch (error) {
      fail($("campaign-request-error"), error.message);
    } finally {
      state.busy = false;
      updateControls();
    }
  }

  async function preview(id, file) {
    state.file = file;
    state.preview = null;
    draw();
    try {
      const item = await api("/runs/" + id + "/artifact?name=" + encodeURIComponent(file));
      if (state.id === id && state.file === file) state.preview = item;
    } catch (error) {
      if (state.id === id && state.file === file) state.preview = {error: error.message};
    }
    if (state.id === id) draw();
  }

  function artifactView(run) {
    const panel = node("section", {class: "campaign-section", id: "campaign-files"}, node("h3", {}, "Research artifacts"));
    if (!run.artifacts.length) {
      panel.append(empty("Artifacts appear as tasks checkpoint their outputs."));
      return panel;
    }
    const links = node("div", {class: "campaign-files"}, run.artifacts.map((file) => {
      const item = button(file.name, "artifact");
      item.dataset.file = file.name;
      item.setAttribute("aria-pressed", String(state.file === file.name));
      item.addEventListener("click", () => preview(run.id, file.name));
      return item;
    }));
    panel.append(links);
    if (!state.file) return panel;
    const item = state.preview;
    if (!item) panel.append(empty("Loading artifact…"));
    else if (item.error) panel.append(notice(item.error, "error"));
    else {
      const fileName = item.name.split("/").at(-1);
      const path = "/api/runs/" + run.id + "/artifact?name=" + encodeURIComponent(item.name) + "&download=1";
      const body = fileName.endsWith(".md") ? markdown(item.content) : node("pre", {}, item.content);
      panel.append(node("div", {class: "campaign-artifact", "aria-label": "Artifact preview"},
        node("div", {class: "row"}, node("strong", {}, item.name), node("a", {href: path}, "Download"),
          item.source ? evidenceLink(item.source.url, "Open pinned Git source") : null),
        node("p", {class: "campaign-hash mono subtle"}, "SHA-256 " + item.sha256),
        item.source ? node("p", {class: "campaign-hash mono subtle"}, "Git blob " + item.source.git_blob) : null,
        body));
    }
    return panel;
  }

  function timeline(run) {
    const events = state.events.filter((event) => {
      if (state.eventFilter === "all") return true;
      if (state.eventFilter === "errors") return event.error || event.evidence?.reason || ["blocked", "failed", "interrupted"].includes(event.status);
      if (state.eventFilter === "agents") return event.event === "gateway_call" || Boolean(event.actor?.model);
      return event.event === "checkpoint_saved" || event.event === "replay_passed";
    });
    const panel = node("section", {class: "campaign-section"}, node("h3", {}, "Timeline and logs"));
    const selector = node("select", {"aria-label": "Filter campaign events"}, [["all", "All events"], ["agents", "Model activity"],
      ["errors", "Failures and retries"], ["checkpoints", "Checkpoints and replay"]].map(([value, title]) =>
      node("option", {value, selected: state.eventFilter === value ? "selected" : null}, title)));
    selector.addEventListener("change", () => { state.eventFilter = selector.value; draw(); });
    panel.append(node("div", {class: "campaign-toolbar"}, selector, node("span", {class: "subtle"}, events.length + " recorded")));
    if (!events.length) {
      panel.append(empty("Waiting for the first recorded event."));
      return panel;
    }
    const eventTitle = (event) => event.title || {
      campaign_gpu: "Colab notebook", gateway_call: "Remote model request", attempt_started: "Attempt started",
      run_created: "Run queued", run_running: "Run opened by the scheduler", run_succeeded: "Run completed",
      run_blocked: "Run blocked", run_failed: "Run failed", replay_passed: "Offline replay verified",
    }[event.event] || event.event.replaceAll("_", " ");
    panel.append(node("ol", {class: "campaign-events", "aria-label": "Campaign timeline"},
      events.slice().reverse().map((event) => {
        const historical = event.origin === "historical";
        const when = historical ? event.occurred_at : event.occurred_at || event.time;
        const message = event.evidence?.message || event.evidence?.reason || event.error;
        const eventOwner = event.actor ? owner(event.actor) : event.model ? event.provider + " · " + event.model : event.agent;
        const details = event.evidence || (event.event === "gateway_call" ? {
          gateway: event.gateway, model: event.model, observed: event.observed, usage: event.usage,
          quota: event.quota, started_at: event.started_at, ended_at: event.ended_at,
        } : null);
        return node("li", {},
          node("div", {class: "row"}, node("strong", {}, eventTitle(event)),
            event.status ? badge(event.status, statusText(event.status)) : null,
            historical ? badge("neutral", "Reconstructed") : null),
          node("p", {class: "subtle"}, [eventOwner, when ? timeText(when, true) : "Original time unavailable"]
            .filter(Boolean).join(" · ")),
          message ? node("p", {}, message) : null,
          details ? node("details", {"data-seq": event.seq}, node("summary", {}, "Evidence"),
            node("pre", {}, JSON.stringify(details, null, 2))) : null);
      })));
    return panel;
  }

  function taskView(run) {
    const current = run.tasks.filter((task) => task.status === "running");
    const completed = run.tasks.filter((task) => task.status === "passed").length;
    const failed = run.tasks.filter((task) => task.status === "failed").length;
    const gpu = state.events.filter((event) => event.resource === "colab").at(-1);
    return node("section", {class: "campaign-section"},
      node("div", {class: "section-heading"}, node("h3", {}, "Tasks and active agents"),
        node("span", {class: "subtle"}, completed + " completed · " + failed + " failed · " + current.length + " active")),
      current.length ? node("div", {class: "row campaign-active", "aria-label": "Active campaign agents"},
        current.map((task) => badge("running", owner(task.actor), true))) : null,
      gpu ? node("div", {class: "row notice", "aria-label": "GPU execution status"},
        node("strong", {}, "Colab"), badge(gpu.status, statusText(gpu.status)), gpu.evidence.message) : null,
      node("ul", {class: "campaign-tasks"}, run.tasks.map((task) => {
        const blocked = task.attempts.at(-1)?.error || task.evidence.reason || task.evidence.error;
        const device = task.evidence.gpu?.gpu;
        const metrics = task.evidence.metrics;
        const comparison = task.kind === "cpu_experiment" && task.evidence.baseline_reported_cost !== undefined
          ? task.evidence : null;
        return node("li", {}, node("div", {class: "row"}, node("strong", {}, task.title),
          badge(task.status, statusText(task.status))), node("p", {class: "subtle"}, owner(task.actor),
          task.attempts.length ? " · " + task.attempts.length + (task.attempts.length === 1 ? " attempt" : " attempts") : ""),
          blocked ? node("p", {}, blocked) : null,
          device ? node("p", {}, [device, task.evidence.gpu.memory_mib ? task.evidence.gpu.memory_mib + " MiB" : null,
            task.evidence.gpu.driver ? "driver " + task.evidence.gpu.driver : null, task.evidence.cleanup]
            .filter(Boolean).join(" · ")) : null,
          metrics?.cases ? node("p", {}, metrics.cases.toLocaleString() + " cases · " +
            metrics.slower.toLocaleString() + " slower · " + metrics.tied.toLocaleString() +
            " tied · " + metrics.faster.toLocaleString() + " faster") : null,
          comparison ? node("p", {}, comparison.cases + " matched cases · reported cost " +
            comparison.baseline_reported_cost + " baseline / " + comparison.candidate_reported_cost +
            " candidate · " + comparison.mismatches.length + " answer mismatches") : null,
          task.evidence.decision ? node("p", {}, task.evidence.decision) : null);
      })));
  }

  function topicBoard(run) {
    const lanes = new Map();
    for (const task of run.tasks) {
      if (!task.lane) continue;
      const lane = lanes.get(task.lane) || {topic: task.topic, id: task.lane, tasks: {}};
      lane.tasks[task.kind] = task;
      lanes.set(task.lane, lane);
    }
    const verdict = run.verification;
    const ranks = new Map((verdict?.ranked || []).map((row, index) => [row.lane, index + 1]));
    const ordered = [...lanes.values()].sort((a, b) => (ranks.get(a.id) || 999) - (ranks.get(b.id) || 999));
    const section = node("section", {class: "campaign-section"}, heading("Topic tournament",
      verdict ? badge(verdict.selection ? "passed" : "blocked", verdict.selection ? "Hypothesis selected" : "No shared recommendation") : null));
    if (!ordered.length) {
      section.append(empty("Topic cards appear after the supervisors' discovery plans checkpoint."));
      return section;
    }
    section.append(node("div", {class: "topic-board"}, ordered.map(({topic, id, tasks}) => {
      const source = tasks.literature?.evidence?.papers || {};
      const idea = tasks.ideation?.evidence;
      const review = tasks.prior_art_review?.evidence;
      const refs = [...new Set([...(idea?.citations || []), ...(review?.citations || [])])];
      const phase = [tasks.literature, tasks.ideation, tasks.prior_art_review];
      return node("article", {class: "topic-card" + (verdict?.selection === id ? " selected-topic" : "")},
        node("div", {class: "row"}, ranks.has(id) ? badge("neutral", "Rank " + ranks.get(id)) : null,
          review?.verdict ? badge(review.verdict === "overlap" ? "failed" : "neutral", review.verdict.replaceAll("_", " ")) : null),
        node("h3", {}, idea?.title || topic), node("p", {class: "subtle"}, topic),
        node("div", {class: "row topic-phases"}, phase.filter(Boolean).map((task) =>
          badge(task.status, {literature:"Sources",ideation:"Proposal",prior_art_review:"Review"}[task.kind] + " · " + statusText(task.status)))),
        idea?.hypothesis ? node("p", {}, idea.hypothesis) : null,
        node("details", {"data-seq": id}, node("summary", {}, "Mechanism, checks and citations"),
          idea?.falsifier ? node("p", {}, node("strong", {}, "Falsifier"), " " + idea.falsifier) : null,
          review?.challenge ? node("p", {}, node("strong", {}, "Independent challenge"), " " + review.challenge) : null,
          idea?.experiment ? node("p", {}, node("strong", {}, "Experiment"), " " + idea.experiment) : null,
          node("ul", {class:"topic-citations"}, refs.filter((ref) => source[ref]).map((ref) =>
            node("li", {}, evidenceLink(source[ref].url, source[ref].title)))),
          node("p", {class: "subtle"}, Object.keys(source).length + " retrieved records")));
    })));
    return section;
  }

  function agentHierarchy(run) {
    const section = node("section", {class: "campaign-section"}, heading("Agent hierarchy"));
    const labels = {claude: "Claude Code", codex: "Codex", operator: "Operator"};
    const assigned = run.tasks.filter((task) => task.attempts.length || (run.historical && task.actor.model));
    const groups = Object.entries(labels).map(([key, label]) => {
      const linked = assigned.filter((task) => task.parent === key || task.owner === key ||
        (key === "operator" && !task.parent && !["claude", "codex"].includes(task.owner)));
      if (!linked.length) return null;
      return node("section", {class: "hierarchy-group"}, node("h3", {}, label),
        node("ul", {class: "campaign-tasks"}, linked.map((task) =>
          node("li", {}, node("div", {class: "row"}, node("strong", {}, task.title), badge(task.status, statusText(task.status))),
            node("p", {class: "subtle"}, owner(task.actor), task.attempts.length ? " · " + task.attempts.length + " attempt(s)" : "")))));
    }).filter(Boolean);
    section.append(...groups);
    if (!groups.length) section.append(empty("A task appears here after an agent actually receives its assignment."));
    const quotas = run.budget?.slot_policy || [];
    if (quotas.length) section.append(node("details", {"data-seq": "quota"}, node("summary", {}, "Free API budgets and model quota"),
      node("p", {class: "subtle"}, "Local request windows and configured ceilings. First-party subscription balances are not exposed by the CLI."),
      node("ul", {class: "campaign-tasks"}, quotas.map((quota) => node("li", {},
        node("strong", {}, quota.provider + " · " + quota.model),
        node("p", {}, quota.minute_used + " in 60 s" + (quota.rpm ? " / " + quota.rpm : "") +
             " · " + quota.day_used + " in 24 h" + (quota.rpd ? " / " + quota.rpd : ""),
             quota.retry_until > Date.now()/1000 ? " · cooldown until " + timeText(quota.retry_until) : ""))))));
    return section;
  }

  function summaryStrip(run) {
    const completed = run.tasks.filter((task) => task.status === "passed").length;
    const failures = run.tasks.filter((task) => ["failed", "blocked", "interrupted"].includes(task.status)).length;
    const stats = [[run.active_agents || 0, "Active agents"], [completed, "Checkpointed tasks"], [failures, "Failed or blocked"],
      [run.metrics?.calls || 0, "Observed API attempts"]];
    return node("div", {class: "campaign-stat-strip"}, stats.map(([value, label]) =>
      node("div", {class: "campaign-stat"}, node("strong", {}, value), node("span", {}, label))));
  }

  function draw() {
    const run = state.run;
    const target = $("campaign-detail");
    if (!run) {
      target.replaceChildren(empty(state.id ? "Loading campaign…" : "Select a campaign to see its recorded activity.", true));
      return;
    }
    const key = JSON.stringify([run, state.cursor, state.file, state.preview, state.section, state.eventFilter]);
    if (key === state.detailKey) return;
    state.detailKey = key;
    const open = new Set([...target.querySelectorAll("details[open]")].map((item) => item.dataset.seq));
    const canResume = !run.historical && !active(run) && run.status !== "succeeded" && state.enabled;
    const canReplay = !run.historical && run.status === "succeeded" && !run.operation;
    const resume = canResume ? button("Resume campaign", "resume") : null;
    const replay = canReplay ? button("Replay checks offline", "replay") : null;
    const isTournament = run.template === "research-tournament-v1";
    const pause = isTournament && active(run) && !run.pause_requested ? button("Pause after active tasks", "pause") : null;
    pause?.addEventListener("click", () => request("/runs/" + run.id + "/pause", {}));
    resume?.addEventListener("click", () => {
      if (!form.elements.subscription.checked) {
        fail($("campaign-request-error"), "Confirm included subscription allowance before resuming.");
        return;
      }
      request("/runs/" + run.id + "/resume", {approve_subscription: true});
    });
    replay?.addEventListener("click", () => request("/runs/" + run.id + "/replay", {}));
    const source = run.historical ? "Historical evidence" : run.execution === "live" ? "Live-observed run" : "Tracked · Models unverified";
    target.replaceChildren(node("div", {class: "run-header"},
      node("div", {class: "row"}, badge(run.historical ? "neutral" : run.execution, source),
        badge(run.status, statusText(run.status), true), badge("neutral", "Remote API only")),
      node("h2", {}, run.objective), node("div", {class: "row"}, resume, replay, pause),
      run.pause_requested && active(run) ? notice("Pause requested. Active tasks are finishing.") : null,
      isTournament ? summaryStrip(run) : null,
      isTournament && active(run) && state.section !== "tasks" ? node("div", {class: "row campaign-active", "aria-label": "Active campaign agents"},
        run.tasks.filter((task) => task.status === "running" && task.actor.model)
          .map((task) => badge("running", owner(task.actor) + " · " + task.title, true))) : null,
      isTournament && run.budget?.remote_budget ? node("p", {class: "subtle"},
        run.budget.requested_remote + " / " + run.budget.remote_budget + " free worker attempts · worker ceiling " +
        run.budget.worker_limit + " · " + (run.metrics?.peak_verified_api_concurrency || 0) + " peak verified concurrent calls") : null,
      run.historical ? notice("Timeline entries were reconstructed from the pinned Git snapshot. Original execution times are shown only where recorded.") : null,
      run.repository ? node("p", {}, evidenceLink(run.repository.url + "/commit/" + run.repository.commit,
        "Source commit " + run.repository.commit.slice(0, 12))) : null,
      run.error ? notice(run.error, "error") : null,
      run.replay ? notice("Offline replay verified the result and artifact hashes.", "success") : null),
    ...(!isTournament ? [taskView(run), artifactView(run), timeline(run)] : [
      node("div", {class: "campaign-tabs", role: "group", "aria-label": "Campaign views"},
        [["topics", "Topic board"], ["agents", "Agent hierarchy"], ["tasks", "Tasks and GPU"],
         ["logs", "Activity log"], ["artifacts", "Artifacts"]].map(([key, label]) => {
          const tab = button(label, key);
          tab.setAttribute("aria-pressed", String(state.section === key));
          tab.addEventListener("click", () => { state.section = key; draw(); });
          return tab;
        })),
      {topics: topicBoard, agents: agentHierarchy, tasks: taskView, logs: timeline, artifacts: artifactView}[state.section](run),
    ]));
    for (const item of target.querySelectorAll("details")) item.open = open.has(item.dataset.seq);
  }

  async function refresh() {
    if (store.page !== "campaigns" || state.pending) return;
    const epoch = store.epoch;
    state.pending = true;
    try {
      const data = await api("/campaigns");
      if (epoch !== store.epoch) return;
      state.enabled = data.allow_subscription;
      $("campaign-subscription-help").hidden = state.enabled;
      $("campaign-experiment-option").hidden = !data.experiment_configured;
      updateControls();
      const id = select() || data.runs[0]?.id;
      if (id !== state.id) {
        Object.assign(state, {id, run: null, cursor: 0, events: [], file: null, preview: null, detailKey: ""});
        draw();
      }
      const key = JSON.stringify([id, data.runs]);
      if (key !== state.listKey) {
        state.listKey = key;
        $("campaign-list").replaceChildren(...(data.runs.length ? data.runs.map((item) =>
          node("a", {class: "run-entry", href: "#campaigns/" + item.id, "aria-current": item.id === id ? "true" : null},
            node("span", {class: "row"}, badge(item.execution, item.execution === "historical" ? "Historical" :
              item.execution === "live" ? "Live-observed" : "Tracked"), badge(item.status, statusText(item.status), true)),
            node("strong", {}, item.objective), node("time", {}, timeText(item.created, true))))
          : [empty("No research campaigns yet.")]));
      }
      if (!id) return;
      const {events, cursor, ...run} = await api("/runs/" + id + "?after=" + state.cursor);
      if (epoch !== store.epoch || id !== state.id || run.kind !== "campaign") return;
      state.events.push(...events);
      state.cursor = cursor;
      state.run = run;
      draw();
      fail($("page-error"));
    } catch (error) {
      if (epoch === store.epoch) fail($("page-error"), error.message);
    } finally {
      state.pending = false;
    }
  }

  form.addEventListener("change", updateControls);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (state.enabled && form.elements.subscription.checked) {
      const fields = form.elements;
      request("/campaigns", {approve_subscription: true, objective: fields.objective.value,
        seeds: fields.seeds.value.split(/\r?\n/).map((topic) => topic.trim()).filter(Boolean),
        workers: Number(fields.workers.value), budget: Number(fields.budget.value), experiment: fields.experiment.checked});
    }
  });
  window.addEventListener("hashchange", refresh);
  refresh();
  setInterval(refresh, 650);
})();
