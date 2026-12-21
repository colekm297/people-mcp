import { renderChart } from "./charts.js";

const DEFAULT_FILTERS = { window: "13m", department: "", major_function: "", workforce_cut: "" };

const state = {
  tab: "chat",
  roleId: "enterprise_analyst",
  roles: [],
  sessionId: null,
  history: [],
  sessions: [],
  pins: [],
  pinnedVisualIds: new Map(), // visualId -> pinId
  catalog: null,
  filters: { ...DEFAULT_FILTERS },
  libraryTab: "basics",
  orderNote: "",
  busy: false,
};

const $ = (id) => document.getElementById(id);

const els = {
  body: document.body,
  bar: $("bar"),
  seg: $("seg"),
  tabBtns: Array.from(document.querySelectorAll(".tab-btn")),
  viewChat: $("view-chat"),
  viewDashboard: $("view-dashboard"),
  roleSelect: $("role-select"),
  roleFull: $("role-full"),
  roleShort: $("role-short"),
  scopeNote: $("scope-note"),
  emptyState: $("empty-state"),
  messages: $("messages"),
  tray: $("tray"),
  composerForm: $("composer-form"),
  composerInput: $("composer-input"),
  sendBtn: $("send-btn"),
  micBtn: $("mic-btn"),
  libraryBtn: $("library-btn"),
  metricsBtn: $("metrics-btn"),
  filterTags: $("filter-tags"),
  pinCount: $("pin-count"),
  dashboardGov: $("dashboard-gov"),
  dashboardScope: $("dashboard-scope"),
  dashboardPins: $("dashboard-pins"),
  dashboardEmpty: $("dashboard-empty"),
  dashboardGrid: $("dashboard-grid"),
  gotoChatBtn: $("goto-chat-btn"),
  historyToggle: $("history-toggle"),
  historyPanel: $("history-panel"),
  historyClose: $("history-close"),
  newChatBtn: $("new-chat-btn"),
  sessionList: $("session-list"),
  sessionEmpty: $("session-empty"),
  filterToggle: $("filter-toggle"),
  filterPanel: $("filter-panel"),
  filterClose: $("filter-close"),
  filterDot: $("filter-dot"),
  fWindow: $("f-window"),
  fDepartment: $("f-department"),
  fFunction: $("f-function"),
  fCut: $("f-cut"),
  fLock: $("f-lock"),
  filterReset: $("filter-reset"),
  panelScrim: $("panel-scrim"),
  library: $("library"),
  libraryScrim: $("library-scrim"),
  libraryTabs: $("library-tabs"),
  libraryBody: $("library-body"),
  libraryClose: $("library-close"),
  drawer: $("detail-drawer"),
  drawerScrim: $("drawer-scrim"),
  drawerTitle: $("drawer-title"),
  drawerBody: $("drawer-body"),
  drawerClose: $("drawer-close"),
  tooltip: $("chart-tooltip"),
};

const icon = (name, cls = "ic") => `<svg class="${cls}" aria-hidden="true"><use href="#${name}"/></svg>`;

/* A soft green wash spreads from the finger on press (the approved OptionRow feel). */
function inkPress(node) {
  node.addEventListener("pointerdown", (ev) => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const box = node.getBoundingClientRect();
    const dot = document.createElement("span");
    dot.className = "ink";
    dot.style.left = `${ev.clientX - box.left}px`;
    dot.style.top = `${ev.clientY - box.top}px`;
    node.prepend(dot);
    const scale = Math.max(box.width, box.height) / 12;
    const grow = dot.animate([{ transform: "scale(.4)", opacity: 0 }, { transform: `scale(${scale})`, opacity: 1 }], {
      duration: 420,
      easing: "cubic-bezier(0.16, 1, 0.3, 1)",
      fill: "forwards",
    });
    const done = () => {
      node.removeEventListener("pointerup", done);
      node.removeEventListener("pointerleave", done);
      node.removeEventListener("pointercancel", done);
      grow.finished.catch(() => {}).finally(() => {
        dot.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 220, fill: "forwards" }).finished.then(() => dot.remove()).catch(() => dot.remove());
      });
    };
    node.addEventListener("pointerup", done);
    node.addEventListener("pointerleave", done);
    node.addEventListener("pointercancel", done);
  });
}

function clockTime(d = new Date()) {
  return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }).toLowerCase().replace(/\s+/g, " ");
}

/* --- SAFE LIGHTWEIGHT MARKDOWN RENDERER --- */

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function inlineMd(text) {
  let out = escapeHtml(text);
  out = out.replace(/`([^`]+)`/g, "<code>$1</code>");
  out = out.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
  out = out.replace(/(^|[^*\w])\*(?!\s)([^*]+?)\*(?!\w)/g, "$1<em>$2</em>");
  out = out.replace(/(^|[^\w])_(?!\s)([^_]+?)_(?!\w)/g, "$1<em>$2</em>");
  return out;
}

function renderMarkdown(md) {
  const lines = String(md || "").split("\n");
  const html = [];
  let list = null; // "ul" | "ol"
  const closeList = () => {
    if (list) html.push(`</${list}>`);
    list = null;
  };
  const openList = (kind) => {
    if (list === kind) return;
    closeList();
    html.push(`<${kind}>`);
    list = kind;
  };
  for (const raw of lines) {
    const line = raw.trim();
    if (!line) {
      closeList();
      continue;
    }
    const heading = line.match(/^#{1,4}\s+(.+)$/);
    const bullet = line.match(/^[-*\u2022]\s+(.+)$/);
    const numbered = line.match(/^\d+[.)]\s+(.+)$/);
    if (heading) {
      closeList();
      html.push(`<h4 class="prose-h">${inlineMd(heading[1].replace(/\s*#+\s*$/, ""))}</h4>`);
    } else if (bullet) {
      openList("ul");
      html.push(`<li>${inlineMd(bullet[1])}</li>`);
    } else if (numbered) {
      openList("ol");
      html.push(`<li>${inlineMd(numbered[1])}</li>`);
    } else {
      closeList();
      html.push(`<p>${inlineMd(line)}</p>`);
    }
  }
  closeList();
  return html.join("");
}

/* --- TABLE FORMATTING & CSV EXPORT --- */

function formatCell(val, fmt) {
  if (val === "REDACTED") return { text: "REDACTED", cls: "cell-redacted" };
  if (val === null || val === undefined) return { text: "n/a", cls: "cell-suppressed" };
  if (fmt === "int") return { text: Math.round(Number(val)).toLocaleString(), cls: "" };
  if (fmt === "usd") return { text: `$${Math.round(Number(val)).toLocaleString()}`, cls: "" };
  if (fmt === "pct") return { text: `${Number(val).toFixed(1)}%`, cls: "" };
  if (fmt === "ratio") return { text: `${Number(val).toFixed(2)}x`, cls: "" };
  if (fmt === "score") return { text: Number(val).toFixed(2), cls: "" };
  return { text: String(val), cls: "" };
}

