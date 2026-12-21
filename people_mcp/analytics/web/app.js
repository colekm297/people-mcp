import { renderChart } from "./charts.js";

const state = {
  tab: "chat",
  roleId: "enterprise_analyst",
  roles: [],
  sessionId: null,
  history: [],
  pins: [],
  pinnedVisualIds: new Map(), // visualId -> pinId
  catalog: null,
  orderNote: "",
  busy: false,
};

const els = {
  tabBtns: Array.from(document.querySelectorAll(".tab-btn")),
  viewChat: document.getElementById("view-chat"),
  viewDashboard: document.getElementById("view-dashboard"),
  roleSelect: document.getElementById("role-select"),
  newChatBtn: document.getElementById("new-chat-btn"),
  metricsBtn: document.getElementById("metrics-btn"),
  brandLink: document.getElementById("brand-link"),
  emptyState: document.getElementById("empty-state"),
  promptList: document.getElementById("prompt-list"),
  messages: document.getElementById("messages"),
  chatScroll: document.getElementById("chat-scroll"),
  composerForm: document.getElementById("composer-form"),
  composerInput: document.getElementById("composer-input"),
  sendBtn: document.getElementById("send-btn"),
  pinCount: document.getElementById("pin-count"),
  dashboardScope: document.getElementById("dashboard-scope"),
  dashboardGov: document.getElementById("dashboard-gov"),
  dashboardEmpty: document.getElementById("dashboard-empty"),
  dashboardGrid: document.getElementById("dashboard-grid"),
  gotoChatBtn: document.getElementById("goto-chat-btn"),
  drawer: document.getElementById("detail-drawer"),
  drawerScrim: document.getElementById("drawer-scrim"),
  drawerTitle: document.getElementById("drawer-title"),
  drawerBody: document.getElementById("drawer-body"),
  drawerClose: document.getElementById("drawer-close"),
  tooltip: document.getElementById("chart-tooltip"),
};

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

/* --- VISUAL CARD RENDERING (Charts & Tables ONLY get Pin button) --- */

function createVisualCard(visual, { question = "", provenance = {}, mode = "chat", pinId = null, accessDenied = false, accessDeniedReason = null, reorder = null }) {
  // Only charts and tables become cards (and are pinnable). Anything else is prose.
  if (!visual || (visual.kind !== "chart" && visual.kind !== "table")) return null;
  const card = document.createElement("div");
  card.className = "visual-card";
  if (mode === "dashboard" && visual.kind === "table") {
    card.classList.add("is-wide");
  }

  const head = document.createElement("div");
  head.className = "visual-head";

  const titles = document.createElement("div");
  titles.className = "visual-titles";
  const h3 = document.createElement("h3");
  h3.className = "visual-title";
  h3.textContent = visual.title || "Result";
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

  if (visual.kind === "table" && !accessDenied) {
    const csvBtn = document.createElement("button");
    csvBtn.type = "button";
    csvBtn.className = "btn-pin";
    csvBtn.textContent = "CSV";
    csvBtn.addEventListener("click", () => downloadCsv(visual));
    actions.appendChild(csvBtn);
  }

  if (mode === "chat" && (visual.kind === "chart" || visual.kind === "table")) {
    const pinBtn = document.createElement("button");
    pinBtn.type = "button";
    pinBtn.className = "btn-pin";
    const existingPin = state.pinnedVisualIds.get(visual.id);
    if (existingPin) {
      pinBtn.classList.add("is-pinned");
      pinBtn.textContent = "Pinned";
    } else {
      pinBtn.textContent = "Pin to Dashboard";
    }
    pinBtn.addEventListener("click", async () => {
      const currentPin = state.pinnedVisualIds.get(visual.id);
      if (currentPin) {
        await unpinItem(currentPin, visual.id);
        pinBtn.classList.remove("is-pinned");
        pinBtn.textContent = "Pin to Dashboard";
      } else {
        pinBtn.disabled = true;
        try {
          const created = await pinItem(visual, question, provenance);
          state.pinnedVisualIds.set(visual.id, created.id);
          pinBtn.classList.add("is-pinned");
          pinBtn.textContent = "Pinned";
        } finally {
          pinBtn.disabled = false;
        }
      }
    });
    actions.appendChild(pinBtn);
  } else if (mode === "dashboard" && pinId) {
    if (reorder && reorder.total > 1) {
      const group = document.createElement("div");
      group.className = "reorder";
      group.setAttribute("role", "group");
      group.setAttribute("aria-label", "Reorder pin");
      [
        ["Up", -1, reorder.index === 0],
        ["Down", 1, reorder.index === reorder.total - 1],
      ].forEach(([label, delta, disabled]) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "btn-pin";
        b.textContent = label;
        b.disabled = disabled;
        b.setAttribute("aria-label", `Move pin ${label.toLowerCase()}`);
        b.addEventListener("click", () => reorder.onMove(delta));
        group.appendChild(b);
      });
      actions.appendChild(group);
    }

    const detBtn = document.createElement("button");
    detBtn.type = "button";
    detBtn.className = "btn-pin";
    detBtn.textContent = "Details";
    detBtn.addEventListener("click", () => openProvenanceDrawer(provenance));
    actions.appendChild(detBtn);

    const unpinBtn = document.createElement("button");
    unpinBtn.type = "button";
    unpinBtn.className = "btn-pin";
    unpinBtn.textContent = "Unpin";
    unpinBtn.addEventListener("click", async () => {
      await unpinItem(pinId, visual.id);
      await loadAndRenderDashboard();
    });
    actions.appendChild(unpinBtn);
  }

  head.appendChild(actions);
  card.appendChild(head);

  if (accessDenied) {
    const denied = document.createElement("div");
    denied.className = "pin-denied";
    denied.innerHTML = `<strong>Blocked under current role.</strong> ${escapeHtml(accessDeniedReason || "Outside your active security scope.")}`;
    card.appendChild(denied);
    return card;
  }

  const body = document.createElement("div");
  body.className = "visual-body";
  if (visual.kind === "chart") {
    renderChart(body, visual, els.tooltip);
  } else if (visual.kind === "table") {
    buildSortableTable(body, visual);
  }
  card.appendChild(body);
  return card;
}

