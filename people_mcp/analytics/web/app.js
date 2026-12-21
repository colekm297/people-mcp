import { renderChart } from "./charts.js";

const state = {
  tab: "chat",
  roleId: "enterprise_analyst",
  roles: [],
  sessionId: null,
  history: [],
  pins: [],
  pinnedVisualIds: new Map(), // visualId -> pinId
  busy: false,
};

const els = {
  tabBtns: Array.from(document.querySelectorAll(".tab-btn")),
  viewChat: document.getElementById("view-chat"),
  viewDashboard: document.getElementById("view-dashboard"),
  roleSelect: document.getElementById("role-select"),
  newChatBtn: document.getElementById("new-chat-btn"),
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
  dashboardEmpty: document.getElementById("dashboard-empty"),
  dashboardGrid: document.getElementById("dashboard-grid"),
  gotoChatBtn: document.getElementById("goto-chat-btn"),
  drawer: document.getElementById("detail-drawer"),
  drawerScrim: document.getElementById("drawer-scrim"),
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
  out = out.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
  out = out.replace(/\*(.+?)\*/g, "<em>$1</em>");
  return out;
}

function renderMarkdown(md) {
  const lines = String(md || "").split("\n");
  const html = [];
  let inList = false;
  for (const raw of lines) {
    const line = raw.trim();
    if (!line) {
      if (inList) {
        html.push("</ul>");
        inList = false;
      }
      continue;
    }
    if (line.startsWith("- ") || line.startsWith("* ")) {
      if (!inList) {
        html.push("<ul>");
        inList = true;
      }
      html.push(`<li>${inlineMd(line.slice(2))}</li>`);
    } else {
      if (inList) {
        html.push("</ul>");
        inList = false;
      }
      html.push(`<p>${inlineMd(line)}</p>`);
    }
  }
  if (inList) html.push("</ul>");
  return html.join("");
}

/* --- TABLE FORMATTING & CSV EXPORT --- */

function formatCell(val, fmt) {
  if (val === "REDACTED") return { text: "REDACTED", cls: "cell-redacted" };
  if (val === null || val === undefined) return { text: "—", cls: "cell-suppressed" };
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

function buildSortableTable(container, visual) {
  const cols = visual.columns || [];
  let rows = [...(visual.rows || [])];
  let sortCol = null;
  let sortAsc = false;

  const scroll = document.createElement("div");
  scroll.className = "table-scroll";
  const table = document.createElement("table");
  table.className = "data-table";
  scroll.appendChild(table);
  container.innerHTML = "";
  container.appendChild(scroll);

  function paint() {
    table.innerHTML = "";
    const thead = document.createElement("thead");
    const trHead = document.createElement("tr");
    cols.forEach((col) => {
      const th = document.createElement("th");
      const isNum = col.format !== "text";
      if (isNum) th.classList.add("is-num");
      const arrow = sortCol === col.key ? (sortAsc ? " ↑" : " ↓") : "";
      th.textContent = `${col.label}${arrow}`;
      th.addEventListener("click", () => {
        if (sortCol === col.key) sortAsc = !sortAsc;
        else {
          sortCol = col.key;
          sortAsc = col.format === "text";
        }
        rows.sort((a, b) => {
          const av = a[col.key];
          const bv = b[col.key];
          if (av === bv) return 0;
          if (av === null || av === undefined || av === "REDACTED") return 1;
          if (bv === null || bv === undefined || bv === "REDACTED") return -1;
          if (col.format === "text") return sortAsc ? String(av).localeCompare(String(bv)) : String(bv).localeCompare(String(av));
          return sortAsc ? Number(av) - Number(bv) : Number(bv) - Number(av);
        });
        paint();
      });
      trHead.appendChild(th);
    });
    thead.appendChild(trHead);
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    rows.forEach((row) => {
      const tr = document.createElement("tr");
      cols.forEach((col) => {
        const td = document.createElement("td");
        if (col.format !== "text") td.classList.add("is-num");
        const { text, cls } = formatCell(row[col.key], col.format);
        td.textContent = row.suppressed && col.format !== "text" && row[col.key] === null ? "Suppressed (<5)" : text;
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

function createVisualCard(visual, { question = "", provenance = {}, mode = "chat", pinId = null, accessDenied = false, accessDeniedReason = null }) {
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
  els.drawerScrim.hidden = false;
  els.drawer.hidden = false;
  els.drawerClose.focus();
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

async function loadAndRenderDashboard() {
  const activeRole = state.roles.find((r) => r.id === state.roleId);
  els.dashboardScope.textContent = activeRole ? `${activeRole.label} | ${activeRole.scope_summary}` : "";
  els.dashboardGrid.innerHTML = "";

  const res = await fetch("api/pins/refresh", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ role_id: state.roleId }),
  });
  if (!res.ok) return;
  const data = await res.json();
  const pins = data.pins || [];
  state.pins = pins;
  els.pinCount.textContent = String(pins.length);
  els.pinCount.hidden = pins.length === 0;

  if (!pins.length) {
    els.dashboardEmpty.hidden = false;
    return;
  }
  els.dashboardEmpty.hidden = true;

  pins.forEach((pin) => {
    const card = createVisualCard(pin.visual, {
      question: pin.question,
      provenance: pin.provenance,
      mode: "dashboard",
      pinId: pin.id,
      accessDenied: Boolean(pin.access_denied),
      accessDeniedReason: pin.access_denied_reason,
    });
    els.dashboardGrid.appendChild(card);
  });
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
  loading.textContent = "Querying OPM, FEVS, and O*NET cubes...";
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
        history: state.history.slice(-6),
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

    const prose = document.createElement("div");
    prose.className = data.access_denied ? "access-notice" : "turn-prose";
    prose.innerHTML = renderMarkdown(data.answer_markdown);
    turn.appendChild(prose);

    (data.visuals || []).forEach((vis) => {
      turn.appendChild(
        createVisualCard(vis, {
          question: msg,
          provenance: data.provenance,
          mode: "chat",
        })
      );
    });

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
    window.scrollTo({ top: document.body.scrollHeight, behavior: "smooth" });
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
    els.promptList.innerHTML = "";
    (cData.suggested_prompts || []).forEach((item) => {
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