function downloadCsv(visual) {
  const cols = visual.columns || [];
  const rows = visual.rows || [];
  const esc = (v) => {
    const s = v === null || v === undefined ? "" : String(v);
    return /[",\n]/.test(s) ? `"${s.replaceAll('"', '""')}"` : s;
  };
  const csvLines = [
    cols.map((c) => esc(c.label)).join(","),
    ...rows.map((r) => cols.map((c) => esc(r[c.key])).join(",")),
  ];
  const blob = new Blob([csvLines.join("\n")], { type: "text/csv;charset=utf-8;" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${(visual.title || "people-analytics").toLowerCase().replace(/[^a-z0-9]+/g, "-")}.csv`;
  a.click();
  URL.revokeObjectURL(a.href);
}

function cellText(row, col) {
  const { text } = formatCell(row[col.key], col.format);
  return row.suppressed && col.format !== "text" && row[col.key] === null ? "Suppressed (n < 5)" : text;
}

function buildSortableTable(container, visual) {
  const cols = visual.columns || [];
  const allRows = [...(visual.rows || [])];
  const filterable = allRows.length > 8;
  let sortCol = null;
  let sortAsc = false;
  let query = "";

  container.innerHTML = "";

  const toolbar = document.createElement("div");
  toolbar.className = `table-toolbar${filterable ? " has-filter" : ""}`;
  let countEl = null;
  if (filterable) {
    const input = document.createElement("input");
    input.type = "search";
    input.className = "table-filter";
    input.placeholder = "Filter rows...";
    input.setAttribute("aria-label", "Filter rows");
    input.autocomplete = "off";
    input.addEventListener("input", () => {
      query = input.value.trim().toLowerCase();
      paint();
    });
    toolbar.appendChild(input);
    countEl = document.createElement("span");
    countEl.className = "table-count";
    countEl.setAttribute("aria-live", "polite");
    toolbar.appendChild(countEl);
  }

  // Phone only: header cells are hidden there, so sorting moves into a select.
  const sortSelect = document.createElement("select");
  sortSelect.className = "table-sort";
  sortSelect.setAttribute("aria-label", "Sort rows");
  sortSelect.innerHTML = `<option value="">Sort: original order</option>`;
  cols.forEach((col, i) => {
    const opt = document.createElement("option");
    opt.value = String(i);
    opt.textContent = `Sort: ${col.label}`;
    sortSelect.appendChild(opt);
  });
  sortSelect.addEventListener("change", () => {
    if (sortSelect.value === "") {
      sortCol = null;
    } else {
      const col = cols[Number(sortSelect.value)];
      sortCol = col.key;
      sortAsc = col.format === "text";
    }
    paint();
  });
  toolbar.appendChild(sortSelect);
  container.appendChild(toolbar);

  const scroll = document.createElement("div");
  scroll.className = "table-scroll";
  const table = document.createElement("table");
  table.className = "data-table";
  scroll.appendChild(table);
  container.appendChild(scroll);

  function compare(col) {
    return (a, b) => {
      const av = a[col.key];
      const bv = b[col.key];
      if (av === bv) return 0;
      if (av === null || av === undefined || av === "REDACTED") return 1;
      if (bv === null || bv === undefined || bv === "REDACTED") return -1;
      if (col.format === "text") return sortAsc ? String(av).localeCompare(String(bv)) : String(bv).localeCompare(String(av));
      return sortAsc ? Number(av) - Number(bv) : Number(bv) - Number(av);
    };
  }

  function visibleRows() {
    let rows = allRows;
    if (query) {
      const tokens = query.split(/\s+/).filter(Boolean);
      rows = rows.filter((row) => {
        const hay = cols.map((c) => `${cellText(row, c)} ${row[c.key] ?? ""}`).join(" ").toLowerCase();
        return tokens.every((t) => hay.includes(t));
      });
    }
    const col = cols.find((c) => c.key === sortCol);
    return col ? [...rows].sort(compare(col)) : rows;
  }

  function toggleSort(col) {
    if (sortCol === col.key) sortAsc = !sortAsc;
    else {
      sortCol = col.key;
      sortAsc = col.format === "text";
    }
    sortSelect.value = String(cols.indexOf(col));
    paint();
  }

  function paint() {
    const rows = visibleRows();
    if (countEl) countEl.textContent = query ? `${rows.length} of ${allRows.length} rows` : `${allRows.length} rows`;
    table.innerHTML = "";
    const thead = document.createElement("thead");
    const trHead = document.createElement("tr");
    cols.forEach((col) => {
      const th = document.createElement("th");
      if (col.format !== "text") th.classList.add("is-num");
      const arrow = sortCol === col.key ? (sortAsc ? " ↑" : " ↓") : "";
      th.textContent = `${col.label}${arrow}`;
      th.tabIndex = 0;
      th.setAttribute("aria-sort", sortCol === col.key ? (sortAsc ? "ascending" : "descending") : "none");
      th.addEventListener("click", () => toggleSort(col));
      th.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          toggleSort(col);
        }
      });
      trHead.appendChild(th);
    });
    thead.appendChild(trHead);
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    if (!rows.length) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = Math.max(cols.length, 1);
      td.className = "cell-empty";
      td.textContent = "No rows match that filter.";
      tr.appendChild(td);
      tbody.appendChild(tr);
    }
    rows.forEach((row) => {
      const tr = document.createElement("tr");
      cols.forEach((col, ci) => {
        const td = document.createElement("td");
        if (col.format !== "text") td.classList.add("is-num");
        if (ci === 0) td.classList.add("is-lead");
        td.dataset.label = col.label;
        const { cls } = formatCell(row[col.key], col.format);
        td.textContent = cellText(row, col);
        if (cls) td.classList.add(cls);
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
  }
  paint();
}

/* --- VISUAL CARD RENDERING (Charts & Tables ONLY get a Pin button) --- */

function actionButton({ iconName, long, short = null, label = null, cls = "" }) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = `btn-pin ${cls}`.trim();
  const shortHtml = short === null ? "" : `<span class="lbl-short">${escapeHtml(short)}</span>`;
  const longHtml = long ? `<span class="${short === null ? "" : "lbl-long"}">${escapeHtml(long)}</span>` : "";
  b.innerHTML = `${icon(iconName)}${longHtml}${shortHtml}`;
  if (!long && !short) b.classList.add("is-icon");
  if (label) {
    b.setAttribute("aria-label", label);
    b.title = label;
  }
  return b;
}

function setPinLook(btn, pinned) {
  btn.classList.toggle("is-pinned", pinned);
  btn.innerHTML = pinned
    ? `${icon("i-check")}<span>Pinned</span>`
    : `${icon("i-pin")}<span class="lbl-long">Pin to Dashboard</span><span class="lbl-short">Pin</span>`;
  btn.setAttribute("aria-pressed", pinned ? "true" : "false");
  btn.title = pinned ? "Unpin from Dashboard" : "Pin to Dashboard";
}

function createVisualCard(visual, { question = "", provenance = {}, mode = "chat", pinId = null, accessDenied = false, accessDeniedReason = null, reorder = null }) {
  // Only charts and tables become cards (and are pinnable). Anything else is prose.
  if (!visual || (visual.kind !== "chart" && visual.kind !== "table")) return null;
  const card = document.createElement("div");
  card.className = "visual-card";
  if (mode === "dashboard" && visual.kind === "table") card.classList.add("is-wide");

  const head = document.createElement("div");
  head.className = "visual-head";

  const titles = document.createElement("div");
  titles.className = "visual-titles";
  const h3 = document.createElement("h3");
  h3.className = "visual-title";
  // keep hyphenated words like "Take-up" whole when the title wraps
  h3.textContent = String(visual.title || "Result").replace(/(\w)-(\w)/g, "$1\u2011$2");
  titles.appendChild(h3);
  if (visual.subtitle) {
    const sub = document.createElement("p");
    sub.className = "visual-subtitle";
    sub.textContent = visual.subtitle;
    titles.appendChild(sub);
  }
  head.appendChild(titles);

  const actions = document.createElement("div");
  actions.className = "visual-actions";

  if (mode === "chat") {
    const pinBtn = document.createElement("button");
    pinBtn.type = "button";
    pinBtn.className = "btn-pin";
    setPinLook(pinBtn, state.pinnedVisualIds.has(visual.id));
    pinBtn.addEventListener("click", async () => {
      const currentPin = state.pinnedVisualIds.get(visual.id);
      pinBtn.disabled = true;
      try {
        if (currentPin) {
          await unpinItem(currentPin, visual.id);
          setPinLook(pinBtn, false);
        } else {
          const created = await pinItem(visual, question, provenance);
          state.pinnedVisualIds.set(visual.id, created.id);
          setPinLook(pinBtn, true);
        }
      } catch {
        pinBtn.title = "Could not reach the server. Try again.";
      } finally {
        pinBtn.disabled = false;
      }
    });
    actions.appendChild(pinBtn);
  } else if (mode === "dashboard" && pinId) {
    if (reorder && reorder.total > 1) {
      [
        ["i-up", "Move up", -1, reorder.index === 0],
        ["i-down", "Move down", 1, reorder.index === reorder.total - 1],
      ].forEach(([iconName, label, delta, disabled]) => {
        const b = actionButton({ iconName, label, cls: "reorder-btn" });
        b.disabled = disabled;
        b.dataset.delta = String(delta);
        b.addEventListener("click", () => reorder.onMove(delta));
        actions.appendChild(b);
      });
    }
    const detBtn = actionButton({ iconName: "i-ledger", long: "Details", label: "How this was calculated" });
    detBtn.addEventListener("click", () => openProvenanceDrawer(provenance, detBtn));
    actions.appendChild(detBtn);

    const unpinBtn = actionButton({ iconName: "i-x", long: "Unpin" });
    unpinBtn.addEventListener("click", async () => {
      unpinBtn.disabled = true;
      await unpinItem(pinId, visual.id);
      await loadAndRenderDashboard();
    });
    actions.appendChild(unpinBtn);
  }

  if (visual.kind === "table" && !accessDenied) {
    const csvBtn = actionButton({ iconName: "i-save", long: "CSV", label: "Download as CSV" });
    csvBtn.addEventListener("click", () => downloadCsv(visual));
    actions.prepend(csvBtn);
  }

  head.appendChild(actions);
  card.appendChild(head);

  if (accessDenied) {
    const denied = document.createElement("div");
    denied.className = "pin-denied";
    denied.innerHTML = `${icon("i-lock")}<p><strong>Blocked under this role.</strong> ${escapeHtml(accessDeniedReason || "Outside your active security scope.")}</p>`;
    card.appendChild(denied);
    return card;
  }

  const body = document.createElement("div");
  body.className = "visual-body";
  card.appendChild(body);
  if (visual.kind === "chart") renderChart(body, visual, els.tooltip);
  else buildSortableTable(body, visual);
  return card;
}

/* --- DETAIL: right panel on desktop, sheet on a phone (R3 / R39) --- */

let drawerReturn = null;

function showDrawer(title, trigger) {
  drawerReturn = trigger || document.activeElement;
  els.drawerTitle.textContent = title;
  els.drawerBody.scrollTop = 0;
  els.drawer.inert = false;
  els.drawer.classList.add("is-open");
  els.drawerScrim.classList.add("is-open");
  els.drawerClose.focus({ preventScroll: true });
}

function closeDrawer() {
  if (!els.drawer.classList.contains("is-open")) return;
  els.drawer.classList.remove("is-open");
  els.drawerScrim.classList.remove("is-open");
  els.drawer.inert = true;
  if (drawerReturn && document.contains(drawerReturn)) drawerReturn.focus({ preventScroll: true });
  drawerReturn = null;
}

function openMetricsDrawer(trigger) {
  const cat = state.catalog;
  els.drawerBody.innerHTML = "";
  if (!cat || !(cat.categories || []).length) {
    const p = document.createElement("p");
    p.textContent = "The metric catalog is not available right now.";
    els.drawerBody.appendChild(p);
    showDrawer("Metrics", trigger);
    return;
  }
  const caveats = cat.caveats || {};
  (cat.categories || []).forEach((c) => {
    const section = document.createElement("section");
    section.className = "cat-section";
    const h = document.createElement("h3");
    h.className = "cat-name";
    h.textContent = c.name;
    section.appendChild(h);
    if (c.description) {
      const d = document.createElement("p");
      d.className = "cat-desc";
      d.textContent = c.description;
      section.appendChild(d);
    }
    (c.metrics || []).forEach((m) => {
      const row = document.createElement("div");
      row.className = "metric-row";
      const name = document.createElement("p");
      name.className = "metric-name";
      name.textContent = m.name;
      row.appendChild(name);
      const def = document.createElement("p");
      def.textContent = m.definition || "";
      row.appendChild(def);
      const facts = [
        ["Denominator", m.denominator],
        ["Source", m.source],
      ];
      (m.caveats || []).forEach((id) => {
        if (caveats[id]) facts.push(["Caveat", caveats[id]]);
      });
      facts.forEach(([label, text]) => {
        if (!text) return;
        const f = document.createElement("p");
        f.className = "metric-fact";
        const b = document.createElement("strong");
        b.textContent = `${label}: `;
        f.appendChild(b);
        f.appendChild(document.createTextNode(text));
        row.appendChild(f);
      });
      const ask = document.createElement("button");
      ask.type = "button";
      ask.className = "link-btn";
      ask.innerHTML = `${icon("i-ask")}<span>Ask about this</span>`;
      ask.setAttribute("aria-label", `Ask about ${m.name}`);
      ask.addEventListener("click", () => {
        drawerReturn = null;
        closeDrawer();
        switchTab("chat");
        sendMessage(`Tell me about ${m.name}`);
      });
      row.appendChild(ask);
      section.appendChild(row);
    });
    els.drawerBody.appendChild(section);
  });
  showDrawer("Metrics", trigger);
}

function section(title, html) {
  return `<div class="detail-section"><h3>${escapeHtml(title)}</h3>${html}</div>`;
}

function openProvenanceDrawer(prov, trigger) {
  const p = prov || {};
  const list = (items) => `<ul>${items.map((d) => `<li>${escapeHtml(d)}</li>`).join("")}</ul>`;
  const tools = (p.tools_called || []).filter(Boolean);
  const summaries = (p.tool_summaries || []).filter((t) => t && t.name);
  const clean = (t) => String(t ?? "").replace(/\s*\u00b7\s*/g, ", ");
  const sqlRan = (p.sql_executed || []).map((q) => (typeof q === "string" ? q : q && (q.sql || q.query))).filter(Boolean);
  const parts = [
    section("Analytics layer", `<p>${escapeHtml(p.engine_layer || "Pre-aggregated cube")}</p>`),
    section("Asked as", `<p>${escapeHtml(p.role_scope || activeRole()?.scope_summary || "Enterprise Analyst")}</p>`),
  ];
  if (summaries.length) {
    parts.push(section("Tools called", `<ul class="tool-steps">${summaries.map((t) => `<li><code>${escapeHtml(t.name)}</code> ${escapeHtml(clean(t.summary))}</li>`).join("")}</ul>`));
  } else if (tools.length) {
    parts.push(section("Tools called", `<div class="tool-list">${tools.map((t) => `<code>${escapeHtml(t)}</code>`).join("")}</div>`));
  }
  parts.push(
    section(
      "Privacy checks",
      `<p>Pay redacted: <strong>${p.pay_redacted ? "Yes" : "No"}</strong><br>Small cells suppressed (n &lt; 5): <strong>${Number(p.cells_suppressed || 0)}</strong></p>`
    )
  );
  if (p.fallback_note) parts.push(section("Hierarchical driver fallback", `<div class="detail-box">${escapeHtml(p.fallback_note)}</div>`));
  if ((p.datasets || []).length) parts.push(section("Public datasets joined", list(p.datasets)));
  if (sqlRan.length) parts.push(section("SQL executed", sqlRan.map((q) => `<div class="detail-box">${escapeHtml(q)}</div>`).join("")));
  else if (p.sql_preview) parts.push(section("What ran", `<div class="detail-box">${escapeHtml(clean(p.sql_preview))}</div>`));
  const model = [];
  if (p.llm_mode) model.push(`Mode: ${p.llm_mode}`);
  if (p.model || p.llm_model) model.push(`Model: ${p.model || p.llm_model}`);
  const cost = p.turn_cost_usd ?? p.cost_usd;
  if (cost != null && Number.isFinite(Number(cost))) model.push(`Cost of this answer: $${Number(cost).toFixed(4)}`);
  if (p.api_rounds) model.push(`Model rounds: ${Number(p.api_rounds)}`);
  if (p.latency_ms != null && Number.isFinite(Number(p.latency_ms))) model.push(`Time: ${(Number(p.latency_ms) / 1000).toFixed(1)}s`);
  if (model.length) parts.push(section("Model", `<p>${model.map(escapeHtml).join("<br>")}</p>`));
  if ((p.caveats || []).length) parts.push(section("Known data caveats", list(p.caveats)));
  els.drawerBody.innerHTML = parts.join("");
  showDrawer("How this was calculated", trigger);
}

/* --- API CALLS --- */

async function pinItem(visual, question, provenance) {
  const res = await fetch("api/pins", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ visual, role_id: state.roleId, question, provenance }),
  });
  if (!res.ok) throw new Error("Failed to pin visual");
  const data = await res.json();
  await refreshPinCount();
  return data.pin;
}

async function unpinItem(pinId, visualId) {
  await fetch(`api/pins/${encodeURIComponent(pinId)}`, { method: "DELETE" });
  if (visualId) state.pinnedVisualIds.delete(visualId);
  await refreshPinCount();
}

function syncPinnedIds() {
  state.pinnedVisualIds = new Map(state.pins.filter((p) => p.visual && p.visual.id).map((p) => [p.visual.id, p.id]));
}

function paintPinCount() {
  els.pinCount.textContent = String(state.pins.length);
  els.pinCount.hidden = state.pins.length === 0;
  placeSeg();
}

async function refreshPinCount() {
  try {
    const res = await fetch("api/pins");
    if (!res.ok) return;
    const data = await res.json();
    state.pins = data.pins || [];
    syncPinnedIds();
    paintPinCount();
  } catch {
    /* the count waits for the next answer */
  }
}

let dashboardToken = 0;

function activeRole() {
  return state.roles.find((r) => r.id === state.roleId) || null;
}

function roleScopeName(role) {
  const m = /\(([^)]+)\)/.exec((role && role.short_label) || "");
  return m ? m[1] : (role && role.short_label) || "";
}

function shortRoleName(role) {
  if (!role) return "";
  const m = /\(([^)]+)\)/.exec(role.short_label || "");
  if (m) return m[1];
  return String(role.short_label || role.label || "").split(/\s+/).pop() || "";
}

function paintRole() {
  const role = activeRole();
  if (!role) return;
  els.roleFull.textContent = role.short_label;
  els.roleShort.textContent = shortRoleName(role);
  placeSeg();
}

function renderGovernance() {
  const pins = state.pins;
  const role = activeRole();
  els.dashboardScope.innerHTML = role ? `<strong>${escapeHtml(role.label)}</strong>, ${escapeHtml(role.scope_summary)}` : "";
  els.dashboardGov.hidden = !pins.length;
  if (!pins.length || !role) {
    els.dashboardPins.hidden = true;
    els.dashboardPins.textContent = "";
    return;
  }
  const n = pins.length;
  const parts = [`${n} pinned ${n === 1 ? "item" : "items"}, re-checked for this role`];
  const denied = pins.filter((p) => p.access_denied);
  const payBlocked = denied.filter((p) => /pay|compensation|salary/i.test(p.access_denied_reason || "")).length;
  const scopeBlocked = denied.length - payBlocked;
  const rescoped = pins.filter((p) => !p.access_denied && p.pinned_role_id && p.pinned_role_id !== state.roleId).length;
  if (role.id !== "enterprise_analyst" && rescoped) parts.push(`${rescoped} re-scoped to ${roleScopeName(role)}`);
  if (payBlocked) parts.push(`${payBlocked} blocked by pay policy`);
  if (scopeBlocked) parts.push(`${scopeBlocked} blocked by access scope`);
  if (state.orderNote) parts.push(state.orderNote);
  els.dashboardPins.textContent = parts.join(" | ");
  els.dashboardPins.hidden = false;
}

function renderDashboardPins() {
  const pins = state.pins;
  els.dashboardGrid.innerHTML = "";
  els.dashboardEmpty.hidden = pins.length > 0;
  renderGovernance();
  pins.forEach((pin, index) => {
    const card = createVisualCard(pin.visual, {
      question: pin.question,
      provenance: pin.provenance,
      mode: "dashboard",
      pinId: pin.id,
      accessDenied: Boolean(pin.access_denied),
      accessDeniedReason: pin.access_denied_reason,
      reorder: { index, total: pins.length, onMove: (delta) => movePin(pin.id, delta) },
    });
    if (!card) return;
    card.dataset.pinId = pin.id;
    els.dashboardGrid.appendChild(card);
  });
}

async function movePin(pinId, delta) {
  const i = state.pins.findIndex((p) => p.id === pinId);
  const j = i + delta;
  if (i < 0 || j < 0 || j >= state.pins.length) return;
  [state.pins[i], state.pins[j]] = [state.pins[j], state.pins[i]];
  state.orderNote = "";
  renderDashboardPins();
  const moved = els.dashboardGrid.querySelector(`[data-pin-id="${CSS.escape(pinId)}"]`);
  if (moved) {
    const buttons = Array.from(moved.querySelectorAll(".reorder-btn"));
    const target = buttons.find((b) => b.dataset.delta === String(delta));
    (target && !target.disabled ? target : buttons.find((b) => !b.disabled))?.focus({ preventScroll: true });
    moved.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
  try {
    const res = await fetch("api/pins/reorder", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pin_ids: state.pins.map((p) => p.id) }),
    });
    if (!res.ok) state.orderNote = "Order not saved";
  } catch {
    state.orderNote = "Order not saved";
  }
  renderGovernance();
}

async function loadAndRenderDashboard() {
  const token = ++dashboardToken;
  renderGovernance();
  let data;
  try {
    const res = await fetch("api/pins/refresh", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ role_id: state.roleId }),
    });
    if (!res.ok || token !== dashboardToken) return;
    data = await res.json();
  } catch {
    return;
  }
  if (token !== dashboardToken) return;
  state.pins = data.pins || [];
  state.orderNote = "";
  syncPinnedIds();
  paintPinCount();
  renderDashboardPins();
}

/* --- CHAT FLOW --- */

function thinkingNode() {
  const node = document.createElement("div");
  node.className = "turn-loading";
  node.setAttribute("role", "status");
  node.innerHTML = `<svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 6.600c0-.9.6-1.500 1.500-1.500h11c.9 0 1.500.6 1.500 1.500v8c0 .9-.6 1.500-1.500 1.500h-6.200l-3.900 3.200v-3.200h-.9c-.9 0-1.500-.6-1.500-1.500z"/><path class="dot" d="M8.800 10.700h.01"/><path class="dot" d="M12 10.700h.01"/><path class="dot" d="M15.200 10.700h.01"/></svg><span>Analyzing workforce data</span><span class="secs"></span>`;
  const secs = node.querySelector(".secs");
  const started = performance.now();
  const timer = setInterval(() => {
    const s = Math.floor((performance.now() - started) / 1000);
    secs.textContent = s >= 2 ? `${s}s` : "";
  }, 500);
  node.stop = () => clearInterval(timer);
  return node;
}

function noticeNode(text) {
  const div = document.createElement("div");
  div.className = "access-notice";
  div.innerHTML = `${icon("i-lock")}<div class="turn-prose">${renderMarkdown(text)}</div>`;
  return div;
}

function userNode(text) {
  const div = document.createElement("div");
  div.className = "turn-user";
  div.textContent = text;
  return div;
}

/* One answer, live or restored from history: prose, chart and table cards, the calculation link, follow-ups. */
function appendAssistantTurn(data, question, { when = new Date(), followups = true } = {}) {
  const turn = document.createElement("article");
  turn.className = "turn-assistant";

  const mark = document.createElement("p");
  mark.className = "turn-mark";
  mark.innerHTML = `${icon("m-pa", "brand-mark")}<span class="mk">Answered ${escapeHtml(clockTime(when))}</span>`;
  turn.appendChild(mark);

  if (String(data.answer_markdown || "").trim()) {
    if (data.access_denied) {
      turn.appendChild(noticeNode(data.answer_markdown));
    } else {
      const prose = document.createElement("div");
      prose.className = "turn-prose";
      prose.innerHTML = renderMarkdown(data.answer_markdown);
      turn.appendChild(prose);
    }
  }

  const cards = (data.visuals || [])
    .map((vis) => createVisualCard(vis, { question, provenance: data.provenance, mode: "chat" }))
    .filter(Boolean);
  if (!cards.length) turn.classList.add("is-prose-only");

  const footer = document.createElement("div");
  footer.className = "turn-footer";

  const visualSlot = document.createElement("div");
  visualSlot.className = "visual-slot";

  const vctx = data.visual_context || null;
  if (vctx && !data.access_denied && !cards.some((c) => c.querySelector(".chart-box"))) {
    const vizBtn = document.createElement("button");
    vizBtn.type = "button";
    vizBtn.className = "viz-btn";
    vizBtn.innerHTML = `${icon("m-pa", "ic")}<span>Visualize this</span>`;
    vizBtn.addEventListener("click", async () => {
      vizBtn.disabled = true;
      vizBtn.querySelector("span").textContent = "Building chart...";
      try {
        const res = await fetch("api/visualize", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            role_id: state.roleId,
            question,
            visual_context: vctx,
            session_id: data.session_id || state.sessionId,
            message_id: data.message_id || null,
          }),
        });
        const payload = await res.json();
        if (!res.ok || !payload.visual) {
          throw new Error(payload.error || "Unable to visualize this answer.");
        }
        const newCard = createVisualCard(payload.visual, {
          question,
          provenance: data.provenance,
          mode: "chat",
        });
        if (newCard) {
          turn.classList.remove("is-prose-only");
          visualSlot.appendChild(newCard);
          vizBtn.remove();
          newCard.scrollIntoView({ block: "nearest", behavior: "smooth" });
        }
      } catch (err) {
        vizBtn.disabled = false;
        vizBtn.querySelector("span").textContent = "Visualize this";
        const note = document.createElement("p");
        note.className = "viz-err";
        note.textContent = err.message || "Could not build chart.";
        visualSlot.appendChild(note);
      }
    });
    footer.appendChild(vizBtn);
  }

  if (vctx && !data.access_denied) {
    const csvBtn = document.createElement("button");
    csvBtn.type = "button";
    csvBtn.className = "quiet-btn";
    csvBtn.innerHTML = `${icon("i-save")}<span>CSV</span>`;
    csvBtn.title = "Download data as CSV";
    csvBtn.addEventListener("click", async () => {
      try {
        const res = await fetch("api/export-csv", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ role_id: state.roleId, visual_context: vctx }),
        });
        if (!res.ok) return;
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        const cd = res.headers.get("Content-Disposition") || "";
        const m = cd.match(/filename="([^"]+)"/);
        a.download = m ? m[1] : "federal-workforce-data.csv";
        a.click();
        URL.revokeObjectURL(url);
      } catch {}
    });
    footer.appendChild(csvBtn);
  }

  const provBtn = document.createElement("button");
  provBtn.type = "button";
  provBtn.className = "quiet-btn";
  provBtn.innerHTML = `${icon("i-ledger")}<span>How this was calculated</span>`;
  provBtn.addEventListener("click", () => openProvenanceDrawer(data.provenance, provBtn));
  footer.appendChild(provBtn);

  let fWrap = null;
  const asks = followups ? (data.followups || []).filter((f) => String(f || "").trim()).slice(0, 3) : [];
  if (asks.length) {
    fWrap = document.createElement("div");
    fWrap.className = "followups";
    asks.forEach((fq) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "followup-btn";
      b.innerHTML = `${icon("i-go")}<span>${escapeHtml(fq)}</span>`;
      inkPress(b);
      b.addEventListener("click", () => sendMessage(fq));
      fWrap.appendChild(b);
    });
  }

  els.messages.appendChild(turn);
  // Cards are attached once the turn is in the page, so every chart draws at its real width.
  cards.forEach((card) => visualSlot.appendChild(card));
  turn.appendChild(visualSlot);
  turn.appendChild(footer);
  if (fWrap) turn.appendChild(fWrap);
  return turn;
}