/* --- DETAIL DRAWER (R3 / R39) --- */

function showDrawer(title) {
  els.drawerTitle.textContent = title;
  els.drawerBody.scrollTop = 0;
  els.drawerScrim.hidden = false;
  els.drawer.hidden = false;
  els.drawerClose.focus();
}

function openMetricsDrawer() {
  const cat = state.catalog;
  els.drawerBody.innerHTML = "";
  if (!cat || !(cat.categories || []).length) {
    const p = document.createElement("p");
    p.textContent = "The metric catalog is not available right now.";
    els.drawerBody.appendChild(p);
    showDrawer("Metrics");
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
      ask.textContent = "Ask about this";
      ask.setAttribute("aria-label", `Ask about ${m.name}`);
      ask.addEventListener("click", () => {
        closeProvenanceDrawer();
        switchTab("chat");
        sendMessage(`Tell me about ${m.name}`);
      });
      row.appendChild(ask);
      section.appendChild(row);
    });
    els.drawerBody.appendChild(section);
  });
  showDrawer("Metrics");
}

function openProvenanceDrawer(prov) {
  const p = prov || {};
  const datasets = (p.datasets || []).map((d) => `<li>${escapeHtml(d)}</li>`).join("");
  const caveats = (p.caveats || []).map((c) => `<li>${escapeHtml(c)}</li>`).join("");
  const fallbackHtml = p.fallback_note
    ? `<div class="detail-section"><h3>Hierarchical Driver Fallback</h3><div class="detail-box">${escapeHtml(p.fallback_note)}</div></div>`
    : "";

  els.drawerBody.innerHTML = `
    <div class="detail-section">
      <h3>Analytics Layer</h3>
      <p>${escapeHtml(p.engine_layer || "Pre-Aggregated Cube")}</p>
    </div>
    <div class="detail-section">
      <h3>Active Role Scope</h3>
      <p>${escapeHtml(p.role_scope || "Enterprise Analyst")}</p>
    </div>
    <div class="detail-section">
      <h3>Disclosure & Privacy Checks</h3>
      <p>Pay redacted: <strong>${p.pay_redacted ? "Yes" : "No"}</strong> | Small cells suppressed (n &lt; 5): <strong>${Number(p.cells_suppressed || 0)}</strong></p>
    </div>
    ${fallbackHtml}
    ${datasets ? `<div class="detail-section"><h3>Public Datasets Joined</h3><ul>${datasets}</ul></div>` : ""}
    ${p.sql_preview ? `<div class="detail-section"><h3>Execution Summary</h3><div class="detail-box">${escapeHtml(p.sql_preview)}</div></div>` : ""}
    ${caveats ? `<div class="detail-section"><h3>Known Data Caveats</h3><ul>${caveats}</ul></div>` : ""}
  `;
  showDrawer("How this was calculated");
}

