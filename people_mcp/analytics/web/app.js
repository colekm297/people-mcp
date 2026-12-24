import { renderChart } from "./charts.js";

const DEFAULT_FILTERS = { window: "13m", department: "", major_function: "", workforce_cut: "" };

const state = {
  tab: "chat",
  roleId: "enterprise_analyst",
  defaultRoleId: "enterprise_analyst",
  roles: [],
  sessionId: null,
  history: [],
  sessions: [],
  pins: [],
  pinnedVisualIds: new Map(), // visualId -> pinId
  catalog: null,
  filters: { ...DEFAULT_FILTERS },
  libraryTopic: "all",
  orderNote: "",
  busy: false,
};

const $ = (id) => document.getElementById(id);

const els = {
  body: document.body,
  bar: $("bar"),
  brandBtn: $("brand-btn"),
  seg: $("seg"),
  tabBtns: Array.from(document.querySelectorAll(".tab-btn")),
  viewChat: $("view-chat"),
  viewDashboard: $("view-dashboard"),
  chatContext: $("chat-context"),
  ctxNewBtn: $("ctx-new-btn"),
  turnPager: $("turn-pager"),
  turnPrev: $("turn-prev"),
  turnNext: $("turn-next"),
  turnCount: $("turn-count"),
  roleSelect: $("role-select"),
  roleFull: $("role-full"),
  roleShort: $("role-short"),
  ctxRoleSelect: $("ctx-role-select"),
  ctxRoleFull: $("ctx-role-full"),
  ctxRoleShort: $("ctx-role-short"),
  windowPick: $("window-pick"),
  windowSelect: $("window-select"),
  windowShort: $("window-short"),
  ctxWindowPick: $("ctx-window-pick"),
  ctxWindowSelect: $("ctx-window-select"),
  ctxWindowShort: $("ctx-window-short"),
  capitolArt: $("capitol-art"),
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
  libraryTopic: $("library-topic"),
  libraryTopicName: $("library-topic-name"),
  librarySearch: $("library-search"),
  libraryBody: $("library-body"),
  libraryClose: $("library-close"),
  drawer: $("detail-drawer"),
  drawerScrim: $("drawer-scrim"),
  drawerTitle: $("drawer-title"),
  drawerBody: $("drawer-body"),
  drawerClose: $("drawer-close"),
  tooltip: $("chart-tooltip"),
};