function clearFollowups() {
  els.messages.querySelectorAll(".followups").forEach((n) => n.remove());
}

async function sendMessage(text) {
  const msg = text.trim();
  if (!msg || state.busy) return;
  const typedHere = document.activeElement === els.composerInput;
  const finePointer = window.matchMedia("(hover: hover) and (pointer: fine)").matches;
  // On a touch screen the keyboard goes away on send so the answer can be read.
  if (!finePointer) els.composerInput.blur();
  stopDictation();
  state.busy = true;
  els.sendBtn.disabled = true;
  clearFollowups();

  els.messages.appendChild(userNode(msg));
  setMode();

  const loading = thinkingNode();
  els.messages.appendChild(loading);
  requestAnimationFrame(() => window.scrollTo({ top: document.documentElement.scrollHeight, behavior: "smooth" }));

  try {
    const res = await fetch("api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message: msg,
        role_id: state.roleId,
        session_id: state.sessionId,
        history: state.history.slice(-12),
        filters: requestFilters(),
      }),
    });
    const data = await res.json();
    loading.stop();
    loading.remove();

    if (!res.ok) {
      els.messages.appendChild(noticeNode(data.error || "Unable to answer that right now."));
      return;
    }

    state.sessionId = data.session_id;
    state.history.push({ role: "user", content: msg });
    state.history.push({ role: "assistant", content: data.answer_markdown || "" });

    const turn = appendAssistantTurn(data, msg);
    turn.scrollIntoView({ block: "start", behavior: "smooth" });
    loadSessions();
  } catch (err) {
    loading.stop();
    loading.remove();
    els.messages.appendChild(noticeNode(`Connection error: ${err.message}`));
  } finally {
    state.busy = false;
    els.sendBtn.disabled = false;
    // Focus comes back only on a mouse-and-keyboard screen, and only if the question was typed here.
    if (typedHere && finePointer) els.composerInput.focus({ preventScroll: true });
  }
}

