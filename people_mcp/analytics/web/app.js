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
  body: document.body,
  bar: document.getElementById("bar"),
  seg: document.getElementById("seg"),
  tabBtns: Array.from(document.querySelectorAll(".tab-btn")),
  viewChat: document.getElementById("view-chat"),
  viewDashboard: document.getElementById("view-dashboard"),
  roleSelect: document.getElementById("role-select"),
  roleFull: document.getElementById("role-full"),
  roleShort: document.getElementById("role-short"),
  newChatBtn: document.getElementById("new-chat-btn"),
  trayNewBtn: document.getElementById("tray-new-btn"),
  browseMetrics: document.getElementById("browse-metrics"),
  browseLabel: document.getElementById("browse-label"),
  emptyState: document.getElementById("empty-state"),
  promptList: document.getElementById("prompt-list"),
  messages: document.getElementById("messages"),
  composerForm: document.getElementById("composer-form"),
  composerInput: document.getElementById("composer-input"),
  sendBtn: document.getElementById("send-btn"),
  pinCount: document.getElementById("pin-count"),
  dashboardScope: document.getElementById("dashboard-scope"),
  dashboardPins: document.getElementById("dashboard-pins"),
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

/* The three ways in. Each prompt is the catalog's own wording when the catalog has it. */
const STARTERS = [
  {
    mark: "m-leave",
    title: "Deferred Resignations vs. core quits",
    line: "Which departments lost the most people to the DRP wave, set against regular quits.",
    match: /deferred resignation/i,
    prompt: "Which departments saw the biggest Deferred Resignation wave versus regular voluntary quits since September 2025?",
  },
  {
    mark: "m-drivers",
    title: "What drives attrition",
    line: "How 2024 leadership trust, supervisor effectiveness and workload predicted who left.",
    match: /leadership trust, supervisor effectiveness/i,
    prompt: "How did 2024 leadership trust, supervisor effectiveness, and workload predict 2025–2026 voluntary attrition?",
  },
  {
    mark: "m-ai",
    title: "Which federal roles face AI automation",
    line: "Automation versus augmentation share by function, with attrition and hiring beside it.",
    match: /automation share versus augmentation/i,
    prompt: "Which functions have the highest AI task automation share versus augmentation share, and how do their attrition and hiring compare?",
  },
];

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
  return String(role.short_label || role.label || "").split(/\s+/)[0] || "";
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

    const turn = document.createElement("article");
    turn.className = "turn-assistant";

    const mark = document.createElement("p");
    mark.className = "turn-mark";
    mark.innerHTML = `${icon("m-pa", "brand-mark")}<span class="mk">Answered ${escapeHtml(clockTime())}</span>`;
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

    // Charts and tables become cards; a reply with none flows as plain prose.
    let cardCount = 0;
    const cards = [];
    (data.visuals || []).forEach((vis) => {
      const card = createVisualCard(vis, { question: msg, provenance: data.provenance, mode: "chat" });
      if (!card) return;
      cardCount += 1;
      cards.push(card);
    });
    if (cardCount === 0) turn.classList.add("is-prose-only");

    const footer = document.createElement("div");
    footer.className = "turn-footer";
    const provBtn = document.createElement("button");
    provBtn.type = "button";
    provBtn.className = "quiet-btn";
    provBtn.innerHTML = `${icon("i-ledger")}<span>How this was calculated</span>`;
    provBtn.addEventListener("click", () => openProvenanceDrawer(data.provenance, provBtn));
    footer.appendChild(provBtn);
    const metBtn = document.createElement("button");
    metBtn.type = "button";
    metBtn.className = "quiet-btn";
    metBtn.innerHTML = `${icon("i-book")}<span>Metrics</span>`;
    metBtn.addEventListener("click", () => openMetricsDrawer(metBtn));
    footer.appendChild(metBtn);

    const followups = (data.followups || []).filter((f) => String(f || "").trim()).slice(0, 3);
    let fWrap = null;
    if (followups.length) {
      fWrap = document.createElement("div");
      fWrap.className = "followups";
      followups.forEach((fq) => {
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
    cards.forEach((card) => turn.appendChild(card));
    turn.appendChild(footer);
    if (fWrap) turn.appendChild(fWrap);
    turn.scrollIntoView({ block: "start", behavior: "smooth" });
  } catch (err) {
    loading.stop();
    loading.remove();
    els.messages.appendChild(noticeNode(`Connection error: ${err.message}`));
  } finally {
    state.busy = false;
    els.sendBtn.disabled = false;
    if (window.matchMedia("(hover: hover)").matches) els.composerInput.focus({ preventScroll: true });
  }
}

/* --- NAVIGATION & EVENTS --- */

function setMode() {
  const compact = state.tab === "dashboard" || els.messages.childElementCount > 0;
  els.body.classList.toggle("is-compact", compact);
  els.body.classList.toggle("is-rest", !compact);
  fitPlaceholder();
  placeSeg();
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

function resetChat() {
  state.sessionId = null;
  state.history = [];
  els.messages.innerHTML = "";
  els.emptyState.hidden = false;
  switchTab("chat");
}

function fitPlaceholder() {
  const narrow = window.innerWidth < 640;
  const talking = els.messages.childElementCount > 0;
  els.composerInput.placeholder = narrow
    ? talking ? "Ask a follow-up..." : "Ask about attrition, pay or AI..."
    : talking ? "Ask a follow-up, or anything else..." : "Ask anything about headcount, attrition, pay, engagement, or AI...";
}

function renderStarters() {
  const prompts = (state.catalog && state.catalog.suggested_prompts) || [];
  els.promptList.innerHTML = "";
  STARTERS.forEach((s) => {
    const fromCatalog = prompts.find((p) => s.match.test(p.prompt || ""));
    const prompt = (fromCatalog && fromCatalog.prompt) || s.prompt;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "starter";
    btn.innerHTML = `${icon(s.mark, "starter-mark")}<span class="starter-title">${escapeHtml(s.title)}</span><span class="starter-line">${escapeHtml(s.line)}</span>`;
    btn.title = prompt;
    inkPress(btn);
    btn.addEventListener("click", () => sendMessage(prompt));
    els.promptList.appendChild(btn);
  });
}

async function boot() {
  renderStarters();
  fitPlaceholder();

  const [rolesRes, catRes] = await Promise.allSettled([fetch("api/roles"), fetch("api/catalog")]);
  if (rolesRes.status === "fulfilled" && rolesRes.value.ok) {
    const rData = await rolesRes.value.json();
    state.roles = rData.roles || [];
    state.roleId = rData.default_role || "enterprise_analyst";
    els.roleSelect.innerHTML = "";
    state.roles.forEach((r) => {
      const opt = document.createElement("option");
      opt.value = r.id;
      opt.textContent = r.label || r.short_label;
      els.roleSelect.appendChild(opt);
    });
    els.roleSelect.value = state.roleId;
    paintRole();
  }

  if (catRes.status === "fulfilled" && catRes.value.ok) {
    state.catalog = await catRes.value.json();
    renderStarters();
    const n = (state.catalog.categories || []).length;
    if (n) els.browseLabel.textContent = `Browse all ${n} metric categories`;
  }

  await refreshPinCount();

  els.tabBtns.forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));
  els.gotoChatBtn.addEventListener("click", () => switchTab("chat"));
  els.newChatBtn.addEventListener("click", resetChat);
  els.trayNewBtn.addEventListener("click", resetChat);
  els.browseMetrics.addEventListener("click", () => openMetricsDrawer(els.browseMetrics));

  els.roleSelect.addEventListener("change", () => {
    state.roleId = els.roleSelect.value;
    paintRole();
    if (state.tab === "dashboard") loadAndRenderDashboard();
  });

  els.composerForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const val = els.composerInput.value;
    els.composerInput.value = "";
    els.composerInput.style.height = "";
    sendMessage(val);
  });

  els.composerInput.addEventListener("input", () => {
    els.composerInput.style.height = "auto";
    els.composerInput.style.height = `${Math.min(els.composerInput.scrollHeight, 160)}px`;
  });

  els.composerInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      els.composerForm.requestSubmit();
    }
  });

  els.drawerClose.addEventListener("click", closeDrawer);
  els.drawerScrim.addEventListener("click", closeDrawer);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeDrawer();
  });

  // the control row gets a soft shadow once the page scrolls under it
  const onScroll = () => els.bar.classList.toggle("is-stuck", els.bar.getBoundingClientRect().top <= 0 && window.scrollY > 4);
  window.addEventListener("scroll", onScroll, { passive: true });
  window.addEventListener("resize", () => {
    fitPlaceholder();
    placeSeg();
  });
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(placeSeg);

  if (location.hash === "#dashboard") switchTab("dashboard");
  else setMode();
}

boot();