/* Engraved US Capitol dome + vermilion sun illustration (deterministic seed). */
function capitolEngraving() {
  let seed = 80431;
  const random = () => {
    seed = (1664525 * seed + 1013904223) >>> 0;
    return seed / 4294967296;
  };
  const times = (n, fn) => Array.from({ length: n }, (_, i) => fn(i)).join("");
  const c = "#142f4b";
  const p = "#faf8f1";
  const b = "#91aabe";
  const shade = "url(#etch)";
  const texture = '<filter id="print"><feTurbulence type="fractalNoise" baseFrequency=".64" numOctaves="3" stitchTiles="stitch"/></filter>';
  const rect = (x, y, w, h, f = p, s = c) => `<rect x="${x}" y="${y}" width="${w}" height="${h}" fill="${f}" stroke="${s}"/>`;
  const line = (x1, y1, x2, y2, col = c) => `<path d="M${x1} ${y1}L${x2} ${y2}" stroke="${col}"/>`;
  const col = (x, y, h, w) =>
    `<g transform="translate(${x} ${y})">${rect(-w * 0.44, 6, w * 0.88, h - 12)}${rect(0, 6, w * 0.44, h - 12, shade)}${rect(-w * 0.74, 0, w * 1.48, 3)}${rect(-w * 0.63, 3, w * 1.26, 3)}${rect(-w * 0.6, h - 6, w * 1.2, 3)}${rect(-w * 0.76, h - 3, w * 1.52, 3)}${line(-w * 0.21, 8, -w * 0.21, h - 7)}</g>`;
  const ledge = (x, y, w) =>
    `${rect(x, y, w, 3)}${rect(x + 2, y + 3, w - 4, 3, c)}${rect(x + 4, y + 6, w - 8, 4)}${times(Math.floor(w / 6) - 1, (i) => rect(x + 4 + i * 6, y + 6, 2, 3, c, "none"))}`;
  const wing = (x, y, w, n) =>
    `<g transform="translate(${x} ${y})">${rect(0, 0, w, 146)}${rect(0, 15, w, 65, shade)}${times(n, (i) => `${rect(9 + (i * (w - 16)) / n, 21, 9, 18, c)}${rect(9 + (i * (w - 16)) / n, 47, 9, 25, c)}${rect(9 + (i * (w - 16)) / n, 92, 10, 23, c)}${col(6 + (i * (w - 16)) / n, 10, 67, 5)}`)}${ledge(-2, -1, w + 4)}${ledge(-1, 77, w + 2)}${rect(2, -10, w - 4, 8)}${times(n * 2, (i) => rect(4 + (i * (w - 6)) / (n * 2), -8, 3, 5, c, "none"))}</g>`;
  const tree = (x, y, r) =>
    `<g transform="translate(${x} ${y})">${times(42, () => {
      const a = random() * 6.28;
      const t = Math.sqrt(random());
      const cx = t * Math.cos(a) * r;
      const cy = t * Math.sin(a) * r * 0.74;
      return `<circle cx="${cx}" cy="${cy}" r="${r * (0.12 + random() * 0.23)}" fill="${c}"/>`;
    })}${times(94, () => {
      const tx = random() * r * 1.85 - r * 0.95;
      const ty = random() * r * 0.75 - r * 0.75 + ((tx * tx) / r) * 0.31;
      return line(tx, ty, tx - 2, ty + random() * 4, b);
    })}</g>`;

  return `<svg viewBox="0 0 720 560" xmlns="http://www.w3.org/2000/svg" aria-hidden="true"><defs>${texture}<pattern id="etch" patternUnits="userSpaceOnUse" width="3.1" height="3.1" patternTransform="rotate(31)"><rect width="3.1" height="3.1" fill="${p}"/><rect width="1.55" height="3.1" fill="${c}"/></pattern><clipPath id="dome"><path d="M263 268Q267 159 360 136Q453 159 457 268Z"/></clipPath></defs>
<circle cx="470" cy="226" r="173" fill="#de5338"/>
<g fill="none" stroke="${p}" stroke-width="1.2">${times(66, (i) => line(298, 224 + i * 2.6, 645, 224 + i * 2.6, p))}</g>
<g fill="${p}" stroke="${c}" stroke-width="1.2" stroke-linejoin="round">
${times(5, (i) => {
  const x = [54, 496, 137, 476, 15][i];
  const y = [220, 191, 290, 303, 352][i];
  const s = [1, 0.93, 0.65, 1.23, 0.85][i];
  return `<g transform="translate(${x} ${y}) scale(${s})"><path d="M0 0h190M16 -5h158M36 -10q13 -6 30 -5q21 -23 46 -7q25 -3 29 6q11 -1 17 6Z" stroke="${b}"/>${times(8, (j) => line(16 + random() * 127, 5 + j * 3, 176 + random() * 34, 5 + j * 3, b))}</g>`;
})}
<g stroke-width="2" fill="none">${[[122, 135, 1.3], [175, 108, 0.9], [206, 140, 0.75], [603, 83, 1.1], [643, 104, 0.7]].map(([x, y, s]) => `<path transform="translate(${x} ${y}) scale(${s})" d="M-10 -4Q-3 -4 0 1Q4 -6 13 -7"/>`).join("")}</g>
<path d="M353 92l-3 -13 7 -20 -3 -10 6 -7 6 8 -2 12 7 22 -4 8Z" fill="${c}"/>
${rect(349, 87, 22, 7)}${ledge(342, 94, 36)}${rect(346, 104, 28, 29, c)}${times(5, (i) => rect(347 + 6 * i, 103, 2, 25, p, "none"))}${ledge(338, 129, 44)}
<g clip-path="url(#dome)"><rect x="261" y="135" width="200" height="136" fill="${p}"/><path d="M371 135Q410 172 380 268H465V135" fill="${shade}"/>
${times(36, (i) => line(260, 143 + i * 3.5, 458, 143 + i * 3.5, i % 3 ? b : c))}
${times(23, (i) => {
  const d = (i - 11) / 11;
  return `<path d="M${360 + 16 * d} 137Q${360 + 94 * d} 172 ${360 + 98 * d} 269" stroke-width="3.8" stroke="${p}" fill="none"/><path d="M${360 + 16 * d} 137Q${360 + 94 * d} 172 ${360 + 98 * d} 269" fill="none"/>`;
})}</g>
<path d="M263 266Q267 159 360 136Q453 159 457 266" fill="none" stroke-width="2"/>
${ledge(319, 150, 82)}${ledge(279, 210, 162)}${rect(275, 219, 170, 31, shade)}${times(13, (i) => rect(281 + i * 12.6, 224, 6, 16, c) + rect(282 + i * 12.6, 226, 2, 12, p, "none"))}${ledge(263, 246, 194)}
${rect(264, 256, 192, 65, c)}${times(17, (i) => col(268 + (184 * (1 - Math.cos((i * Math.PI) / 16))) / 2, 257, 55, 7))}${ledge(250, 312, 220)}${rect(258, 322, 204, 64, shade)}${times(15, (i) => rect(265 + 13 * i, 328, 7, 19, c))}
${wing(46, 375, 176, 8)}${wing(501, 375, 176, 8)}${wing(164, 355, 391, 17)}
${rect(230, 368, 260, 99, c)}${times(12, (i) => col(241 + i * 21.6, 377, 90, 12))}
<path d="M211 371L360 306L509 371Z" stroke-width="2"/><path d="M225 368L360 313L495 368Z" fill="${shade}"/><path d="M245 363L360 320L475 363Z"/>
${times(17, (i) => {
  const x = 272 + i * 11;
  const y = 355 - (8 - Math.abs(i - 8)) * 3.4;
  return `<circle cx="${x}" cy="${y}" r="2.5"/><path d="M${x - 5} 361l5 ${y - 361} 6 ${361 - y}Z" fill="${c}"/>`;
})}
${ledge(213, 370, 294)}${ledge(216, 466, 288)}
${times(10, (i) => rect(231 - i * 4, 476 + i * 3, 258 + i * 8, 3))}
${[[-2, 464, 60], [50, 445, 62], [123, 464, 52], [166, 480, 48], [643, 446, 67], [698, 472, 52], [578, 462, 46], [530, 487, 37]].map((a) => tree(...a)).join("")}
${rect(0, 504, 720, 6, c)}${times(28, (i) => {
  const x = random() * 640;
  return line(x, 514 + random() * 28, x + random() * 77, 514 + (i % 7) * 3, b);
})}
</g><rect width="720" height="554" filter="url(#print)" opacity=".11" style="mix-blend-mode:multiply"/></svg>`;
}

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
  if (val == null || (fmt !== "text" && val === "")) return { text: "n/a", cls: "cell-suppressed" };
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
  return row.suppressed && col.format !== "text" && (row[col.key] === null || row[col.key] === "") ? "Suppressed" : text;
}