/* --- CHAT HISTORY (left panel) --- */

function shortDate(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const today = new Date();
  if (d.toDateString() === today.toDateString()) return `Today ${clockTime(d)}`;
  const opts = { month: "short", day: "numeric" };
  if (d.getFullYear() !== today.getFullYear()) opts.year = "numeric";
  return d.toLocaleDateString([], opts);
}

let sessionsToken = 0;

async function loadSessions() {
  const token = ++sessionsToken;
  try {
    const res = await fetch(`api/sessions?role_id=${encodeURIComponent(state.roleId)}`);
    if (!res.ok || token !== sessionsToken) return;
    const data = await res.json();
    if (token !== sessionsToken) return;
    state.sessions = data.sessions || [];
  } catch {
    return;
  }
  renderSessions();
}

function renderSessions() {
  els.sessionList.innerHTML = "";
  els.sessionEmpty.hidden = state.sessions.length > 0;
  state.sessions.forEach((sess) => {
    const li = document.createElement("li");
    li.className = "session-row";
    if (sess.id === state.sessionId) li.classList.add("is-current");

    const open = document.createElement("button");
    open.type = "button";
    open.className = "session-open";
    const turns = Number(sess.turn_count || 0);
    open.innerHTML = `<span class="session-title">${escapeHtml(sess.title)}</span><span class="session-meta">${escapeHtml(shortDate(sess.updated_at))}, ${turns} ${turns === 1 ? "question" : "questions"}</span>`;
    open.title = sess.title;
    if (sess.id === state.sessionId) open.setAttribute("aria-current", "true");
    open.addEventListener("click", () => openSession(sess.id));

    // Delete takes two taps: the first turns the bin into a word, the second deletes.
    const del = document.createElement("button");
    del.type = "button";
    del.className = "session-del";
    del.setAttribute("aria-label", `Delete chat: ${sess.title}`);
    del.title = "Delete chat";
    del.innerHTML = icon("i-trash");
    let armed = null;
    del.addEventListener("click", async () => {
      if (!armed) {
        del.classList.add("is-confirm");
        del.textContent = "Delete";
        armed = setTimeout(() => {
          armed = null;
          del.classList.remove("is-confirm");
          del.innerHTML = icon("i-trash");
        }, 3200);
        return;
      }
      clearTimeout(armed);
      del.disabled = true;
      try {
        await fetch(`api/sessions/${encodeURIComponent(sess.id)}`, { method: "DELETE" });
      } catch {
        /* the list below shows what the server kept */
      }
      if (sess.id === state.sessionId) resetChat({ keepPanel: true });
      loadSessions();
    });

    li.append(open, del);
    els.sessionList.appendChild(li);
  });
}

