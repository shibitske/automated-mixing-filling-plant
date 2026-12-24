"use strict";

const byId = (id) => document.getElementById(id);
const views = { batches: "Batch history", alarms: "Alarms & faults", trends: "Trends" };
const phases = { 0: "Inactive", 1: "Preparation", 2: "Preparation done", 3: "Dosing / mixing", 4: "Filling", 5: "Completed" };
const outcomes = { 1: "Completed", 2: "Aborted" };
const trendGroups = {
  temperature: { unit: "°C", tags: { MixerTemp: "Mixer temperature", TempTarget: "Temperature target" } },
  dose: { unit: "L", tags: { BottleSimDeliveredL: "Delivered dose", BottleFillTargetL: "Fill target" } },
  "mixer-volume": { unit: "L", tags: { BottleStrokeStartL: "Mixer volume at fill start" } },
};
const colors = ["#087d76", "#315d9e"];
const numberFormat = new Intl.NumberFormat("en");
const dateFormat = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Riyadh", day: "2-digit", month: "short", year: "numeric",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});
const timeFormat = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Riyadh", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
const state = { view: "batches", batches: [], batchSnapshot: "", selected: null, trends: [], request: 0 };

function utcDate(value) {
  return new Date(value.replace(/(\.\d{3})\d+Z$/, "$1Z"));
}

function formattedDate(value) {
  return dateFormat.format(utcDate(value));
}

function batchKey(batch) {
  return JSON.stringify([batch.source_id, batch.batch_id, batch.started_at_utc]);
}

function formatCount(value) {
  return numberFormat.format(value);
}

function element(name, value, className) {
  const node = document.createElement(name);
  if (value !== undefined) node.textContent = value;
  if (className) node.className = className;
  return node;
}

function outcomeLabel(code) {
  return outcomes[code] ?? `Outcome ${code}`;
}

function outcomePill(code) {
  const status = { 1: "completed", 2: "aborted" }[code];
  return element("span", outcomeLabel(code), status ? `pill pill-${status}` : "pill");
}

function modeLabel(code) {
  return { 0: "Manual", 1: "Auto" }[code] ?? `Mode ${code}`;
}

async function readApi(path) {
  const response = await fetch(path, { cache: "no-store" });
  if (!response.ok) throw new Error("Could not read the selected records from the local database.");
  return response.json();
}

function renderBatchOptions(select) {
  const previous = select.value;
  const options = [new Option("All batches", "")];
  for (const batch of state.batches) {
    const archive = batch.archive_id == null ? "" : `Archive #${batch.archive_id} · `;
    options.push(new Option(`${archive}PLC #${batch.batch_id} · ${formattedDate(batch.started_at_utc)}`, batchKey(batch)));
  }
  select.replaceChildren(...options);
  if ([...select.options].some((option) => option.value === previous)) select.value = previous;
}

function renderBatches() {
  const rows = state.batches.map((batch) => {
    const row = element("tr");
    const key = batchKey(batch);
    const selected = key === state.selected;
    if (selected) row.className = "row-selected";
    const id = element("button", batch.archive_id == null ? "Open" : `#${batch.archive_id}`, "batch-button");
    id.type = "button";
    id.setAttribute("aria-pressed", String(selected));
    id.addEventListener("click", () => {
      state.selected = key;
      renderBatches();
      byId("batch-rows").querySelector('[aria-pressed="true"]')?.focus();
    });
    const firstCell = element("td");
    firstCell.append(id);
    const ended = element("td", formattedDate(batch.finished_at_utc));
    ended.title = "Riyadh time";
    const outcome = element("td");
    outcome.append(outcomePill(batch.outcome));
    row.append(firstCell, element("td", `#${batch.batch_id}`), element("td", batch.recipe_index),
      element("td", modeLabel(batch.mode)), ended, outcome);
    return row;
  });
  byId("batch-rows").replaceChildren(...rows);
  byId("batch-empty").hidden = rows.length > 0;
  byId("batch-table").hidden = rows.length === 0;
  renderDetails(state.batches.find((batch) => batchKey(batch) === state.selected));
}