function buildSortableTable(container, visual) {
  // Saved and generated tables may call a text column "string".
  const cols = (visual.columns || []).map(col =>
    col.format === "string" ? { ...col, format: "text" } : col
  );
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

  // Phone and tablet read a table with the page, and a row inside the sideways scroller cannot stick
  // to the page. So a copy of the table, cut off under its header row, rides under the masthead and
  // follows the sideways pan. Being a full copy, its columns are as wide as the real ones by layout.
  const pin = document.createElement("div");
  pin.className = "table-pin";
  pin.setAttribute("aria-hidden", "true");
  container.append(pin, scroll);
  scroll.addEventListener("scroll", () => { pin.scrollLeft = scroll.scrollLeft; }, { passive: true });
  pin.addEventListener("click", (e) => {
    const th = e.target.closest("th");
    if (th) table.tHead.rows[0].cells[th.cellIndex].click();
  });
  function syncPin() {
    if (!table.tHead || !pin.offsetWidth) return; // not drawn yet, or a laptop, where the header sticks in CSS
    const copy = table.cloneNode(true);
    copy.querySelectorAll("th").forEach((th) => th.removeAttribute("tabindex"));
    copy.tBodies[0].inert = true;
    pin.replaceChildren(copy);
    const h = `${table.tHead.getBoundingClientRect().height + 1}px`; // the label row and the rule under it
    pin.style.height = h;
    scroll.style.setProperty("--pin-h", h);
    pin.scrollLeft = scroll.scrollLeft;
  }
  if (typeof ResizeObserver !== "undefined") new ResizeObserver(syncPin).observe(table);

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
    syncPin();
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

function createVisualCard(visual, { question = "", provenance = {}, mode = "chat", pinId = null, accessDenied = false, accessDeniedReason = null, reorder = null, animate = true }) {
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
    // Net change and active payroll change compare snapshots. Their baseline precedes the first month of activity.
    const args = visual.query_spec?.args;
    if (
      (args?.chart_mode === "headcount_change" || args?.chart_mode === "active_payroll_delta")
      && !args.start_period
      && !args.end_period
    ) {
      const period = catalogWindows().find((w) => w.id === args.window);
      if (period?.base_period && period.end_period) {
        const month = (ym) => new Date(+ym.slice(0, 4), +ym.slice(4) - 1, 1)
          .toLocaleDateString("en-US", { month: "short", year: "numeric" });
        sub.textContent = args.chart_mode === "active_payroll_delta"
          ? `${month(period.base_period)} to ${month(period.end_period)} | Annualized base pay, non-redacted OPM records`
          : `${month(period.base_period)} to ${month(period.end_period)}`;
      }
    }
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
    detBtn.addEventListener("click", () => openProvenanceDrawer({ ...provenance, double_check: visual.provenance?.double_check || provenance?.double_check }, detBtn, visual.query_spec?.args));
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
  if (visual.kind === "chart") renderChart(body, visual, els.tooltip, { animate });
  else buildSortableTable(body, visual);

  const src = document.createElement("p");
  src.className = "visual-source";
  const dsList = Array.isArray(provenance?.datasets) ? provenance.datasets.filter(Boolean) : [];
  const ds = dsList.length ? dsList.slice(0, 3).join("; ") : "U.S. Office of Personnel Management";
  src.textContent = `Source: ${ds}`;
  card.appendChild(src);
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
    const sectionEl = document.createElement("section");
    sectionEl.className = "metric-cat";
    const h = document.createElement("h3");
    h.className = "metric-cat-head";
    h.textContent = c.name;
    sectionEl.appendChild(h);
    if (c.description) {
      const d = document.createElement("p");
      d.className = "metric-def";
      d.textContent = c.description;
      sectionEl.appendChild(d);
    }
    (c.metrics || []).forEach((m) => {
      const row = document.createElement("div");
      row.className = "metric-item";
      const name = document.createElement("p");
      name.className = "metric-name";
      name.textContent = m.name;
      row.appendChild(name);
      const def = document.createElement("p");
      def.className = "metric-def";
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
        f.className = "metric-meta";
        const b = document.createElement("strong");
        b.textContent = `${label}: `;
        f.appendChild(b);
        f.appendChild(document.createTextNode(text));
        row.appendChild(f);
      });
      const ask = document.createElement("button");
      ask.type = "button";
      ask.className = "metric-ask";
      ask.innerHTML = `${icon("i-go", "ic ic-sm")}<span>Ask about this</span>`;
      ask.setAttribute("aria-label", `Ask about ${m.name}`);
      ask.addEventListener("click", () => {
        drawerReturn = null;
        closeDrawer();
        switchTab("chat");
        sendMessage(`Tell me about ${m.name}`);
      });
      row.appendChild(ask);
      sectionEl.appendChild(row);
    });
    els.drawerBody.appendChild(sectionEl);
  });
  showDrawer("Metrics", trigger);
}

function section(title, html) {
  return `<div class="detail-section"><h3>${escapeHtml(title)}</h3>${html}</div>`;
}