async function openSession(id) {
  if (state.busy) return;
  let session;
  try {
    const res = await fetch(`api/sessions/${encodeURIComponent(id)}?role_id=${encodeURIComponent(state.roleId)}`);
    if (!res.ok) {
      loadSessions();
      return;
    }
    session = (await res.json()).session;
  } catch {
    return;
  }
  if (!session) return;
  if (overlayPanels()) closePanels();
  switchTab("chat");
  state.sessionId = session.id;
  state.history = [];
  els.messages.innerHTML = "";
  const msgs = session.messages || [];
  let lastQuestion = "";
  let lastTurn = null;
  msgs.forEach((m, i) => {
    if (m.role === "user") {
      lastQuestion = m.content || "";
      els.messages.appendChild(userNode(lastQuestion));
      state.history.push({ role: "user", content: lastQuestion });
    } else {
      const data = { ...(m.payload || { answer_markdown: m.content }), message_id: m.id, session_id: session.id };
      const isLast = !msgs.slice(i + 1).some((n) => n.role !== "user");
      lastTurn = appendAssistantTurn(data, lastQuestion, { when: new Date(m.created_at), followups: isLast });
      state.history.push({ role: "assistant", content: data.answer_markdown || m.content || "" });
    }
  });
  setMode();
  renderSessions();
  requestAnimationFrame(() => {
    if (lastTurn) lastTurn.scrollIntoView({ block: "start" });
  });
}