function closeProvenanceDrawer() {
  els.drawer.hidden = true;
  els.drawerScrim.hidden = true;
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

async function refreshPinCount() {
  const res = await fetch("api/pins");
  if (!res.ok) return;
  const data = await res.json();
  state.pins = data.pins || [];
  els.pinCount.textContent = String(state.pins.length);
  els.pinCount.hidden = state.pins.length === 0;
}

let dashboardToken = 0;

function activeRole() {
  return state.roles.find((r) => r.id === state.roleId) || null;
}

function roleScopeName(role) {
  const m = /\(([^)]+)\)/.exec((role && role.short_label) || "");
  return m ? m[1] : (role && role.short_label) || "";
}

function renderGovernance() {
  const pins = state.pins;
  const role = activeRole();
  if (!pins.length || !role) {
    els.dashboardGov.hidden = true;
    els.dashboardGov.textContent = "";
    return;
  }
  const n = pins.length;
  const parts = [`${n} pinned ${n === 1 ? "item" : "items"} under ${role.short_label}`];
  const denied = pins.filter((p) => p.access_denied);
  const payBlocked = denied.filter((p) => /pay|compensation|salary/i.test(p.access_denied_reason || "")).length;
  const scopeBlocked = denied.length - payBlocked;
  const rescoped = pins.filter((p) => !p.access_denied && p.pinned_role_id && p.pinned_role_id !== state.roleId).length;
  if (role.id !== "enterprise_analyst" && rescoped) parts.push(`${rescoped} re-scoped to ${roleScopeName(role)}`);
  if (payBlocked) parts.push(`${payBlocked} blocked by pay policy`);
  if (scopeBlocked) parts.push(`${scopeBlocked} blocked by access scope`);
  if (state.orderNote) parts.push(state.orderNote);
  els.dashboardGov.textContent = parts.join(" | ");
  els.dashboardGov.hidden = false;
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
    const buttons = Array.from(moved.querySelectorAll(".reorder button"));
    const target = buttons[delta < 0 ? 0 : 1];
    (target && !target.disabled ? target : buttons.find((b) => !b.disabled))?.focus();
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
  const role = activeRole();
  els.dashboardScope.textContent = role ? `${role.label} | ${role.scope_summary}` : "";

  const res = await fetch("api/pins/refresh", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ role_id: state.roleId }),
  });
  if (!res.ok || token !== dashboardToken) return;
  const data = await res.json();
  if (token !== dashboardToken) return;
  state.pins = data.pins || [];
  state.orderNote = "";
  els.pinCount.textContent = String(state.pins.length);
  els.pinCount.hidden = state.pins.length === 0;
  renderDashboardPins();
}

/* --- CHAT FLOW --- */

async function sendMessage(text) {
  const msg = text.trim();
  if (!msg || state.busy) return;
  state.busy = true;
  els.sendBtn.disabled = true;
  els.emptyState.hidden = true;

  const userDiv = document.createElement("div");
  userDiv.className = "turn-user";
  userDiv.textContent = msg;
  els.messages.appendChild(userDiv);

  const loading = document.createElement("div");
  loading.className = "turn-loading";
  loading.textContent = "Querying OPM, FEVS and O*NET cubes";
  els.messages.appendChild(loading);
  window.scrollTo({ top: document.body.scrollHeight, behavior: "smooth" });

  try {
    const res = await fetch("api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message: msg,
        role_id: state.roleId,
        session_id: state.sessionId,
        history: state.history.slice(-8),
      }),
    });
    const data = await res.json();
    loading.remove();

    if (!res.ok) {
      const errDiv = document.createElement("div");
      errDiv.className = "access-notice";
      errDiv.textContent = data.error || "Unable to answer that query right now.";
      els.messages.appendChild(errDiv);
      return;
    }

    state.sessionId = data.session_id;
    state.history.push({ role: "user", content: msg });
    state.history.push({ role: "assistant", content: data.answer_markdown || "" });

    const turn = document.createElement("article");
    turn.className = "turn-assistant";

    if (String(data.answer_markdown || "").trim()) {
      const prose = document.createElement("div");
      prose.className = data.access_denied ? "access-notice" : "turn-prose";
      prose.innerHTML = renderMarkdown(data.answer_markdown);
      turn.appendChild(prose);
    }

    // Charts and tables become cards; a reply with none is plain prose with no empty gap.
    let cardCount = 0;
    (data.visuals || []).forEach((vis) => {
      const card = createVisualCard(vis, {
        question: msg,
        provenance: data.provenance,
        mode: "chat",
      });
      if (!card) return;
      cardCount += 1;
      turn.appendChild(card);
    });
    if (cardCount === 0) turn.classList.add("is-prose-only");

    const footer = document.createElement("div");
    footer.className = "turn-footer";
    const provBtn = document.createElement("button");
    provBtn.type = "button";
    provBtn.className = "provenance-trigger";
    provBtn.textContent = "How this was calculated";
    provBtn.addEventListener("click", () => openProvenanceDrawer(data.provenance));
    footer.appendChild(provBtn);

    const meta = document.createElement("span");
    meta.className = "provenance-meta";
    const p = data.provenance || {};
    const parts = [p.engine_layer || "Cube", data.role?.short_label || state.roleId];
    if (p.cells_suppressed > 0) parts.push(`${p.cells_suppressed} small cells suppressed`);
    meta.textContent = parts.join(" | ");
    footer.appendChild(meta);
    turn.appendChild(footer);

    if (data.followups && data.followups.length) {
      const fWrap = document.createElement("div");
      fWrap.className = "followups";
      data.followups.slice(0, 3).forEach((fq) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "followup-btn";
        b.textContent = fq;
        b.addEventListener("click", () => sendMessage(fq));
        fWrap.appendChild(b);
      });
      turn.appendChild(fWrap);
    }

    els.messages.appendChild(turn);
    turn.scrollIntoView({ block: "start", behavior: "smooth" });
  } catch (err) {
    loading.remove();
    const errDiv = document.createElement("div");
    errDiv.className = "access-notice";
    errDiv.textContent = `Connection error: ${err.message}`;
    els.messages.appendChild(errDiv);
  } finally {
    state.busy = false;
    els.sendBtn.disabled = false;
    els.composerInput.focus();
  }
}