function openProvenanceDrawer(prov, trigger, args = {}) {
  const p = prov || {};
  const list = (items) => `<ul>${items.map((d) => `<li>${escapeHtml(d)}</li>`).join("")}</ul>`;
  const clean = (t) => String(t ?? "").replace(/\s*\u00b7\s*/g, ", ");
  const sqlRan = (p.sql_executed || []).map((q) => (typeof q === "string" ? q : q && (q.sql || q.query))).filter(Boolean);
  const formulas = Array.isArray(p.formulas_and_terms) ? p.formulas_and_terms : [];

  const parts = [];

  // 1. Literal formulas & plain-English definitions of every term used
  if (formulas.length) {
    const cards = formulas
      .map(
        (f) => `<div class="formula-card">
          <div class="formula-term">${escapeHtml(f.term)}</div>
          <p class="formula-meaning">${escapeHtml(f.meaning)}</p>
          <div class="formula-math">${escapeHtml(f.formula)}</div>
        </div>`
      )
      .join("");
    parts.push(section("Formulas & definitions", `<div class="formula-list">${cards}</div>`));
  }

  // Use the saved query for this answer, even if the sidebar has since changed.
  const scopeLines = [];
  const departments = args?.departments ?? args?.department_codes;
  if (Array.isArray(departments) && departments.length) {
    scopeLines.push(departments.map(code => {
      const dept = catalogDepartments().find(d => d.code === code);
      return dept?.short_name || dept?.name || code;
    }).join(", "));
  }
  const bureaus = args?.sub_agencies ?? args?.sub_agency_codes;
  if (Array.isArray(bureaus) && bureaus.length) scopeLines.push(bureaus.join(", "));
  if (Array.isArray(args?.major_functions) && args.major_functions.length) {
    scopeLines.push(args.major_functions.join(", "));
  }
  const hasScope = scopeLines.length > 0;
  if (p.window_label) scopeLines.push(clean(p.window_label));
  if (scopeLines.length) {
    parts.push(section(hasScope ? "Data scope" : "Time period", `<p>${scopeLines.map(escapeHtml).join("<br>")}</p>`));
  }
  if (!hasScope && p.role_scope) parts.push(section("Role access", `<p>${escapeHtml(p.role_scope)}</p>`));

  if (p.double_check?.line) parts.push(section("Accuracy check", `<p>${escapeHtml(p.double_check.line)}</p>`));

  // 3. Public sources
  if ((p.datasets || []).length) parts.push(section("Public data sources", list(p.datasets)));

  // 4. Privacy & caveats
  const privacyBits = [];
  if (Number(p.cells_suppressed || 0) > 0) {
    const count = Number(p.cells_suppressed);
    privacyBits.push(`<strong>${count}</strong> ${count === 1 ? "row has" : "rows have"} values hidden to protect small groups.`);
  } else {
    privacyBits.push("No values needed to be hidden to protect small groups in this view.");
  }
  if (p.pay_redacted) {
    privacyBits.push("Pay visibility: <strong>Restricted</strong> under the active role.");
  }
  parts.push(section("Privacy protections", `<p>${privacyBits.join("<br>")}</p>`));

  if (p.fallback_note) parts.push(section("Statistical fallback note", `<div class="detail-box">${escapeHtml(p.fallback_note)}</div>`));
  if ((p.caveats || []).length) parts.push(section("Important data notes", list(p.caveats)));

  // 5. Optional collapsed technical query details (hidden by default — zero model/cost clutter)
  if (sqlRan.length) {
    const sqlHtml = sqlRan.map((q) => `<div class="detail-box">${escapeHtml(q)}</div>`).join("");
    parts.push(`<details class="tech-details"><summary>View underlying database query</summary>${sqlHtml}</details>`);
  }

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
  const full = role.short_label || role.label;
  const short = shortRoleName(role);
  if (els.roleSelect) els.roleSelect.value = state.roleId;
  if (els.ctxRoleSelect) els.ctxRoleSelect.value = state.roleId;
  if (els.roleFull) els.roleFull.textContent = full;
  if (els.roleShort) els.roleShort.textContent = short;
  if (els.ctxRoleFull) els.ctxRoleFull.textContent = full;
  if (els.ctxRoleShort) els.ctxRoleShort.textContent = short;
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

function renderDashboardPins({ animate = true } = {}) {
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
      animate,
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
  renderDashboardPins({ animate: false });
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

/* The wait: three civic bars breathe beside the real elapsed seconds count (R17: no synthetic stage guesses). */
function thinkingNode() {
  const node = document.createElement("div");
  node.className = "turn-loading";
  node.setAttribute("role", "status");
  node.innerHTML = `<svg class="eq" viewBox="0 0 28 24" aria-hidden="true">
      <path class="eq-bar" d="M4.2 21.4V9.6c0-.9.6-1.5 1.5-1.5h1.6c.9 0 1.5.6 1.5 1.5v11.8" fill="#142e49" stroke="#142e49"/>
      <path class="eq-bar" d="M11.8 21.4V4.4c0-.9.6-1.5 1.5-1.5h1.6c.9 0 1.5.6 1.5 1.5v17" fill="#b23120" stroke="#b23120"/>
      <path class="eq-bar" d="M19.4 21.4v-7.6c0-.9.6-1.5 1.5-1.5h1.6c.9 0 1.5.6 1.5 1.5v7.6" fill="#2f5d8c" stroke="#2f5d8c"/>
      <path d="M2.4 21.6c7.8-.3 15.6-.3 23.4.1" fill="none" stroke="#142e49" stroke-width="1.4"/>
    </svg><span class="stage-slot"><span class="stage">Checking federal records</span></span><span class="secs"></span>`;
  const secs = node.querySelector(".secs");
  const started = performance.now();
  const timer = setInterval(() => {
    const s = Math.floor((performance.now() - started) / 1000);
    secs.textContent = s >= 2 ? `${s}s` : "";
  }, 250);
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

async function actionFailure(response, fallback) {
  const type = response.headers.get("content-type") || "";
  if (type.includes("application/json")) {
    const data = await response.json().catch(() => null);
    return data?.error || fallback;
  }
  if (type.startsWith("text/plain")) return (await response.text()).trim() || fallback;
  return fallback;
}

/* One editorial Q&A turn (live or restored): left narrative column + right graphic column when visuals exist. */
function appendAssistantTurn(data, question, { followups = true, turnEl = null } = {}) {
  const turn = turnEl || document.createElement("article");
  turn.className = "brief-turn";

  let narrative = turn.querySelector(".turn-narrative");
  if (!narrative) {
    narrative = document.createElement("div");
    narrative.className = "turn-narrative";
    if (question) narrative.appendChild(userNode(question));
    turn.appendChild(narrative);
  }

  let visualSlot = turn.querySelector(".visual-slot");
  if (!visualSlot) {
    visualSlot = document.createElement("div");
    visualSlot.className = "visual-slot";
    turn.appendChild(visualSlot);
  }

  if (String(data.answer_markdown || "").trim()) {
    if (data.access_denied) {
      narrative.appendChild(noticeNode(data.answer_markdown));
    } else {
      const prose = document.createElement("div");
      prose.className = "turn-prose";
      prose.innerHTML = renderMarkdown(data.answer_markdown);
      narrative.appendChild(prose);
    }
  }

  const visuals = data.visuals || [];
  const cards = visuals
    .map((vis) => createVisualCard(vis, { question, provenance: data.provenance, mode: "chat" }))
    .filter(Boolean);
  if (cards.length) turn.classList.add("has-visual");

  const footer = document.createElement("div");
  footer.className = "turn-footer";

  // Keep feedback with this answer. Repeated retries replace the message.
  const actionError = document.createElement("p");
  actionError.className = "viz-err";
  actionError.setAttribute("role", "alert");
  function showActionError(message) {
    if (!message) {
      actionError.remove();
      return;
    }
    narrative.appendChild(actionError);
    actionError.textContent = message;
    if (actionError.isConnected && actionError.getBoundingClientRect().bottom > els.tray.getBoundingClientRect().top) {
      actionError.scrollIntoView({ block: "nearest" });
    }
  }
  const vctx = data.visual_context || null;
  const hasChart = visuals.some((v) => v && v.kind === "chart");
  if (vctx && vctx.can_visualize !== false && !data.access_denied && !hasChart) {
    const vizBtn = document.createElement("button");
    vizBtn.type = "button";
    vizBtn.className = "viz-btn";
    vizBtn.innerHTML = `${icon("i-chart")}<span>Visualize this</span>`;
    vizBtn.addEventListener("click", async () => {
      showActionError("");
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
        if (!res.ok) throw new Error(await actionFailure(res, "Unable to visualize this answer."));
        const payload = await res.json();
        if (!vizBtn.isConnected) return;
        if (!payload.visual) {
          throw new Error(payload.error || "Unable to visualize this answer.");
        }
        // Activate 2-column layout BEFORE appending so the chart measures its exact column width.
        turn.classList.add("has-visual");
        const newCard = createVisualCard(payload.visual, {
          question,
          provenance: data.provenance,
          mode: "chat",
        });
        if (newCard) {
          visualSlot.appendChild(newCard);
          vizBtn.remove();
          // The chart measures itself on the next frame. Leave room for the fixed tray.
          requestAnimationFrame(() => requestAnimationFrame(() => {
            if (!newCard.isConnected) return;
            const stacked = matchMedia("(max-width: 1020px)").matches;
            newCard.scrollIntoView({
              block: stacked ? "start" : "nearest",
              behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
            });
          }));
        }
      } catch (err) {
        vizBtn.disabled = false;
        vizBtn.querySelector("span").textContent = "Visualize this";
        showActionError(err.message || "Could not build chart.");
      }
    });
    footer.appendChild(vizBtn);
  }

  const hasTable = visuals.some((v) => v && v.kind === "table");
  if (vctx && !data.access_denied && !hasTable) {
    const csvBtn = document.createElement("button");
    csvBtn.type = "button";
    csvBtn.className = "quiet-btn";
    csvBtn.innerHTML = `${icon("i-save")}<span>CSV</span>`;
    csvBtn.title = "Download data as CSV";
    csvBtn.addEventListener("click", async () => {
      showActionError("");
      csvBtn.disabled = true;
      try {
        const res = await fetch("api/export-csv", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ role_id: state.roleId, visual_context: vctx }),
        });
        if (!res.ok) {
          showActionError(await actionFailure(res, "Could not download CSV. Please try again."));
          return;
        }
        const blob = await res.blob();
        if (!csvBtn.isConnected) return; // The reader changed roles or closed this conversation.
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        const cd = res.headers.get("Content-Disposition") || "";
        const m = cd.match(/filename="([^"]+)"/);
        a.download = m ? m[1] : "federal-workforce-data.csv";
        a.click();
        URL.revokeObjectURL(url);
      } catch {
        showActionError("Could not download CSV. Please try again.");
      } finally {
        csvBtn.disabled = false;
      }
    });
    footer.appendChild(csvBtn);
  }

  const provBtn = document.createElement("button");
  provBtn.type = "button";
  provBtn.className = "quiet-btn";
  provBtn.innerHTML = `${icon("i-info")}<span>How this was calculated</span>`;
  provBtn.addEventListener("click", () => openProvenanceDrawer(data.provenance, provBtn, data.visual_context?.args));
  footer.appendChild(provBtn);

  narrative.appendChild(footer);

  const asks = followups ? (data.followups || []).filter((f) => String(f || "").trim()).slice(0, 2) : [];
  if (asks.length) {
    const fWrap = document.createElement("div");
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
    turn.appendChild(fWrap);
  }

  if (!turn.parentNode) els.messages.appendChild(turn);
  // Cards are attached once the turn is in the page, so every chart draws at its real width.
  cards.forEach((card) => visualSlot.appendChild(card));
  syncTurnPager();
  return turn;
}