/* --- FILTERS (right panel) --- */

function catalogDepartments() {
  return (state.catalog && state.catalog.departments) || [];
}

function lockedDepartment() {
  // A scoped role (Census, NOAA) lives inside Commerce; its department is fixed.
  const role = activeRole();
  if (!role || role.scope_level === "enterprise" || !role.scope_value) return null;
  const code = String(role.scope_value).slice(0, 2);
  const dept = catalogDepartments().find((d) => d.code === code);
  return { code, label: roleScopeName(role) || (dept && dept.short_name) || code };
}

function option(value, label) {
  const o = document.createElement("option");
  o.value = value;
  o.textContent = label;
  return o;
}

function fillFilterSelects() {
  const opts = (state.catalog && state.catalog.filter_options) || {};
  const windows = opts.windows || [{ id: "13m", label: "Full 13 months" }];
  const cuts = opts.workforce_cuts || [{ id: "", label: "All employees" }];
  const functions = (state.catalog && state.catalog.functions) || [];

  els.fWindow.replaceChildren(...windows.map((w) => option(w.id, w.label)));
  els.fFunction.replaceChildren(option("", `All ${functions.length || ""} functions`.replace("  ", " ")), ...functions.map((f) => option(f, f)));
  els.fCut.replaceChildren(...cuts.map((c) => option(c.id, c.label)));
  paintDepartmentSelect();
  paintFilters();
}

function paintDepartmentSelect() {
  const depts = catalogDepartments();
  const lock = lockedDepartment();
  if (lock) {
    els.fDepartment.replaceChildren(option(lock.code, `${lock.label} (your role)`));
    els.fDepartment.disabled = true;
    els.fLock.hidden = false;
    els.fLock.textContent = `Your role only sees ${lock.label}.`;
    state.filters.department = "";
  } else {
    els.fDepartment.replaceChildren(
      option("", `All ${depts.length || 7} departments`),
      ...depts.map((d) => option(d.code, d.short_name || d.name || d.code)),
    );
    els.fDepartment.disabled = false;
    els.fLock.hidden = true;
  }
}

function filterIsSet(key) {
  return key === "window" ? state.filters.window !== DEFAULT_FILTERS.window : Boolean(state.filters[key]);
}

function activeFilterKeys() {
  return Object.keys(DEFAULT_FILTERS).filter(filterIsSet);
}

function requestFilters() {
  const f = { ...state.filters };
  const lock = lockedDepartment();
  if (lock) f.department = lock.code;
  return f;
}

const FILTER_SELECTS = () => ({ window: els.fWindow, department: els.fDepartment, major_function: els.fFunction, workforce_cut: els.fCut });

function filterLabel(key) {
  const sel = FILTER_SELECTS()[key];
  const opt = sel && Array.from(sel.options).find((o) => o.value === state.filters[key]);
  return opt ? opt.textContent : state.filters[key];
}