function renderDetails(batch) {
  const container = byId("batch-details");
  byId("detail-title").textContent = batch?.archive_id == null ? "Batch details" : `Archive #${batch.archive_id}`;
  if (!batch) {
    container.replaceChildren(element("p", "No batch selected.", "empty"));
    return;
  }
  const items = [
    ["PLC batch", `#${batch.batch_id}`],
    ["Started", formattedDate(batch.started_at_utc)],
    ["Ended", formattedDate(batch.finished_at_utc)],
    ["Approved bottles", formatCount(batch.approved_bottle_count)],
    ["Rejected bottles", formatCount(batch.rejected_bottle_count)],
    ["Started by", batch.started_by || "—"],
    ["Aborted by", batch.aborted_by || "—"],
  ];
  const list = element("dl");
  for (const [name, value] of items) {
    const row = element("div");
    row.append(element("dt", name), element("dd", value));
    list.append(row);
  }
  const actions = element("div", undefined, "detail-actions");
  for (const view of ["alarms", "trends"]) {
    const button = element("button", view === "alarms" ? "View alarms" : "View trends", "action");
    button.type = "button";
    button.addEventListener("click", () => {
      byId(view === "alarms" ? "alarm-batch" : "trend-batch").value = batchKey(batch);
      void showView(view);
    });
    actions.append(button);
  }
  container.replaceChildren(list, actions);
}

function batchFilter(select) {
  const params = new URLSearchParams();
  if (select.value) {
    const [source, batch, started] = JSON.parse(select.value);
    params.set("source", source);
    params.set("batch", batch);
    params.set("started", started);
  }
  return params;
}

function renderAlarms(records) {
  const rows = records.map((record) => {
    const row = element("tr");
    const timestamp = element("td", formattedDate(record.occurred_at_utc));
    timestamp.title = "Riyadh time";
    const batch = record.batch_id ? `#${record.batch_id}` : "—";
    const phase = record.phase === null ? "—" : phases[record.phase] ?? record.phase;
    row.append(timestamp, element("td", record.message), element("td", batch), element("td", phase));
    return row;
  });
  byId("alarm-rows").replaceChildren(...rows);
  byId("alarm-table").hidden = rows.length === 0;
  const empty = byId("alarm-empty");
  empty.hidden = rows.length > 0;
  empty.textContent = byId("alarm-batch").value ? "No incoming alarms linked to this batch." : "No incoming alarms have been imported.";
}

function drawTrends() {
  if (state.view !== "trends" || !state.trends.length) return;
  const canvas = byId("trend-chart");
  const context = canvas.getContext("2d");
  if (!context) return;
  const group = trendGroups[byId("trend-group").value];
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  const series = Object.entries(group.tags).map(([tag, name], index) => ({
    name, color: colors[index],
    points: state.trends.filter((record) => record.tag_name === tag).map((record) => ({
      time: utcDate(record.sampled_at_utc).getTime(), value: record.value,
    })),
  }));
  const values = state.trends.map((record) => record.value);
  const minimum = Math.min(...values);
  const maximum = Math.max(...values);
  const margin = Math.max((maximum - minimum) * 0.08, 0.1);
  const start = utcDate(state.trends[0].sampled_at_utc).getTime();
  const end = utcDate(state.trends.at(-1).sampled_at_utc).getTime();
  const plot = { left: 47, right: width - 27, top: 25, bottom: height - 36 };
  const low = minimum - margin;
  const high = maximum + margin;
  const x = (time) => plot.left + (time - start) * (plot.right - plot.left) / Math.max(end - start, 1);
  const y = (value) => plot.bottom - (value - low) * (plot.bottom - plot.top) / (high - low);
  context.font = '12px "Segoe UI", system-ui, sans-serif';
  context.fillStyle = "#526777";
  context.fillText(group.unit, 3, 14);
  context.textAlign = "right";
  context.textBaseline = "middle";
  for (let i = 0; i <= 4; i += 1) {
    const value = low + (high - low) * i / 4;
    const rowY = y(value);
    context.strokeStyle = "#dce5eb";
    context.beginPath();
    context.moveTo(plot.left, rowY);
    context.lineTo(plot.right, rowY);
    context.stroke();
    context.fillText(value.toFixed(maximum - minimum >= 10 ? 0 : 2), plot.left - 7, rowY);
  }
  context.textAlign = "center";
  const tickCount = width > 650 ? 6 : 3;
  for (let i = 0; i <= tickCount; i += 1) {
    const time = start + (end - start) * i / tickCount;
    context.fillText(timeFormat.format(time), x(time), plot.bottom + 15);
    if (start === end) break;
  }
  const legend = [];
  for (const { name, color, points } of series) {
    if (points.length === 0) continue;
    context.strokeStyle = color;
    context.fillStyle = color;
    context.lineWidth = 2;
    context.beginPath();
    let previous = null;
    for (const point of points) {
      if (!previous || point.time - previous.time > 30_000) context.moveTo(x(point.time), y(point.value));
      else context.lineTo(x(point.time), y(point.value));
      previous = point;
    }
    context.stroke();
    context.beginPath();
    context.arc(x(previous.time), y(previous.value), 3, 0, Math.PI * 2);
    context.fill();
    const entry = element("span");
    entry.append(element("i"), document.createTextNode(`${name} · ${numberFormat.format(previous.value)} ${group.unit}`));
    entry.firstChild.style.backgroundColor = color;
    legend.push(entry);
  }
  byId("trend-legend").replaceChildren(...legend);
  canvas.setAttribute("aria-label", `${group.unit} readings from ${formattedDate(state.trends[0].sampled_at_utc)} to ${formattedDate(state.trends.at(-1).sampled_at_utc)}, Riyadh time.`);
}

