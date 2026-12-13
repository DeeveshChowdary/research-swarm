"use strict";

(() => {
  const state = {id: null, cursor: 0, events: [], run: null, listKey: "", detailKey: "", file: null,
    preview: null, busy: false, pending: false, enabled: false};
  const form = $("campaign-form");
  const select = () => location.hash.match(/^#campaigns\/([0-9a-f]{16})$/)?.[1];
  const statusText = (status) => ({blocked: "Blocked", waiting: "Waiting for dependency",
    rejected: "Rejected", preflight: "Free preflight", cleanup_pending: "Cleanup pending"}[status] ||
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
    const name = actor?.provider || names[actor?.id] || actor?.id || "Unknown";
    return actor?.model ? name + " · " + actor.model : name;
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
    const events = state.events.filter((event) => event.event !== "checkpoint_saved");
    const panel = node("section", {class: "campaign-section"}, node("h3", {}, "Timeline and logs"));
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
          task.evidence.decision ? node("p", {}, task.evidence.decision) : null);
      })));
  }

  function draw() {
    const run = state.run;
    const target = $("campaign-detail");
    if (!run) {
      target.replaceChildren(empty(state.id ? "Loading campaign…" : "Select a campaign to see its recorded activity.", true));
      return;
    }
    const key = JSON.stringify([run, state.cursor, state.file, state.preview]);
    if (key === state.detailKey) return;
    state.detailKey = key;
    const open = new Set([...target.querySelectorAll("details[open]")].map((item) => item.dataset.seq));
    const canResume = !run.historical && !active(run) && run.status !== "succeeded" && state.enabled;
    const canReplay = !run.historical && run.status === "succeeded" && !run.operation;
    const resume = canResume ? button("Resume campaign", "resume") : null;
    const replay = canReplay ? button("Replay checks offline", "replay") : null;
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
      node("h2", {}, run.objective), node("div", {class: "row"}, resume, replay),
      run.historical ? notice("Timeline entries were reconstructed from the pinned Git snapshot. Original execution times are shown only where recorded.") : null,
      run.repository ? node("p", {}, evidenceLink(run.repository.url + "/commit/" + run.repository.commit,
        "Source commit " + run.repository.commit.slice(0, 12))) : null,
      run.error ? notice(run.error, "error") : null,
      run.replay ? notice("Offline replay verified the result and artifact hashes.", "success") : null),
    taskView(run), artifactView(run), timeline(run));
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
      $("campaign-gpu-option").hidden = !data.colab_configured;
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
      request("/campaigns", {approve_subscription: true, colab: form.elements.colab.checked});
    }
  });
  window.addEventListener("hashchange", refresh);
  refresh();
  setInterval(refresh, 650);
})();