function paintFilters() {
  const selects = FILTER_SELECTS();
  Object.entries(selects).forEach(([key, sel]) => {
    if (!sel.disabled) sel.value = state.filters[key];
    sel.classList.toggle("is-set", !sel.disabled && filterIsSet(key));
  });
  const keys = activeFilterKeys();
  els.filterDot.hidden = keys.length === 0;
  els.filterReset.hidden = keys.length === 0;
  els.filterToggle.setAttribute("aria-label", keys.length ? `Filters, ${keys.length} on` : "Filters");

  els.filterTags.innerHTML = "";
  els.filterTags.hidden = keys.length === 0;
  keys.forEach((key) => {
    const label = filterLabel(key);
    const b = document.createElement("button");
    b.type = "button";
    b.className = "filter-tag";
    b.setAttribute("aria-label", `Remove filter: ${label}`);
    b.title = "Remove filter";
    b.innerHTML = `<span class="filter-tag-in"><span>${escapeHtml(label)}</span>${icon("i-x")}</span>`;
    b.addEventListener("click", () => {
      state.filters[key] = DEFAULT_FILTERS[key];
      paintFilters();
    });
    els.filterTags.appendChild(b);
  });
  syncTrayHeight();
}

/* --- PANELS --- */

const overlayPanels = () => !window.matchMedia("(min-width: 1100px)").matches;

function setPanel(panel, toggle, open) {
  panel.classList.toggle("is-open", open);
  panel.inert = !open;
  toggle.setAttribute("aria-expanded", open ? "true" : "false");
}

function paintPanels() {
  const left = els.historyPanel.classList.contains("is-open");
  const right = els.filterPanel.classList.contains("is-open");
  els.body.classList.toggle("has-left", left);
  els.body.classList.toggle("has-right", right);
  els.panelScrim.classList.toggle("is-open", overlayPanels() && (left || right));
}

function togglePanel(which, force) {
  const isLeft = which === "left";
  const panel = isLeft ? els.historyPanel : els.filterPanel;
  const toggle = isLeft ? els.historyToggle : els.filterToggle;
  const open = force === undefined ? !panel.classList.contains("is-open") : force;
  // On a phone only one panel is out at a time.
  if (open && overlayPanels()) {
    if (isLeft) setPanel(els.filterPanel, els.filterToggle, false);
    else setPanel(els.historyPanel, els.historyToggle, false);
  }
  setPanel(panel, toggle, open);
  paintPanels();
  if (open && isLeft) loadSessions();
}

function closePanels() {
  setPanel(els.historyPanel, els.historyToggle, false);
  setPanel(els.filterPanel, els.filterToggle, false);
  paintPanels();
}

/* --- PROMPT LIBRARY --- */

let libraryReturn = null;

function libraryGroups() {
  return (state.catalog && state.catalog.prompt_library) || [];
}

function paintLibrary() {
  const groups = libraryGroups();
  if (!groups.find((g) => g.id === state.libraryTab) && groups.length) state.libraryTab = groups[0].id;
  els.libraryTabs.innerHTML = "";
  groups.forEach((g) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "lib-tab";
    b.id = `lib-tab-${g.id}`;
    b.setAttribute("role", "tab");
    const on = g.id === state.libraryTab;
    b.setAttribute("aria-selected", on ? "true" : "false");
    b.tabIndex = on ? 0 : -1;
    b.textContent = g.label;
    b.addEventListener("click", () => {
      state.libraryTab = g.id;
      paintLibrary();
      els.libraryBody.scrollTop = 0;
    });
    els.libraryTabs.appendChild(b);
  });
  const group = groups.find((g) => g.id === state.libraryTab);
  els.libraryBody.innerHTML = "";
  els.libraryBody.setAttribute("aria-labelledby", group ? `lib-tab-${group.id}` : "library-title");
  if (!group) {
    const p = document.createElement("p");
    p.className = "panel-empty";
    p.textContent = "The prompt library is not available right now.";
    els.libraryBody.appendChild(p);
    return;
  }
  group.prompts.forEach((pr) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "lib-prompt";
    b.innerHTML = `<span class="lib-prompt-copy"><span class="lib-title">${escapeHtml(pr.title)}</span><span class="lib-text">${escapeHtml(pr.prompt)}</span></span><span class="lib-prompt-go" aria-hidden="true">${icon("i-go")}</span>`;
    inkPress(b);
    b.addEventListener("click", () => {
      libraryReturn = null;
      closeLibrary();
      switchTab("chat");
      sendMessage(pr.prompt);
    });
    els.libraryBody.appendChild(b);
  });
}

function openLibrary(trigger) {
  libraryReturn = trigger || null;
  els.composerInput.blur();
  paintLibrary();
  els.library.inert = false;
  els.library.classList.add("is-open");
  els.libraryScrim.classList.add("is-open");
  const active = els.libraryTabs.querySelector('[aria-selected="true"]');
  if (active) {
    active.focus({ preventScroll: true });
    active.scrollIntoView({ inline: "nearest", block: "nearest" });
  }
}

function closeLibrary() {
  if (!els.library.classList.contains("is-open")) return;
  els.library.classList.remove("is-open");
  els.libraryScrim.classList.remove("is-open");
  els.library.inert = true;
  if (libraryReturn && document.contains(libraryReturn) && window.matchMedia("(hover: hover)").matches) libraryReturn.focus({ preventScroll: true });
  libraryReturn = null;
}

/* --- DICTATION: the mic types into the box (R31), it never records a voice note --- */

const Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
let recognizer = null;

function stopDictation() {
  if (recognizer) recognizer.stop();
}

function startDictation() {
  const rec = new Speech();
  rec.lang = navigator.language || "en-US";
  rec.continuous = true;
  rec.interimResults = true;
  const base = els.composerInput.value.replace(/\s+$/, "");
  let finalText = "";
  rec.onresult = (ev) => {
    let interim = "";
    for (let i = ev.resultIndex; i < ev.results.length; i += 1) {
      const r = ev.results[i];
      if (r.isFinal) finalText += r[0].transcript;
      else interim += r[0].transcript;
    }
    const spoken = `${finalText}${interim}`.replace(/^\s+/, "");
    els.composerInput.value = base && spoken ? `${base} ${spoken}` : base || spoken;
    growInput();
  };
  rec.onerror = (ev) => {
    if (ev.error === "not-allowed" || ev.error === "service-not-allowed") els.micBtn.title = "Microphone is blocked for this page";
  };
  rec.onend = () => {
    recognizer = null;
    els.micBtn.classList.remove("is-listening");
    els.micBtn.setAttribute("aria-pressed", "false");
    els.micBtn.setAttribute("aria-label", "Dictate");
  };
  try {
    rec.start();
  } catch {
    return;
  }
  recognizer = rec;
  els.micBtn.classList.add("is-listening");
  els.micBtn.setAttribute("aria-pressed", "true");
  els.micBtn.setAttribute("aria-label", "Stop dictating");
}

/* --- NAVIGATION & EVENTS --- */

function growInput() {
  const el = els.composerInput;
  el.style.height = "auto";
  el.style.height = `${Math.min(el.scrollHeight, 260)}px`;
  syncTrayHeight();
}

/* --- EDGE SWIPE FOR SIDE PANELS --- */

let swipeStart = null;
document.addEventListener("touchstart", (e) => {
  if (e.touches.length !== 1) return;
  const t = e.touches[0];
  swipeStart = { x: t.clientX, y: t.clientY, w: window.innerWidth };
}, { passive: true });