/* --- NAVIGATION & EVENTS --- */

function switchTab(tab) {
  state.tab = tab;
  els.tabBtns.forEach((btn) => {
    const active = btn.dataset.tab === tab;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });
  els.viewChat.classList.toggle("is-active", tab === "chat");
  els.viewChat.hidden = tab !== "chat";
  els.viewDashboard.classList.toggle("is-active", tab === "dashboard");
  els.viewDashboard.hidden = tab !== "dashboard";
  if (location.hash !== `#${tab}`) {
    history.replaceState(null, "", `#${tab}`);
  }
  if (tab === "dashboard") {
    loadAndRenderDashboard();
  }
}

function resetChat() {
  state.sessionId = null;
  state.history = [];
  els.messages.innerHTML = "";
  els.emptyState.hidden = false;
  switchTab("chat");
  els.composerInput.focus();
}

async function boot() {
  const [rolesRes, catRes] = await Promise.all([fetch("api/roles"), fetch("api/catalog")]);
  if (rolesRes.ok) {
    const rData = await rolesRes.json();
    state.roles = rData.roles || [];
    state.roleId = rData.default_role || "enterprise_analyst";
    els.roleSelect.innerHTML = "";
    state.roles.forEach((r) => {
      const opt = document.createElement("option");
      opt.value = r.id;
      opt.textContent = r.short_label;
      els.roleSelect.appendChild(opt);
    });
    els.roleSelect.value = state.roleId;
  }

  if (catRes.ok) {
    const cData = await catRes.json();
    state.catalog = cData;
    els.promptList.innerHTML = "";
    (cData.suggested_prompts || []).slice(0, 6).forEach((item) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "prompt-row";
      btn.innerHTML = `<span class="prompt-row-title">${escapeHtml(item.label)}</span><span class="prompt-row-text">${escapeHtml(item.prompt)}</span>`;
      btn.addEventListener("click", () => sendMessage(item.prompt));
      els.promptList.appendChild(btn);
    });
  }

  await refreshPinCount();

  // Wire events
  els.tabBtns.forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));
  els.brandLink.addEventListener("click", (e) => {
    e.preventDefault();
    switchTab("chat");
  });
  els.gotoChatBtn.addEventListener("click", () => switchTab("chat"));
  els.newChatBtn.addEventListener("click", resetChat);
  els.metricsBtn.addEventListener("click", openMetricsDrawer);

  els.roleSelect.addEventListener("change", () => {
    state.roleId = els.roleSelect.value;
    if (state.tab === "dashboard") {
      loadAndRenderDashboard();
    }
  });

  els.composerForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const val = els.composerInput.value;
    els.composerInput.value = "";
    els.composerInput.style.height = "auto";
    sendMessage(val);
  });

  els.composerInput.addEventListener("input", () => {
    els.composerInput.style.height = "auto";
    els.composerInput.style.height = `${Math.min(els.composerInput.scrollHeight, 150)}px`;
  });

  els.composerInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      els.composerForm.requestSubmit();
    }
  });

  els.drawerClose.addEventListener("click", closeProvenanceDrawer);
  els.drawerScrim.addEventListener("click", closeProvenanceDrawer);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !els.drawer.hidden) closeProvenanceDrawer();
  });

  if (location.hash === "#dashboard") switchTab("dashboard");
}

boot();