function renderTrends(records) {
  state.trends = records;
  byId("chart-area").hidden = records.length === 0;
  const empty = byId("trend-empty");
  empty.hidden = records.length > 0;
  empty.textContent = byId("trend-batch").value ? "No trend samples linked to this batch." : "No samples have been imported for this measurement.";
  requestAnimationFrame(drawTrends);
}

async function reloadView() {
  const request = ++state.request;
  const view = state.view;
  byId("error").hidden = true;
  try {
    if (view === "alarms") {
      const data = await readApi(`/api/alarms?${batchFilter(byId("alarm-batch"))}`);
      if (request === state.request) renderAlarms(data);
    } else if (view === "trends") {
      const params = batchFilter(byId("trend-batch"));
      params.set("group", byId("trend-group").value);
      const data = await readApi(`/api/trends?${params}`);
      if (request === state.request) renderTrends(data);
    }
  } catch (error) {
    if (request === state.request) showError(error);
  }
}

async function showView(view) {
  state.view = view;
  byId("page-title").textContent = views[view];
  for (const key of Object.keys(views)) {
    byId(`view-${key}`).hidden = key !== view;
    document.querySelector(`[data-view="${key}"]`).setAttribute("aria-current", key === view ? "page" : "false");
  }
  if (view === "trends") renderTrends([]);
  await reloadView();
}

function showError(error) {
  const message = byId("error");
  message.textContent = error.message;
  message.hidden = false;
}

async function refresh() {
  const button = byId("refresh");
  if (button.disabled) return;
  button.disabled = true;
  try {
    const history = await readApi("/api/history");
    for (const [key, count] of Object.entries(history.counts)) {
      byId(`count-${key}`).textContent = formatCount(count);
    }
    const snapshot = JSON.stringify(history.batches);
    if (snapshot !== state.batchSnapshot) {
      state.batches = history.batches;
      state.batchSnapshot = snapshot;
      if (!state.batches.some((batch) => batchKey(batch) === state.selected)) {
        state.selected = state.batches.length ? batchKey(state.batches[0]) : null;
      }
      renderBatchOptions(byId("alarm-batch"));
      renderBatchOptions(byId("trend-batch"));
      renderBatches();
    }
    await reloadView();
  } catch (error) {
    showError(error);
  } finally {
    button.disabled = false;
  }
}

for (const button of document.querySelectorAll("nav [data-view]")) {
  button.addEventListener("click", () => void showView(button.dataset.view));
}
for (const id of ["alarm-batch", "trend-batch", "trend-group"]) {
  byId(id).addEventListener("change", () => void reloadView());
}
byId("refresh").addEventListener("click", () => void refresh());
window.addEventListener("resize", drawTrends);
window.setInterval(() => {
  if (document.visibilityState === "visible") void refresh();
}, 5000);
void refresh();