document.addEventListener("touchend", (e) => {
  if (!swipeStart || !e.changedTouches.length) return;
  const t = e.changedTouches[0];
  const dx = t.clientX - swipeStart.x;
  const dy = t.clientY - swipeStart.y;
  const { x: startX, w } = swipeStart;
  swipeStart = null;
  if (Math.abs(dx) < 48 || Math.abs(dx) < Math.abs(dy) * 1.35) return;
  const leftOpen = els.historyPanel.classList.contains("is-open");
  const rightOpen = els.filterPanel.classList.contains("is-open");
  if (dx > 0) {
    if (rightOpen) togglePanel("right", false);
    else if (!leftOpen && startX <= 42) togglePanel("left", true);
  } else {
    if (leftOpen) togglePanel("left", false);
    else if (!rightOpen && startX >= w - 42) togglePanel("right", true);
  }
}, { passive: true });

function syncTrayHeight() {
  const h = els.tray.getBoundingClientRect().height;
  if (h) document.documentElement.style.setProperty("--tray-h", `${Math.ceil(h)}px`);
}

function setMode() {
  const compact = state.tab === "dashboard" || els.messages.childElementCount > 0;
  els.body.classList.toggle("is-compact", compact);
  els.body.classList.toggle("is-rest", !compact);
  els.emptyState.hidden = compact;
  fitPlaceholder();
  placeSeg();
  requestAnimationFrame(syncTrayHeight);
}

function placeSeg() {
  const active = els.tabBtns.find((b) => b.classList.contains("is-active"));
  if (!active) return;
  els.seg.style.setProperty("--seg-x", `${active.offsetLeft}px`);
  els.seg.style.setProperty("--seg-w", `${active.offsetWidth}px`);
}

function switchTab(tab) {
  state.tab = tab;
  els.tabBtns.forEach((btn) => {
    const active = btn.dataset.tab === tab;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });
  els.viewChat.hidden = tab !== "chat";
  els.viewDashboard.hidden = tab !== "dashboard";
  if (location.hash !== `#${tab}`) history.replaceState(null, "", `#${tab}`);
  setMode();
  window.scrollTo({ top: 0 });
  if (tab === "dashboard") loadAndRenderDashboard();
}

function resetChat({ keepPanel = false } = {}) {
  stopDictation();
  state.sessionId = null;
  state.history = [];
  els.messages.innerHTML = "";
  if (!keepPanel && overlayPanels()) closePanels();
  switchTab("chat");
  renderSessions();
}

function fitPlaceholder() {
  const talking = els.messages.childElementCount > 0;
  els.composerInput.placeholder = talking ? "Ask a follow-up..." : "Ask a question...";
}

function paintScopeNote() {
  if (!els.scopeNote) return;
  const role = activeRole();
  els.scopeNote.textContent = !role || role.scope_level === "enterprise"
    ? ""
    : `Scoped to ${roleScopeName(role)}`;
}

async function boot() {
  fitPlaceholder();
  if (Speech) els.micBtn.hidden = false;

  const [rolesRes, catRes] = await Promise.allSettled([fetch("api/roles"), fetch("api/catalog")]);
  if (rolesRes.status === "fulfilled" && rolesRes.value.ok) {
    const rData = await rolesRes.value.json();
    state.roles = rData.roles || [];
    state.roleId = rData.default_role || "enterprise_analyst";
    els.roleSelect.innerHTML = "";
    state.roles.forEach((r) => els.roleSelect.appendChild(option(r.id, r.short_label || r.label)));
    els.roleSelect.value = state.roleId;
    paintRole();
    paintScopeNote();
  }

  if (catRes.status === "fulfilled" && catRes.value.ok) {
    state.catalog = await catRes.value.json();
  }
  fillFilterSelects();

  await refreshPinCount();
  loadSessions();

  els.tabBtns.forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));
  els.gotoChatBtn.addEventListener("click", () => switchTab("chat"));
  els.newChatBtn.addEventListener("click", () => resetChat());
  els.libraryBtn.addEventListener("click", () => openLibrary(els.libraryBtn));
  els.metricsBtn.addEventListener("click", () => {
    els.composerInput.blur();
    openMetricsDrawer(els.metricsBtn);
  });
  els.libraryClose.addEventListener("click", closeLibrary);
  els.libraryScrim.addEventListener("click", closeLibrary);
  els.libraryTabs.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    const groups = libraryGroups();
    const i = groups.findIndex((g) => g.id === state.libraryTab);
    const next = groups[(i + (e.key === "ArrowRight" ? 1 : -1) + groups.length) % groups.length];
    if (!next) return;
    e.preventDefault();
    state.libraryTab = next.id;
    paintLibrary();
    const tabBtn = $(`lib-tab-${next.id}`);
    tabBtn.focus();
    tabBtn.scrollIntoView({ inline: "nearest", block: "nearest" });
  });

  els.historyToggle.addEventListener("click", () => togglePanel("left"));
  els.historyClose.addEventListener("click", () => togglePanel("left", false));
  els.filterToggle.addEventListener("click", () => togglePanel("right"));
  els.filterClose.addEventListener("click", () => togglePanel("right", false));
  els.panelScrim.addEventListener("click", closePanels);

  Object.entries(FILTER_SELECTS()).forEach(([key, sel]) => {
    sel.addEventListener("change", () => {
      state.filters[key] = sel.value;
      paintFilters();
    });
  });
  els.filterReset.addEventListener("click", () => {
    state.filters = { ...DEFAULT_FILTERS };
    paintFilters();
  });

  els.roleSelect.addEventListener("change", () => {
    state.roleId = els.roleSelect.value;
    paintRole();
    paintScopeNote();
    paintDepartmentSelect();
    paintFilters();
    loadSessions();
    if (state.tab === "dashboard") loadAndRenderDashboard();
  });

  els.micBtn.addEventListener("click", () => {
    if (recognizer) stopDictation();
    else startDictation();
  });

  els.composerForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const val = els.composerInput.value;
    els.composerInput.value = "";
    els.composerInput.style.height = "";
    sendMessage(val);
  });

  els.composerInput.addEventListener("input", growInput);

  els.composerInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      els.composerForm.requestSubmit();
    }
  });

  // A tap anywhere outside the box puts the keyboard away so the page can be read; the text stays put.
  document.addEventListener("pointerdown", (e) => {
    if (document.activeElement === els.composerInput && !els.composerForm.contains(e.target)) els.composerInput.blur();
  }, true);

  els.drawerClose.addEventListener("click", closeDrawer);
  els.drawerScrim.addEventListener("click", closeDrawer);
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (els.library.classList.contains("is-open")) closeLibrary();
    else if (els.drawer.classList.contains("is-open")) closeDrawer();
    else if (els.historyPanel.classList.contains("is-open") || els.filterPanel.classList.contains("is-open")) closePanels();
  });

  // the control row gets a soft shadow once the page scrolls under it
  const onScroll = () => els.bar.classList.toggle("is-stuck", window.scrollY > 4);
  window.addEventListener("scroll", onScroll, { passive: true });
  window.addEventListener("resize", () => {
    fitPlaceholder();
    placeSeg();
    paintPanels();
    syncTrayHeight();
  });
  if (typeof ResizeObserver !== "undefined") new ResizeObserver(syncTrayHeight).observe(els.tray);
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(placeSeg);

  if (location.hash === "#dashboard") switchTab("dashboard");
  else setMode();
}

boot();