let activeTurnIdx = 0;

function conversationTurns() {
  return Array.from(els.messages.querySelectorAll(":scope > .brief-turn"));
}

function syncTurnPager() {
  if (!els.turnPager) return;
  const turns = conversationTurns();
  const total = turns.length;
  els.turnPager.hidden = total < 2;
  if (total < 2) {
    activeTurnIdx = 0;
    return;
  }
  const anchor = Math.max(els.bar.getBoundingClientRect().bottom, els.chatContext.getBoundingClientRect().bottom) + 24;
  let best = 0;
  let bestDist = Infinity;
  turns.forEach((t, idx) => {
    const rect = t.getBoundingClientRect();
    // The top of a long answer can be far offscreen while the reader is still on it.
    const d = Math.max(rect.top - anchor, anchor - rect.bottom, 0);
    if (d < bestDist) {
      bestDist = d;
      best = idx;
    }
  });
  activeTurnIdx = best;
  els.turnCount.textContent = `${activeTurnIdx + 1} / ${total}`;
  els.turnPrev.disabled = activeTurnIdx <= 0;
  els.turnNext.disabled = activeTurnIdx >= total - 1;
}

function jumpToTurn(delta) {
  const turns = conversationTurns();
  if (turns.length < 2) return;
  const targetIdx = Math.max(0, Math.min(turns.length - 1, activeTurnIdx + delta));
  activeTurnIdx = targetIdx;
  const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  turns[targetIdx].scrollIntoView({ block: "start", behavior: reduce ? "instant" : "smooth" });
  els.turnCount.textContent = `${targetIdx + 1} / ${turns.length}`;
  els.turnPrev.disabled = targetIdx <= 0;
  els.turnNext.disabled = targetIdx >= turns.length - 1;
}

function clearFollowups() {
  els.messages.querySelectorAll(".followups").forEach((n) => n.remove());
}

// A role change, new chat or newer session selection supersedes pending responses.
let conversationToken = 0;

