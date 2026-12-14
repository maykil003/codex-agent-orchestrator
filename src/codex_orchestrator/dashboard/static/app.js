/* Codex Agent Orchestrator dashboard client.
 *
 * Reads one server-sent-events stream (/api/stream) and re-renders the page
 * from each payload. Control commands POST to /api/commands. Plain ES2020,
 * no build step, no dependencies.
 */
"use strict";

const $ = (selector) => document.querySelector(selector);
const esc = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (char) => "&#" + char.charCodeAt(0) + ";");

function renderCards(status) {
  const stats = status.stats || {};
  const quota = status.quota || {};
  const cards = [
    ["Tasks", stats.tasks ?? 0],
    ["Running", stats.tasks_running ?? 0],
    ["Pending", (stats.tasks_pending ?? 0) + (stats.tasks_ready ?? 0)],
    ["Succeeded", stats.tasks_succeeded ?? 0],
    ["Failed", stats.tasks_failed ?? 0],
    ["Agents", (status.agents || []).length],
    ["Tokens/h", quota.tokens_last_hour ?? 0],
  ];
  $("#cards").innerHTML = cards
    .map(([label, value]) => `<div class="card"><b>${esc(value)}</b><span>${esc(label)}</span></div>`)
    .join("");
}

function renderGoals(goals) {
  const body = $("#goals tbody");
  body.innerHTML = goals
    .map(
      (goal) => `<tr>
        <td class="title-cell" title="${esc(goal.id)}">${esc(goal.title)}${goal.paused ? " ⏸" : ""}</td>
        <td>${esc(goal.status)}</td>
        <td>${esc((goal.counts || {}).pending ?? 0)}</td>
        <td>${esc((goal.counts || {}).running ?? 0)}</td>
        <td>${esc((goal.counts || {}).succeeded ?? 0)}</td>
        <td>${esc((goal.counts || {}).failed ?? 0)}</td>
      </tr>`
    )
    .join("") || `<tr><td colspan="6" class="muted">no goals yet</td></tr>`;
}

function renderRuns(status) {
  const byId = {};
  for (const goal of goalsCache) byId[goal.id] = goal.title;
  const runs = $("#runs tbody");
  runs.innerHTML = (status.running || [])
    .map(
      (run) => `<tr>
        <td>${esc(run.task_id)}</td>
        <td>${esc(run.attempt)}</td>
        <td>${esc(run.worker || "-")}</td>
        <td>${esc((run.started_at || "").replace("T", " ").slice(0, 19))}</td>
      </tr>`
    )
    .join("") || `<tr><td colspan="4" class="muted">nothing running</td></tr>`;
  const ready = $("#ready tbody");
  ready.innerHTML = (status.ready || [])
    .map(
      (task) => `<tr>
        <td>${esc(task.title)}</td>
        <td>${esc(task.priority)}</td>
        <td>${esc(task.agent_role)}</td>
      </tr>`
    )
    .join("") || `<tr><td colspan="3" class="muted">queue empty</td></tr>`;
}

let goalsCache = [];

function renderEvents(events) {
  const list = $("#events");
  const seen = new Set();
  for (const event of events) {
    if (seen.has(event.id)) continue;
    seen.add(event.id);
    const li = document.createElement("li");
    li.innerHTML =
      `<span class="ts">${esc((event.ts || "").replace("T", " ").slice(11, 19))}</span>` +
      `<span class="lvl-${esc(event.level)}">${esc(event.type)}</span>` +
      `<span class="muted">${esc(event.entity)} ${esc(event.entity_id || "")}</span>`;
    list.prepend(li);
  }
  while (list.children.length > 120) list.removeChild(list.lastChild);
}

function renderHealth(healthy) {
  const pill = $("#health");
  pill.textContent = healthy ? "healthy" : "unhealthy";
  pill.className = `pill ${healthy ? "healthy" : "unhealthy"}`;
}

async function refreshStatic() {
  const [goals, health] = await Promise.all([
    fetch("/api/goals").then((r) => r.json()),
    fetch("/api/health").then((r) => r.json()),
  ]);
  goalsCache = goals.goals || [];
  renderGoals(goalsCache);
  renderHealth(health.healthy);
}

function connect() {
  const source = new EventSource("/api/stream");
  source.onmessage = (message) => {
    try {
      const payload = JSON.parse(message.data);
      renderCards(payload.status);
      renderRuns(payload.status);
      renderEvents(payload.events || []);
    } catch (err) {
      console.error("bad stream payload", err);
    }
  };
  source.onerror = () => {
    $("#health").textContent = "reconnecting…";
    $("#health").className = "pill degraded";
  };
}

$("#control").addEventListener("submit", async (event) => {
  event.preventDefault();
  const body = {
    command: $("#command").value,
    kind: $("#kind").value,
    id: $("#target").value.trim(),
  };
  if (!body.id) return;
  const response = await fetch("/api/commands", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const result = await response.json();
  $("#control-result").textContent = response.ok
    ? `ok: ${body.command} ${body.id}`
    : `error: ${result.error || response.status}`;
  await refreshStatic();
});

setInterval(() => {
  $("#clock").textContent = new Date().toISOString().replace("T", " ").slice(0, 19) + "Z";
}, 1000);

refreshStatic().then(connect);