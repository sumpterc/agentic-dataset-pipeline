const state = { runs: [], selected: null, events: null };
const $ = (selector) => document.querySelector(selector);
const api = async (url, options = {}) => {
  const response = await fetch(url, {
    ...options,
    headers: { "Content-Type": "application/json", "X-Dataset-Factory": "dashboard", ...(options.headers || {}) },
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.error || `Request failed (${response.status})`);
  return payload;
};
const esc = (value = "") => String(value).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const label = (value = "") => String(value).replaceAll("_", " ");

function renderRuns() {
  const root = $("#runs");
  if (!state.runs.length) { root.innerHTML = '<p class="muted">No runs yet.</p>'; return; }
  root.innerHTML = state.runs.map(run => `
    <button class="run ${run.run_id === state.selected ? "selected" : ""}" data-run="${esc(run.run_id)}">
      <strong>${esc(run.brief)}</strong>
      <span><i class="dot ${esc(run.run_state)}"></i>${esc(label(run.run_state))} · ${run.progress.completed_stages}/${run.progress.total_stages}</span>
    </button>`).join("");
  root.querySelectorAll("[data-run]").forEach(button => button.onclick = () => selectRun(button.dataset.run));
}

function stageMarkup(stages) {
  return stages.map(stage => `<li class="stage ${esc(stage.status)}"><span>${esc(label(stage.stage))}</span><b>${esc(label(stage.status))}</b></li>`).join("");
}

function sourceMarkup(spec) {
  if (!spec?.sources?.length) return '<p class="muted">The agent has not proposed sources yet.</p>';
  return `<div class="sources">${spec.sources.map(source => `<div><strong>${esc(source.uri)}</strong><span>${esc(source.rights?.license || source.rights?.status || "unknown rights")}</span><p>${esc(source.selection_reason || "")}</p></div>`).join("")}</div>`;
}

function credentialMarkup(credentials = []) {
  if (!credentials.length) return "";
  return `<h3>Optional source credentials</h3><p class="muted">Values stay in this local Dataset Factory and are never included in artifacts.</p><div class="credentials">${credentials.map(item => `<form data-credential="${esc(item.name)}"><label>${esc(item.name)} <span>${item.available ? "saved" : "needed"}</span></label><div class="row"><input type="password" autocomplete="off" placeholder="Paste value"><button type="submit">Save</button></div></form>`).join("")}</div>`;
}

function renderDetail(run) {
  const canApprove = run.run_state === "awaiting_human" && !run.approved_spec_sha256;
  const active = ["queued", "running"].includes(run.run_state);
  const paused = run.run_state === "paused" || run.control_state === "paused";
  const downloads = Object.entries(run.downloads || {}).filter(([, ready]) => ready);
  $("#detail").innerHTML = `
    <div class="section-title"><div><p class="eyebrow">${esc(run.run_id)}</p><h2>${esc(run.brief)}</h2></div><span class="pill ${esc(run.run_state)}">${esc(label(run.run_state))}</span></div>
    <div class="meter"><span style="width:${Math.round(100 * run.progress.completed_stages / run.progress.total_stages)}%"></span></div>
    <p class="muted">${run.progress.remaining_stages} stages remaining${run.progress.next_stage ? ` · next: ${esc(label(run.progress.next_stage))}` : ""}</p>
    ${run.pending_agent_requests ? `<div class="notice"><strong>Your local agent has work to do.</strong><span>Return to the chat window; the dataset skill will research or synthesize the requested material.</span></div>` : ""}
    <h3>Pipeline</h3><ol class="stages">${stageMarkup(run.stages)}</ol>
    <h3>Proposed sources & rights</h3>${sourceMarkup(run.proposed_spec)}${credentialMarkup(run.credentials)}
    ${run.evidence?.length ? `<details><summary>Research evidence (${run.evidence.length})</summary><pre>${esc(JSON.stringify(run.evidence, null, 2))}</pre></details>` : ""}
    <div class="actions">
      ${canApprove ? '<button data-action="approve">Approve & run</button>' : ""}
      ${active ? '<button class="secondary" data-action="pause">Pause safely</button>' : ""}
      ${paused ? '<button data-action="resume">Resume</button>' : ""}
      ${!["complete", "cancelled"].includes(run.run_state) ? '<button class="danger" data-action="cancel">Cancel</button>' : ""}
    </div>
    ${downloads.length ? `<h3>Local downloads</h3><div class="downloads">${downloads.map(([kind]) => `<a href="/api/runs/${encodeURIComponent(run.run_id)}/artifacts/${kind}">${esc(label(kind))} .tar.gz</a>`).join("")}</div>` : ""}
    <p id="detail-error" class="error"></p>`;
  $("#detail").querySelectorAll("[data-action]").forEach(button => button.onclick = () => act(run.run_id, button.dataset.action));
  $("#detail").querySelectorAll("[data-credential]").forEach(form => form.onsubmit = async event => {
    event.preventDefault();
    const input = form.querySelector("input");
    try { await api("/api/credentials", { method: "POST", body: JSON.stringify({ name: form.dataset.credential, value: input.value }) }); input.value = ""; await loadDetail(run.run_id); }
    catch (error) { $("#detail-error").textContent = error.message; }
  });
}

async function loadRuns(selectNewest = false) {
  state.runs = await api("/api/runs");
  if (selectNewest && state.runs[0]) state.selected = state.runs[0].run_id;
  renderRuns();
  if (state.selected) await loadDetail(state.selected);
}

async function loadDetail(id) {
  const run = await api(`/api/runs/${encodeURIComponent(id)}`);
  state.selected = id;
  renderRuns(); renderDetail(run); watch(id);
}

function watch(id) {
  if (state.events?.datasetRun === id) return;
  state.events?.close();
  const events = new EventSource(`/api/events?run_id=${encodeURIComponent(id)}`);
  events.datasetRun = id;
  events.addEventListener("status", event => {
    const run = JSON.parse(event.data); renderDetail(run);
    const index = state.runs.findIndex(item => item.run_id === run.run_id);
    if (index >= 0) state.runs[index] = run; else state.runs.unshift(run);
    renderRuns(); $("#connection").textContent = "live";
  });
  events.onerror = () => { $("#connection").textContent = "reconnecting"; };
  state.events = events;
}

async function act(id, action) {
  try {
    const run = action === "approve"
      ? await api(`/api/runs/${encodeURIComponent(id)}/approve`, { method: "POST", body: "{}" })
      : await api(`/api/runs/${encodeURIComponent(id)}/control`, { method: "POST", body: JSON.stringify({ action }) });
    renderDetail(run);
  } catch (error) { $("#detail-error").textContent = error.message; }
}

$("#create").onclick = async () => {
  $("#create-error").textContent = "";
  const brief = $("#brief").value.trim();
  if (!brief) { $("#create-error").textContent = "Describe the dataset you want to build."; return; }
  $("#create").disabled = true;
  try {
    const run = await api("/api/runs", { method: "POST", body: JSON.stringify({ brief }) });
    $("#brief").value = ""; state.runs.unshift(run); state.selected = run.run_id;
    renderRuns(); renderDetail(run); watch(run.run_id);
  } catch (error) { $("#create-error").textContent = error.message; }
  finally { $("#create").disabled = false; }
};
$("#refresh").onclick = () => loadRuns();
loadRuns(true).then(() => { $("#connection").textContent = "ready"; }).catch(error => { $("#connection").textContent = "offline"; $("#create-error").textContent = error.message; });