async function sendMessage(text) {
  const msg = text.trim();
  if (!msg || state.busy) return;
  const token = ++conversationToken;
  const typedHere = document.activeElement === els.composerInput;
  const finePointer = window.matchMedia("(hover: hover) and (pointer: fine)").matches;
  // On a touch screen the keyboard goes away on send so the answer can be read.
  if (!finePointer) els.composerInput.blur();
  stopDictation();
  state.busy = true;
  els.sendBtn.disabled = true;
  clearFollowups();

  const pendingTurn = document.createElement("article");
  pendingTurn.className = "brief-turn";
  const pendingNarrative = document.createElement("div");
  pendingNarrative.className = "turn-narrative";
  pendingNarrative.appendChild(userNode(msg));
  const loading = thinkingNode();
  pendingNarrative.appendChild(loading);
  pendingTurn.appendChild(pendingNarrative);
  els.messages.appendChild(pendingTurn);
  setMode();
  requestAnimationFrame(() => pendingTurn.scrollIntoView({ block: "start", behavior: "smooth" }));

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
    if (token !== conversationToken) return;

    if (!res.ok) {
      pendingNarrative.appendChild(noticeNode(data.error || "Unable to answer that right now."));
      return;
    }

    state.sessionId = data.session_id;
    syncHash();
    state.history.push({ role: "user", content: msg });
    state.history.push({ role: "assistant", content: data.answer_markdown || "" });

    const turn = appendAssistantTurn(data, msg, { turnEl: pendingTurn });
    turn.scrollIntoView({ block: "start", behavior: "smooth" });
    loadSessions();
  } catch (err) {
    loading.stop();
    loading.remove();
    if (token !== conversationToken) return;
    pendingNarrative.appendChild(noticeNode(`Connection error: ${err.message}`));
  } finally {
    if (token === conversationToken) {
      state.busy = false;
      els.sendBtn.disabled = false;
      // Focus comes back only on a mouse-and-keyboard screen, and only if the question was typed here.
      if (typedHere && finePointer) els.composerInput.focus({ preventScroll: true });
    }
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
  const token = ++conversationToken;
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
  if (!session || token !== conversationToken) return;
  if (overlayPanels()) closePanels();
  state.sessionId = session.id;
  switchTab("chat");
  state.history = [];
  els.messages.innerHTML = "";
  const msgs = session.messages || [];
  let pendingQuestion = "";
  let lastTurn = null;
  msgs.forEach((m, i) => {
    if (m.role === "user") {
      pendingQuestion = m.content || "";
      state.history.push({ role: "user", content: pendingQuestion });
    } else {
      const data = { ...(m.payload || { answer_markdown: m.content }), message_id: m.id, session_id: session.id };
      const isLast = !msgs.slice(i + 1).some((n) => n.role !== "user");
      lastTurn = appendAssistantTurn(data, pendingQuestion, { followups: isLast });
      pendingQuestion = "";
      state.history.push({ role: "assistant", content: data.answer_markdown || m.content || "" });
    }
  });
  if (pendingQuestion) {
    const orphan = document.createElement("article");
    orphan.className = "brief-turn";
    const nar = document.createElement("div");
    nar.className = "turn-narrative";
    nar.appendChild(userNode(pendingQuestion));
    orphan.appendChild(nar);
    els.messages.appendChild(orphan);
    lastTurn = orphan;
  }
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

function catalogWindows() {
  const opts = (state.catalog && state.catalog.filter_options) || {};
  return opts.windows || [{ id: "13m", label: "All dates (Sep 2025 – Sep 2026)", short_label: "All dates" }];
}

function windowShortLabel(winId) {
  const found = catalogWindows().find((w) => w.id === winId);
  if (found && found.short_label) return found.short_label;
  return winId === "13m" ? "All dates" : String(winId || "All dates");
}

function fillFilterSelects() {
  const opts = (state.catalog && state.catalog.filter_options) || {};
  const windows = catalogWindows();
  const cuts = opts.workforce_cuts || [{ id: "", label: "All employees" }];
  const functions = (state.catalog && state.catalog.functions) || [];

  const shortWindowLabel = (w) => {
    if (w.id !== "13m") return w.label;
    const m = String(w.label || "").match(/\(([^)]+)\)/);
    return m ? `All dates (${m[1].replace(/\s*[–—-]\s*/, " to ")})` : w.label;
  };
  els.fWindow.replaceChildren(...windows.map((w) => option(w.id, shortWindowLabel(w))));
  [els.windowSelect, els.ctxWindowSelect].filter(Boolean).forEach((sel) => {
    sel.replaceChildren(...windows.map((w) => option(w.id, shortWindowLabel(w))));
  });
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
      option("", `All ${depts.length || 8} agencies`),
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
  const shortWin = windowShortLabel(state.filters.window);
  const winSet = filterIsSet("window");
  [
    [els.windowSelect, els.windowShort, els.windowPick],
    [els.ctxWindowSelect, els.ctxWindowShort, els.ctxWindowPick],
  ].forEach(([sel, lbl, pick]) => {
    if (!sel || !lbl || !pick) return;
    sel.value = state.filters.window;
    lbl.textContent = shortWin;
    pick.classList.toggle("is-set", winSet);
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

const overlayPanels = () => !window.matchMedia("(min-width: 1260px)").matches;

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
  // Left docks beside the page on wide screens (>= 1260px); right always overlays cleanly.
  els.panelScrim.classList.toggle("is-open", right || (overlayPanels() && left));
}

function togglePanel(which, force) {
  const isLeft = which === "left";
  const panel = isLeft ? els.historyPanel : els.filterPanel;
  const toggle = isLeft ? els.historyToggle : els.filterToggle;
  const open = force === undefined ? !panel.classList.contains("is-open") : force;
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

function libraryMatches(prompt, tokens) {
  if (!tokens.length) return true;
  const hay = `${prompt.title} ${prompt.prompt}`.toLowerCase();
  return tokens.every((t) => hay.includes(t));
}

function fillLibraryTopics() {
  const groups = libraryGroups();
  if (state.libraryTopic !== "all" && !groups.some((g) => g.id === state.libraryTopic)) state.libraryTopic = "all";
  els.libraryTopic.replaceChildren(option("all", "All topics"), ...groups.map((g) => option(g.id, g.label)));
  els.libraryTopic.value = state.libraryTopic;
  els.libraryTopicName.textContent = els.libraryTopic.selectedOptions[0]?.textContent || "All topics";
}

function promptButton(pr) {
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
  return b;
}

function paintLibrary() {
  const groups = libraryGroups();
  const tokens = els.librarySearch.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const shown = (state.libraryTopic === "all" ? groups : groups.filter((g) => g.id === state.libraryTopic))
    .map((g) => ({ ...g, prompts: (g.prompts || []).filter((pr) => libraryMatches(pr, tokens)) }))
    .filter((g) => g.prompts.length);
  const headed = state.libraryTopic === "all";
  els.libraryBody.replaceChildren();
  if (!shown.length) {
    const p = document.createElement("p");
    p.className = "panel-empty";
    p.textContent = groups.length ? "No prompts match." : "The prompt library is not available right now.";
    els.libraryBody.appendChild(p);
    return;
  }
  shown.forEach((g) => {
    const sec = document.createElement("section");
    sec.className = "lib-group";
    if (headed) {
      const h = document.createElement("h3");
      h.className = "lib-group-name";
      h.textContent = g.label;
      sec.appendChild(h);
    }
    g.prompts.forEach((pr) => sec.appendChild(promptButton(pr)));
    els.libraryBody.appendChild(sec);
  });
}

function openLibrary(trigger) {
  libraryReturn = trigger || null;
  els.composerInput.blur();
  els.librarySearch.value = "";
  fillLibraryTopics();
  paintLibrary();
  els.libraryBody.scrollTop = 0;
  els.library.inert = false;
  els.library.classList.add("is-open");
  els.libraryScrim.classList.add("is-open");
  // Typing starts at once with a keyboard; a phone keeps its keyboard down until the box is tapped.
  if (window.matchMedia("(hover: hover) and (pointer: fine)").matches) els.librarySearch.focus({ preventScroll: true });
  else els.libraryClose.focus({ preventScroll: true });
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
  // A sideways drag is a panel swipe only on the page itself. On a wide table it pans the table,
  // and inside the library or the detail sheet the panel would open behind them.
  const pan = e.target.closest?.(".table-scroll, .table-pin");
  const own = (pan && pan.scrollWidth > pan.clientWidth) || e.target.closest?.(".library, .drawer, .scrim");
  swipeStart = own ? null : { x: t.clientX, y: t.clientY, w: window.innerWidth };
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
  if (els.emptyState) els.emptyState.hidden = compact;
  if (els.chatContext) els.chatContext.hidden = !compact || state.tab === "dashboard";
  fitPlaceholder();
  requestAnimationFrame(syncTrayHeight);
}

function placeSeg() {
  // Active tab underline is pure CSS (::after vermilion rule).
}

// Where the reader was on each tab, so a look at the other tab does not lose the place (R8).
const tabPlace = { chat: 0, dashboard: 0 };

function switchTab(tab, { resume = false } = {}) {
  const from = state.tab;
  if (from !== tab) tabPlace[from] = window.scrollY;
  state.tab = tab;
  els.tabBtns.forEach((btn) => {
    const active = btn.dataset.tab === tab;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });
  els.viewChat.hidden = tab !== "chat";
  els.viewDashboard.hidden = tab !== "dashboard";
  syncHash();
  setMode();
  window.scrollTo({ top: resume && from !== tab ? tabPlace[tab] : 0 });
  if (tab === "dashboard") loadAndRenderDashboard();
}

/* Every view has its own address (R30): #chat, #chat/<id>, #dashboard. A chat asked under a
   scoped role carries that role too, since the server only opens a chat for the role that owns it. */
function hashFor() {
  if (state.tab === "dashboard") return "#dashboard";
  if (!state.sessionId) return "#chat";
  const role = state.roleId !== state.defaultRoleId ? `?as=${encodeURIComponent(state.roleId)}` : "";
  return `#chat/${encodeURIComponent(state.sessionId)}${role}`;
}

function syncHash() {
  const want = hashFor();
  if (location.hash !== want) history.replaceState(null, "", want);
}

function readHash() {
  const m = /^#chat\/([^?]+)(?:\?as=([\w-]+))?$/.exec(location.hash);
  if (m) return { tab: "chat", sessionId: decodeURIComponent(m[1]), roleId: m[2] || null };
  return { tab: location.hash === "#dashboard" ? "dashboard" : "chat", sessionId: null, roleId: null };
}

async function followHash() {
  const want = readHash();
  if (want.roleId && want.roleId !== state.roleId && state.roles.some((r) => r.id === want.roleId)) {
    els.roleSelect.value = want.roleId;
    els.roleSelect.dispatchEvent(new Event("change"));
  }
  if (want.sessionId) {
    if (want.sessionId === state.sessionId) return;
    await openSession(want.sessionId);
    // a chat this role cannot open leaves the box empty and the address plain
    if (state.sessionId !== want.sessionId) syncHash();
  } else if (want.tab !== state.tab) {
    switchTab(want.tab);
  }
}

function clearConversation() {
  ++conversationToken;
  state.busy = false;
  els.sendBtn.disabled = false;
  els.messages.querySelectorAll(".turn-loading").forEach((node) => node.stop?.());
  stopDictation();
  state.sessionId = null;
  state.history = [];
  els.messages.innerHTML = "";
  tabPlace.chat = 0;
  syncTurnPager();
}

function resetChat({ keepPanel = false } = {}) {
  clearConversation();
  if (!keepPanel && overlayPanels()) closePanels();
  switchTab("chat");
  renderSessions();
}

function fitPlaceholder() {
  const talking = els.messages.childElementCount > 0;
  els.composerInput.placeholder = talking ? "Ask a follow-up..." : "Type your question here...";
}

function applyRoleChange(newRoleId) {
  if (newRoleId === state.roleId) return;
  state.roleId = newRoleId;
  // Role isolation: never carry prior role turns, session_id, or history across security scopes.
  clearConversation();
  state.sessions = [];
  renderSessions();
  ++dashboardToken;
  els.dashboardGrid.replaceChildren();
  closeDrawer();
  els.tooltip.hidden = true;
  paintRole();
  paintDepartmentSelect();
  paintFilters();
  setMode();
  syncHash();
  loadSessions();
  if (state.tab === "dashboard") loadAndRenderDashboard();
}

async function boot() {
  // Session links restore the last question. Keep the browser from undoing that scroll.
  history.scrollRestoration = "manual";
  if (els.capitolArt) els.capitolArt.innerHTML = capitolEngraving();
  fitPlaceholder();
  if (Speech) els.micBtn.hidden = false;

  // Bind every UI listener synchronously before initial fetches so Ask/Enter and controls
  // work immediately on first paint (including during Cloud Run cold starts).
  let rolePickedBeforeBoot = false;

  els.tabBtns.forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.tab, { resume: true })));
  if (els.brandBtn) els.brandBtn.addEventListener("click", () => resetChat());
  if (els.ctxNewBtn) els.ctxNewBtn.addEventListener("click", () => resetChat());
  if (els.turnPrev) els.turnPrev.addEventListener("click", () => jumpToTurn(-1));
  if (els.turnNext) els.turnNext.addEventListener("click", () => jumpToTurn(1));
  els.gotoChatBtn.addEventListener("click", () => switchTab("chat", { resume: true }));
  els.newChatBtn.addEventListener("click", () => resetChat());
  els.libraryBtn.addEventListener("click", () => openLibrary(els.libraryBtn));
  els.metricsBtn.addEventListener("click", () => {
    els.composerInput.blur();
    openMetricsDrawer(els.metricsBtn);
  });
  els.libraryClose.addEventListener("click", closeLibrary);
  els.libraryScrim.addEventListener("click", closeLibrary);
  els.libraryTopic.addEventListener("change", () => {
    state.libraryTopic = els.libraryTopic.value;
    els.libraryTopicName.textContent = els.libraryTopic.selectedOptions[0]?.textContent || "All topics";
    paintLibrary();
    els.libraryBody.scrollTop = 0;
  });
  els.librarySearch.addEventListener("input", () => {
    paintLibrary();
    els.libraryBody.scrollTop = 0;
  });
  els.librarySearch.addEventListener("keydown", (e) => {
    // Enter sends the one prompt left standing
    if (e.key !== "Enter") return;
    const only = els.libraryBody.querySelectorAll(".lib-prompt");
    if (only.length === 1) {
      e.preventDefault();
      only[0].click();
    }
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

  [els.windowSelect, els.ctxWindowSelect].filter(Boolean).forEach((sel) => {
    sel.addEventListener("change", () => {
      state.filters.window = sel.value;
      paintFilters();
    });
  });

  [els.roleSelect, els.ctxRoleSelect].filter(Boolean).forEach((sel) => {
    sel.addEventListener("change", () => {
      rolePickedBeforeBoot = true;
      applyRoleChange(sel.value);
    });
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
    if (e.altKey && (e.key === "ArrowUp" || e.key === "ArrowDown") && state.tab === "chat") {
      if (e.target.closest?.("select, input, textarea, [contenteditable=true]")) return;
      if (els.library.classList.contains("is-open") || els.drawer.classList.contains("is-open") ||
          els.panelScrim.classList.contains("is-open")) {
        e.preventDefault();
        return;
      }
      const turns = conversationTurns();
      if (turns.length >= 2) {
        e.preventDefault();
        jumpToTurn(e.key === "ArrowUp" ? -1 : 1);
        return;
      }
    }
    if (e.key !== "Escape") return;
    if (els.library.classList.contains("is-open")) {
      if (document.activeElement === els.librarySearch && els.librarySearch.value) {
        els.librarySearch.value = "";
        paintLibrary();
      } else closeLibrary();
    }
    else if (els.drawer.classList.contains("is-open")) closeDrawer();
    else if (els.historyPanel.classList.contains("is-open") || els.filterPanel.classList.contains("is-open")) closePanels();
  });

  // the control row gets a soft shadow once the page scrolls under it, and the turn flipper tracks the current brief
  let pagerRaf = 0;
  const onScroll = () => {
    els.bar.classList.toggle("is-stuck", window.scrollY > 4);
    if (!pagerRaf) {
      pagerRaf = requestAnimationFrame(() => {
        pagerRaf = 0;
        syncTurnPager();
      });
    }
  };
  window.addEventListener("scroll", onScroll, { passive: true });
  window.addEventListener("resize", () => {
    fitPlaceholder();
    placeSeg();
    paintPanels();
    syncTrayHeight();
    syncTurnPager();
  });
  if (typeof ResizeObserver !== "undefined") new ResizeObserver(syncTrayHeight).observe(els.tray);
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(placeSeg);

  window.addEventListener("hashchange", followHash);
  setMode();

  const [rolesRes, catRes] = await Promise.allSettled([fetch("api/roles"), fetch("api/catalog")]);
  if (rolesRes.status === "fulfilled" && rolesRes.value.ok) {
    const rData = await rolesRes.value.json();
    state.roles = rData.roles || [];
    state.defaultRoleId = rData.default_role || "enterprise_analyst";
    if (!rolePickedBeforeBoot) state.roleId = state.defaultRoleId;
    [els.roleSelect, els.ctxRoleSelect].filter(Boolean).forEach((sel) => {
      sel.innerHTML = "";
      const group = document.createElement("optgroup");
      group.label = "Demo roles · No sign-in required";
      state.roles.forEach((r) => group.appendChild(option(r.id, r.short_label || r.label)));
      sel.appendChild(group);
      sel.value = state.roleId;
    });
    paintRole();
  }

  if (catRes.status === "fulfilled" && catRes.value.ok) {
    state.catalog = await catRes.value.json();
    if (els.library.classList.contains("is-open")) {
      fillLibraryTopics();
      paintLibrary();
    }
  }
  fillFilterSelects();

  await refreshPinCount();
  loadSessions();

  if (!state.history.length && !state.busy) {
    await followHash();
    syncHash();
  }
}

boot();
