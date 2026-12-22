/**
 * SVG chart renderer in The Federal Brief civic palette: deep federal navy and steel blue
 * carry series, vermilion highlights the lead finding.
 * Types: horizontal_bar (and bar), grouped_bar, stacked_bar, line, diverging, scatter.
 * Every chart redraws at the real container width (ResizeObserver), so type is always
 * true pixel size and labels wrap instead of clipping. Weights used: 400 and 600 only.
 */

const PALETTE = {
  green: "#142e49",
  slate: "#2f5d8c",
  ochre: "#b23120",
  teal: "#1f6f68",
  amber: "#a66316",
  plum: "#6d3d68",
  sage: "#4a734c",
  ink: "#142e49",
  paper: "#faf8f1",
  card: "#fffef9",
  line: "#c5ced8",
  soft: "#7d9cb8",
  grid: "#e2e8ef",
  wash: "#d7e3ef",
  onGreen: "#ffffff",
};

// Order used when a series has no (or a repeated) color — 7 distinct civic hues for 7 departments.
const SERIES_ORDER = [
  PALETTE.green,
  PALETTE.ochre,
  PALETTE.slate,
  PALETTE.teal,
  PALETTE.amber,
  PALETTE.plum,
  PALETTE.sage,
  PALETTE.soft,
];
const LIGHT_FILLS = new Set([PALETTE.soft, PALETTE.wash]);

const SVG_NS = "http://www.w3.org/2000/svg";

let uid = 0;

function el(tag, attrs = {}, text = null) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    node.setAttribute(k, String(v));
  }
  if (text !== null) node.textContent = text;
  return node;
}

/* Entrance stagger: each mark waits a little longer, capped so the whole chart lands in about 420ms. */
const lag = (i, step = 26, cap = 140) => `--d:${Math.min(i * step, cap)}ms`;

function esc(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

/* --- number formatting --- */

function smartNumber(num) {
  const a = Math.abs(num);
  if (a >= 1_000_000) return `${(num / 1_000_000).toFixed(2)}M`;
  if (a >= 10_000) return `${(num / 1_000).toFixed(1)}K`;
  if (a >= 100) return Math.round(num).toLocaleString();
  if (a >= 10) return num.toFixed(1);
  return num.toFixed(2);
}

export function noNegZero(str) {
  return str.replace(/^-(\$?0(\.0+)?(?:\s*pp|[%x])?)$/, "$1");
}

export function formatValue(val, unit) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "n/a";
  const num = Number(val);
  const sign = num < 0 ? "-" : "";
  const abs = Math.abs(num);
  if (unit === "usd_m") {
    if (abs >= 1000) return `${sign}$${(abs / 1000).toFixed(2)}B`;
    if (abs >= 100) return `${sign}$${Math.round(abs)}M`;
    return `${sign}$${abs.toFixed(1)}M`;
  }
  if (unit === "usd") {
    if (abs >= 1000) return `${sign}$${Math.round(abs / 1000)}K`;
    return `${sign}$${Math.round(abs).toLocaleString()}`;
  }
  if (unit === "pp") return noNegZero(`${abs >= 10 ? num.toFixed(1) : num.toFixed(2)} pp`);
  if (unit === "pct") return noNegZero(`${num.toFixed(1)}%`);
  if (unit === "ratio") return noNegZero(`${num.toFixed(2)}x`);
  if (unit === "count") {
    if (abs >= 1_000_000) return `${sign}${(abs / 1_000_000).toFixed(2)}M`;
    if (abs >= 1_000) return `${sign}${(abs / 1_000).toFixed(1)}K`;
    return Math.round(num).toLocaleString();
  }
  return smartNumber(num);
}

function formatTooltipValue(val, unit) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "Suppressed";
  const num = Number(val);
  const sign = num < 0 ? "-" : "";
  const abs = Math.abs(num);
  if (unit === "usd_m") {
    if (abs >= 1000) return `${sign}$${(abs / 1000).toFixed(2)}B`;
    return `${sign}$${abs.toFixed(1)}M`;
  }
  if (unit === "usd") return `${sign}$${Math.round(abs).toLocaleString()}`;
  if (unit === "pp") return noNegZero(`${num.toFixed(2)} pp`);
  if (unit === "pct") return noNegZero(`${num.toFixed(2)}%`);
  if (unit === "ratio") return noNegZero(`${num.toFixed(2)}x`);
  if (unit === "count") return Math.round(num).toLocaleString();
  return Math.abs(num) >= 100 ? Math.round(num).toLocaleString() : num.toFixed(2);
}

function signed(val, unit, fmt = formatValue) {
  const num = Number(val);
  const out = fmt(num, unit);
  return num > 0 && !/^0(\.0+)?(?:\s*pp|[%x])?$/.test(out) ? `+${out}` : out;
}

function inferUnit(label) {
  const s = String(label || "").toLowerCase();
  if (/%|percent|rate|share/.test(s)) return "pct";
  if (/\$|pay|salary|usd/.test(s)) return "usd";
  if (/headcount|count|employees/.test(s)) return "count";
  return null;
}

/* --- text measuring and wrapping (no ellipsis, nothing clipped) --- */

let measureCtx = null;
function textWidth(str, size = 12, weight = 400) {
  const s = String(str ?? "");
  try {
    if (!measureCtx) measureCtx = document.createElement("canvas").getContext("2d");
    measureCtx.font = `${weight} ${size}px "Hanken Grotesk", -apple-system, "Helvetica Neue", sans-serif`;
    return measureCtx.measureText(s).width * 1.03;
  } catch {
    return s.length * size * 0.56;
  }
}

function wrapText(str, maxW, size = 13, weight = 400, maxLines = 4) {
  const words = String(str ?? "").split(/\s+/).filter(Boolean);
  if (!words.length) return [""];
  const lines = [];
  let cur = "";
  const push = (w) => {
    // hard-break a single word that is wider than the line
    let rest = w;
    while (textWidth(rest, size, weight) > maxW && rest.length > 1) {
      let cut = rest.length - 1;
      while (cut > 1 && textWidth(rest.slice(0, cut), size, weight) > maxW) cut -= 1;
      lines.push(rest.slice(0, cut));
      rest = rest.slice(cut);
    }
    cur = rest;
  };
  for (const w of words) {
    const trial = cur ? `${cur} ${w}` : w;
    if (!cur || textWidth(trial, size, weight) <= maxW) {
      if (!cur && textWidth(w, size, weight) > maxW) push(w);
      else cur = trial;
    } else {
      lines.push(cur);
      cur = "";
      if (textWidth(w, size, weight) > maxW) push(w);
      else cur = w;
    }
  }
  if (cur) lines.push(cur);
  if (lines.length > maxLines) {
    const head = lines.slice(0, maxLines - 1);
    let last = lines.slice(maxLines - 1).join(" ");
    // Clamp the final line cleanly inside maxW so ultra-long task labels never spill left over prose.
    if (textWidth(last, size, weight) > maxW) {
      let cut = last.length;
      while (cut > 4 && textWidth(`${last.slice(0, cut).trimEnd()}...`, size, weight) > maxW) cut -= 1;
      last = `${last.slice(0, cut).trimEnd()}...`;
    }
    head.push(last);
    return head;
  }
  return lines;
}

function addText(svg, x, y, lines, attrs = {}, lineH = 15) {
  const t = el("text", { x, y, ...attrs });
  lines.forEach((ln, i) => {
    const ts = el("tspan", { x, dy: i === 0 ? 0 : lineH }, ln);
    t.appendChild(ts);
  });
  svg.appendChild(t);
  return t;
}

function halo(attrs = {}) {
  return { "paint-order": "stroke", stroke: PALETTE.card, "stroke-width": 3, "stroke-linejoin": "round", ...attrs };
}

/* The ochre hand mark: one stroke under the value that matters most ("look here"). */
function lookHere(svg, x, y, w) {
  const d = `M${x.toFixed(1)} ${(y + 1.6).toFixed(1)}c${(w * 0.22).toFixed(1)} -2.4 ${(w * 0.48).toFixed(1)} -3 ${(w * 0.74).toFixed(1)} -1.9 ${(w * 0.08).toFixed(1)} .4 ${(w * 0.15).toFixed(1)} .9 ${(w * 0.26).toFixed(1)} 1.7`;
  svg.appendChild(el("path", { d, fill: "none", stroke: PALETTE.ochre, "stroke-width": 2.2, "stroke-linecap": "round", "pointer-events": "none" }));
}

/* --- scales --- */

function niceStep(raw) {
  const mag = 10 ** Math.floor(Math.log10(raw));
  const norm = raw / mag;
  const n = norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 2.5 ? 2.5 : norm <= 5 ? 5 : 10;
  return n * mag;
}

function niceScale(max, target = 4) {
  if (!(max > 0)) return { max: 1, ticks: [0, 0.25, 0.5, 0.75, 1] };
  const step = niceStep(max / target);
  const top = Math.ceil(max / step - 1e-9) * step;
  const ticks = [];
  for (let v = 0; v <= top + step * 1e-6; v += step) ticks.push(Number(v.toFixed(10)));
  return { max: top, ticks };
}

function niceRange(min, max, target = 5) {
  if (!(max > min)) {
    const pad = Math.abs(max || 1) * 0.1 || 1;
    min -= pad;
    max += pad;
  }
  const step = niceStep((max - min) / target);
  const lo = Math.floor(min / step + 1e-9) * step;
  const hi = Math.ceil(max / step - 1e-9) * step;
  const ticks = [];
  for (let v = lo; v <= hi + step * 1e-6; v += step) ticks.push(Number(v.toFixed(10)));
  return { min: lo, max: hi, ticks };
}

/* --- series colors, shared by legend and builders --- */

function seriesColors(series) {
  const used = new Set();
  return series.map((s, i) => {
    const wanted = PALETTE[s.color];
    let c = wanted && !used.has(wanted) && SERIES_ORDER.includes(wanted) ? wanted : null;
    if (!c) c = SERIES_ORDER.find((x) => !used.has(x)) || SERIES_ORDER[i % SERIES_ORDER.length];
    used.add(c);
    return c;
  });
}

/* --- tooltip (always fully on screen, R42) --- */

let tipGlobalsBound = false;

function placeTip(tipEl, lines, cx, cy) {
  tipEl.innerHTML = lines.join("<br>");
  tipEl.style.left = "0px";
  tipEl.style.top = "0px";
  tipEl.hidden = false;
  const m = 8;
  const pad = 14;
  const w = tipEl.offsetWidth;
  const h = tipEl.offsetHeight;
  const vw = document.documentElement.clientWidth;
  const vh = window.innerHeight;
  let left = cx + pad;
  if (left + w > vw - m) left = cx - w - pad;
  left = Math.min(Math.max(m, left), Math.max(m, vw - w - m));
  // Stay under the masthead. That also keeps the tooltip out of a phone's status bar.
  const bar = document.getElementById("bar");
  const roof = (bar ? bar.getBoundingClientRect().bottom : 0) + m;
  let top = cy - h - pad;
  if (top < roof) top = cy + pad;
  top = Math.min(Math.max(roof, top), Math.max(roof, vh - h - m));
  tipEl.style.left = `${left}px`;
  tipEl.style.top = `${top}px`;
}

function ensureTipGlobals(tipEl) {
  if (tipGlobalsBound) return;
  tipGlobalsBound = true;
  document.addEventListener(
    "pointerdown",
    (ev) => {
      const t = ev.target;
      if (!(t instanceof Element) || !t.closest("[data-tip]")) tipEl.hidden = true;
    },
    { passive: true }
  );
  window.addEventListener("scroll", () => (tipEl.hidden = true), { passive: true, capture: true });
}

function bindTooltip(node, tipEl, lines) {
  ensureTipGlobals(tipEl);
  node.setAttribute("data-tip", "1");
  node.style.cursor = "pointer";
  const show = (ev) => placeTip(tipEl, lines, ev.clientX, ev.clientY);
  // A mouse gets the tooltip as it moves over a mark. A finger gets it on a tap: shown on
  // touch-down it flashes at the start of every scroll that begins on the chart.
  const hover = (ev) => { if (ev.pointerType !== "touch") show(ev); };
  node.addEventListener("pointerenter", hover);
  node.addEventListener("pointermove", hover);
  node.addEventListener("pointerdown", hover);
  node.addEventListener("click", show);
  node.addEventListener("pointerleave", (ev) => {
    if (ev.pointerType === "mouse") tipEl.hidden = true;
  });
}

/* --- public entry --- */

function legendItem(legend, swatchHtml, label) {
  const item = document.createElement("span");
  item.className = "legend-item";
  item.innerHTML = `${swatchHtml}${esc(label)}`;
  legend.appendChild(item);
}

const swatch = (color) => `<span class="legend-swatch" style="background:${color}"></span>`;

export function renderChart(container, spec, tooltipEl, { animate = true } = {}) {
  container.innerHTML = "";
  // Preserve the time/category index of hidden measurements. An empty CSV-style
  // value and a JSON null must never become numeric zero through Number().
  const valid = (value) => value != null && String(value).trim() !== "" && Number.isFinite(Number(value));
  const series = (spec.series || []).map((s) => ({
    ...s,
    points: (s.points || []).map((p) => valid(p.y) ? p : { ...p, y: null }),
  }));
  const type = spec.chart_type || "horizontal_bar";
  if (type === "scatter" && series.length) {
    series[0].points = series[0].points.filter((p) => valid(p.x) && p.y !== null);
  }
  // Some server responses omit a hidden point altogether. Keep the other
  // series on the same date/category rather than shifting the next value left.
  if (type !== "scatter" && series.length > 1) {
    const indexed = series.map((s) => new Map(s.points.map((p) => [p.x, p])));
    if (indexed.every((map, i) => map.size === series[i].points.length)) {
      const keys = [...new Set(series.flatMap((s) => s.points.map((p) => p.x)))];
      if (type === "line" && keys.every((x) => /^\d{4}(-?\d{2})?$/.test(x))) keys.sort();
      series.forEach((s, i) => {
        s.points = keys.map((x) => indexed[i].get(x) ?? { x, y: null });
      });
    }
  }
  spec = { ...spec, series };
  if (!series.length || !series[0].points || !series[0].points.length) {
    const empty = document.createElement("p");
    empty.textContent = "No reportable data points inside this scope.";
    container.appendChild(empty);
    return;
  }

  // A "percent" series with values past 100 is not a percent: print the numbers plainly rather than a false % sign.
  if (spec.unit === "pct") {
    const vals = series.flatMap((s) => (s.points || []).map((p) => Math.abs(Number(p.y) || 0)));
    if (vals.some((v) => v > 100)) spec = { ...spec, unit: null };
  }
  const colors = seriesColors(series);

  const legend = document.createElement("div");
  legend.className = "chart-legend";
  if (type === "diverging") {
    const pts = (series[0].points || []).filter((p) => p.y != null);
    const hasCi = pts.some((p) => p.meta && p.meta.ci_low != null && p.meta.ci_high != null);
    const sameSign = pts.length > 1 && !hasCi && (pts.every((p) => Number(p.y) <= 0) || pts.every((p) => Number(p.y) >= 0));
    if (!sameSign) {
      legendItem(legend, swatch(PALETTE.ochre), "Increases / Positive");
      legendItem(legend, swatch(PALETTE.green), "Reduces / Negative");
      if (hasCi) {
        legendItem(
          legend,
          `<svg class="legend-ci" width="22" height="12" viewBox="0 0 22 12" aria-hidden="true"><path d="M2 1v10M20 1v10M2 6h18" stroke="${PALETTE.ink}" stroke-width="1.4" fill="none"/></svg>`,
          "95% confidence interval"
        );
      }
    }
  } else if (type === "scatter") {
    const pts = series[0].points;
    if (pts.some((p) => p.n != null)) {
      legendItem(
        legend,
        `<svg class="legend-ci" width="22" height="14" viewBox="0 0 22 14" aria-hidden="true"><circle cx="11" cy="7" r="6" fill="${PALETTE.green}" fill-opacity="0.45" stroke="${PALETTE.card}" stroke-width="1.5"/></svg>`,
        "Size = headcount"
      );
    }
    legendItem(
      legend,
      `<svg class="legend-ci" width="22" height="14" viewBox="0 0 22 14" aria-hidden="true"><circle cx="11" cy="7" r="5" fill="${PALETTE.green}" fill-opacity="0.45" stroke="${PALETTE.ochre}" stroke-width="2"/></svg>`,
      "Outlier"
    );
    if (spec.trendline && Number.isFinite(Number(spec.trendline.slope))) {
      const r = spec.trendline.r != null ? `, r = ${Number(spec.trendline.r).toFixed(2)}` : "";
      legendItem(
        legend,
        `<svg class="legend-ci" width="22" height="12" viewBox="0 0 22 12" aria-hidden="true"><path d="M1 10L21 2" stroke="${PALETTE.slate}" stroke-width="1.8" stroke-dasharray="5 3" fill="none"/></svg>`,
        `Trend${r}`
      );
    }
  } else if (series.length > 1) {
    series.forEach((s, i) => legendItem(legend, swatch(colors[i]), s.name));
  }
  if (["stacked_bar", "grouped_bar", "line"].includes(type) && series.some((s) => s.points.some((p) => p.y == null))) {
    legendItem(legend, "", type === "stacked_bar" ? "Partial bars omit suppressed values." : "Gaps indicate suppressed values.");
  }
  if (legend.childNodes.length) container.appendChild(legend);

  const wrap = document.createElement("div");
  wrap.className = "chart-wrap";
  container.appendChild(wrap);

  const builders = {
    line: buildLineChart,
    diverging: buildDivergingChart,
    grouped_bar: buildGroupedBarChart,
    stacked_bar: buildStackedBarChart,
    scatter: buildScatterChart,
  };
  const builder = builders[type] || buildHorizontalBarChart;

  // The marks rise in once, on the first draw the reader can see; resizes redraw still.
  let entered = !animate;
  const draw = (w) => {
    tooltipEl.hidden = true;
    const width = Math.min(960, Math.max(280, Math.floor(w)));
    const pts0 = series[0].points || [];
    const slotW = (width - 64) / Math.max(pts0.length, 1);
    const maxLabelW = Math.max(...pts0.map((p) => textWidth(p.x, 12, 400)), 0);
    const flipGrouped = type === "grouped_bar" && (
      width < 520 || pts0.length > 6 || maxLabelW > slotW * 1.45
    );
    const build = flipGrouped ? buildHorizontalBarChart : builder;
    const svg = build(spec, tooltipEl, width, colors);
    if (!entered && wrap.isConnected && wrap.clientWidth) {
      entered = true;
      svg.classList.add("is-entering");
    }
    wrap.replaceChildren(svg);
  };

  let lastW = 0;
  const measure = () => {
    const w = wrap.clientWidth;
    if (!w || Math.abs(w - lastW) < 6) return;
    lastW = w;
    draw(w);
  };
  draw(wrap.clientWidth || 680);
  lastW = wrap.clientWidth;
  if (typeof ResizeObserver !== "undefined") new ResizeObserver(measure).observe(wrap);
}

function newSvg(spec, W, H) {
  return el("svg", { class: "chart-svg", viewBox: `0 0 ${W} ${H}`, width: W, height: H, role: "img", "aria-label": spec.title || "Chart" });
}

/* --- horizontal bar --- */

function rowLayout(labels, W, narrow, leftPad, size = 13, compact = false) {
  const lineH = compact ? 15 : 16;
  const labelW = narrow ? W - 8 : leftPad - 14;
  const maxL = compact ? 2 : 3;
  let y = 6;
  return labels.map((label) => {
    const lines = wrapText(label, labelW, size, 400, maxL);
    const rowH = narrow
      ? lines.length * lineH + 28
      : Math.max(compact ? 30 : 36, lines.length * lineH + (compact ? 10 : 14));
    const row = { lines, y, rowH };
    y += rowH;
    return row;
  });
}

// Reserve enough room for the complete note when the value column is empty.
function missingTrack(svg, x, y, w, h, note) {
  const label = note || "Suppressed";
  const width = Math.min(Number(svg.getAttribute("width")) - x - 2, Math.max(w, Math.ceil(textWidth(label, 13, 600)) + 20));
  svg.appendChild(el("rect", { x, y, width, height: h, rx: 2, fill: PALETTE.grid }));
  svg.appendChild(el("text", { x: x + 10, y: y + h / 2 + 5, fill: PALETTE.slate, "font-size": 13, "font-weight": 600 }, label));
}

function buildHorizontalBarChart(spec, tooltipEl, W, colors) {
  // One full-width editorial ranked bar per row, or a tight group of bars per row for multi-series.
  const series = spec.series;
  const n = series.length;
  const pts = series[0].points;
  const narrow = W < 500;
  const singleRanked = n === 1;
  const compact = !narrow && (pts.length >= 8 || (n > 1 && pts.length >= 6));
  const labelSize = narrow ? 14 : compact ? 13 : 15;
  const lineH = narrow ? 17 : compact ? 16 : 19;
  const maxLines = narrow ? 3 : compact ? 2 : 3;
  const maxMeasured = Math.max(...pts.map((p) => textWidth(p.x, labelSize, 400)), 80);
  const leftPad = narrow ? 4 : Math.round(Math.min(210, Math.max(122, Math.min(maxMeasured + 18, W * 0.30))));
  const rightPad = singleRanked ? (narrow ? 68 : 76) : 64;
  const botPad = singleRanked ? 10 : 26;
  const barH = n > 1 ? (narrow ? 12 : compact ? 11 : 15) : narrow ? 18 : compact ? 17 : 24;
  const gap = compact && n > 1 ? 2 : 4;
  const blockH = n * barH + (n - 1) * gap;
  const labelW = narrow ? W - 8 : leftPad - 14;
  let cursor = 4;
  const rows = pts.map((p) => {
    const lines = wrapText(p.x, labelW, labelSize, 400, maxLines);
    const minRowH = compact ? (singleRanked ? 32 : 30) : (singleRanked ? 46 : 40);
    const padRow = compact ? (pts.length >= 12 ? 6 : 10) : 16;
    const rowH = narrow
      ? lines.length * lineH + blockH + 16
      : Math.max(minRowH, lines.length * lineH + padRow, blockH + (compact ? padRow : 18));
    const row = { lines, y: cursor, rowH };
    cursor += rowH;
    return row;
  });
  const height = cursor + botPad;
  const plotW = Math.max(80, W - leftPad - rightPad);
  const allVals = series.flatMap((s) => s.points.filter((p) => p.y !== null && p.y !== undefined).map((p) => Number(p.y) || 0));
  const lo = allVals.length ? Math.min(0, ...allVals) : 0;
  const hi = allVals.length ? Math.max(0, ...allVals) : 1;
  const span = Math.max(hi - lo, 1e-6);
  const zeroX = leftPad + (-lo / span) * plotW;
  const svg = newSvg(spec, W, height);
  const gridBottom = height - botPad;
  const peakIdx = pts.reduce((best, p, i) => {
    const cur = p.y === null || p.y === undefined ? -1 : Math.abs(Number(p.y) || 0);
    const prev = pts[best]?.y === null || pts[best]?.y === undefined ? -1 : Math.abs(Number(pts[best].y) || 0);
    return cur > prev ? i : best;
  }, 0);

  if (!singleRanked) {
    const ticks = lo < 0 && hi > 0 ? [lo, 0, hi] : lo < 0 ? [lo, lo / 2, 0] : [0, hi / 2, hi];
    ticks.forEach((v, i) => {
      const x = leftPad + ((v - lo) / span) * plotW;
      svg.appendChild(el("line", { x1: x, y1: 4, x2: x, y2: gridBottom, stroke: v === 0 && lo < 0 ? PALETTE.ink : PALETTE.grid, "stroke-width": v === 0 && lo < 0 ? 1.2 : 1 }));
      svg.appendChild(
        el("text", { x, y: height - 8, "text-anchor": i === 0 ? "start" : i === 2 ? "end" : "middle", fill: PALETTE.ink, "font-size": 12 }, formatValue(v, spec.unit))
      );
    });
  }

  pts.forEach((p, idx) => {
    const r = rows[idx];
    let top;
    if (narrow) {
      addText(svg, 4, r.y + 15, r.lines, halo({ fill: PALETTE.ink, "font-size": labelSize, "font-weight": 400 }), lineH);
      top = r.y + r.lines.length * lineH + 5;
    } else {
      const mid = r.y + r.rowH / 2;
      addText(svg, leftPad - 12, mid - ((r.lines.length - 1) * lineH) / 2 + 5, r.lines, halo({ "text-anchor": "end", fill: PALETTE.ink, "font-size": labelSize, "font-weight": 400 }), lineH);
      top = mid - blockH / 2;
    }
    series.forEach((s, si) => {
      const pt = s.points[idx] || {};
      const barY = top + si * (barH + gap);
      const textY = barY + barH / 2 + 5;
      if (singleRanked && pt.y != null) {
        svg.appendChild(el("rect", { x: leftPad, y: barY, width: plotW, height: barH, rx: 2, fill: PALETTE.grid }));
      }
      if (pt.y === null || pt.y === undefined) {
        missingTrack(svg, leftPad, barY, plotW, barH, pt.note);
        return;
      }
      const val = Number(pt.y) || 0;
      const neg = val < 0;
      const barW = Math.max(3, (Math.abs(val) / span) * plotW);
      const barX = neg ? zeroX - barW : zeroX;
      const isLead = singleRanked && idx === peakIdx && pts.length > 2;
      const barFill = isLead ? PALETTE.ochre : colors[si];
      svg.appendChild(el("rect", { class: neg ? "mk-bar mk-neg" : "mk-bar", style: lag(idx), x: barX, y: barY, width: barW, height: barH, rx: 2, fill: barFill }));
      const label = formatValue(val, spec.unit);
      if (singleRanked) {
        svg.appendChild(
          el("text", { class: "mk-fade", style: lag(idx), x: W - 2, y: textY, "text-anchor": "end", fill: isLead ? PALETTE.ochre : PALETTE.ink, "font-size": narrow ? 14 : 15, "font-weight": 600 }, label)
        );
      } else {
        const labelX = neg ? zeroX + 6 : zeroX + barW + 6;
        svg.appendChild(el("text", { class: "mk-fade", style: lag(idx), x: labelX, y: textY, fill: PALETTE.ink, "font-size": 12, "font-weight": 600 }, label));
      }
    });
    const hit = el("rect", { x: 0, y: r.y, width: W, height: r.rowH, fill: "transparent" });
    bindTooltip(hit, tooltipEl, [
      `<strong>${esc(p.x)}</strong>`,
      ...series.map((s) => {
        const pt = s.points[idx] || {};
        if (pt.y === null || pt.y === undefined) return `${esc(s.name)}: ${esc(pt.note || "Suppressed")}`;
        const cnt = pt.n != null ? ` (n = ${Number(pt.n).toLocaleString()})` : "";
        return `${esc(s.name)}: ${formatTooltipValue(pt.y, spec.unit)}${cnt}`;
      }),
    ]);
    svg.appendChild(hit);
  });

  return svg;
}

/* --- diverging bar with 95% CI whiskers --- */

function buildDivergingChart(spec, tooltipEl, W) {
  const s = spec.series[0];
  const pts = s.points;
  const hasAnyCi = pts.some((p) => p.meta && p.meta.ci_low != null && p.meta.ci_high != null);
  const nonNullPts = pts.filter((p) => p.y !== null && p.y !== undefined);
  const allNeg = nonNullPts.length > 1 && !hasAnyCi && nonNullPts.every((p) => Number(p.y) <= 0);
  const allPos = nonNullPts.length > 1 && !hasAnyCi && nonNullPts.every((p) => Number(p.y) >= 0);

  // When every bar shares one sign (e.g., all departments contracted), render clean full-width
  // ranked bars like The Federal Brief with the standout lead bar in vermilion and others in navy.
  if (allNeg || allPos) {
    const narrow = W < 500;
    const compact = !narrow && pts.length >= 8;
    const labelSize = narrow ? 14 : compact ? 13 : 15;
    const lineH = narrow ? 17 : compact ? 16 : 19;
    const maxMeasured = Math.max(...pts.map((p) => textWidth(p.x, labelSize, 400)), 80);
    const labelCol = narrow ? 0 : Math.round(Math.min(200, Math.max(122, Math.min(maxMeasured + 18, W * 0.28))));
    const rightPad = narrow ? 68 : 76;
    const plotL = labelCol + (narrow ? 4 : 8);
    const plotW = Math.max(80, W - plotL - rightPad);
    const botPad = 10;
    const barH = narrow ? 18 : compact ? 17 : 24;
    let cursor = 4;
    const rows = pts.map((p) => {
      const lines = wrapText(p.x, narrow ? W - 8 : labelCol - 14, labelSize, 400, compact ? 2 : 3);
      const rowH = narrow
        ? lines.length * lineH + barH + 16
        : Math.max(compact ? 32 : 46, lines.length * lineH + (compact ? 10 : 16), barH + (compact ? 10 : 18));
      const row = { lines, y: cursor, rowH };
      cursor += rowH;
      return row;
    });
    const height = cursor + botPad;
    const maxAbs = Math.max(...nonNullPts.map((p) => Math.abs(Number(p.y) || 0)), 1e-6);
    const leadIdx = pts.reduce((best, p, i) => {
      const cur = p.y === null || p.y === undefined ? -1 : Math.abs(Number(p.y) || 0);
      const prev = pts[best]?.y === null || pts[best]?.y === undefined ? -1 : Math.abs(Number(pts[best].y) || 0);
      return cur > prev ? i : best;
    }, 0);
    const svg = newSvg(spec, W, height);

    pts.forEach((p, idx) => {
      const r = rows[idx];
      let barY;
      if (narrow) {
        addText(svg, 4, r.y + 15, r.lines, halo({ fill: PALETTE.ink, "font-size": labelSize, "font-weight": 400 }), lineH);
        barY = r.y + r.lines.length * lineH + 5;
      } else {
        const mid = r.y + r.rowH / 2;
        addText(svg, labelCol - 10, mid - ((r.lines.length - 1) * lineH) / 2 + 5, r.lines, halo({ "text-anchor": "end", fill: PALETTE.ink, "font-size": labelSize, "font-weight": 400 }), lineH);
        barY = mid - barH / 2;
      }
      const textY = barY + barH / 2 + 5;
      if (p.y === null || p.y === undefined) {
        missingTrack(svg, plotL, barY, plotW, barH, p.note);
      } else {
        svg.appendChild(el("rect", { x: plotL, y: barY, width: plotW, height: barH, rx: 2, fill: PALETTE.grid }));
        const val = Number(p.y) || 0;
        const barW = Math.max(3, (Math.abs(val) / maxAbs) * plotW);
        const isLead = idx === leadIdx;
        svg.appendChild(el("rect", { class: "mk-bar", style: lag(idx), x: plotL, y: barY, width: barW, height: barH, rx: 2, fill: isLead ? PALETTE.ochre : PALETTE.green }));
        svg.appendChild(
          el("text", { class: "mk-fade", style: lag(idx), x: W - 2, y: textY, "text-anchor": "end", fill: isLead ? PALETTE.ochre : PALETTE.ink, "font-size": narrow ? 14 : 15, "font-weight": 600 }, signed(val, spec.unit))
        );
      }
      const hit = el("rect", { x: 0, y: r.y, width: W, height: r.rowH, fill: "transparent" });
      bindTooltip(hit, tooltipEl, [
        `<strong>${esc(p.x)}</strong>`,
        p.y === null || p.y === undefined
          ? `${esc(s.name)}: ${esc(p.note || "Suppressed")}`
          : `${esc(s.name)}: ${signed(Number(p.y) || 0, spec.unit, formatTooltipValue)}${p.n != null ? ` (n = ${Number(p.n).toLocaleString()})` : ""}`,
      ]);
      svg.appendChild(hit);
    });
    return svg;
  }

  const narrow = W < 520;
  const compact = !narrow && pts.length >= 8;
  const labelCol = narrow ? 0 : Math.round(Math.min(240, Math.max(164, W * 0.31)));
  // Include the sign and unit in the space reserved for the outermost value.
  const sidePad = Math.max(58, ...nonNullPts.map((p) =>
    Math.ceil(textWidth(signed(Number(p.y), spec.unit), 13, 600)) + 11
  ));
  const plotL = labelCol + sidePad;
  const plotR = W - sidePad;
  const half = (plotR - plotL) / 2;
  const zeroX = plotL + half;
  const botPad = 26;
  const rows = rowLayout(pts.map((p) => p.x), W, narrow, labelCol || 4, 13, compact);
  const height = rows.length ? rows[rows.length - 1].y + rows[rows.length - 1].rowH + botPad : 40;

  const extents = [];
  pts.forEach((p) => {
    extents.push(Math.abs(Number(p.y) || 0));
    const m = p.meta || {};
    if (m.ci_low != null && m.ci_high != null) {
      extents.push(Math.abs(Number(m.ci_low)), Math.abs(Number(m.ci_high)));
    }
  });
  const maxAbs = Math.max(...extents, 1e-6);
  const sx = (v) => zeroX + (v / maxAbs) * half;

  const svg = newSvg(spec, W, height);

  const outerLabelW = Math.max(
    textWidth(signed(-maxAbs, spec.unit), 12),
    textWidth(signed(maxAbs, spec.unit), 12)
  );
  const zeroLabelW = textWidth("0", 12);
  const showOuterTicks = half >= (outerLabelW + zeroLabelW) / 2 + 12;
  [-1, 0, 1].forEach((sgn) => {
    const x = zeroX + sgn * half;
    svg.appendChild(el("line", { x1: x, y1: 4, x2: x, y2: height - botPad, stroke: sgn === 0 ? PALETTE.ink : PALETTE.grid, "stroke-width": sgn === 0 ? 1.2 : 1 }));
    if (sgn === 0 || showOuterTicks) {
      svg.appendChild(
        el("text", { x, y: height - 8, "text-anchor": "middle", fill: PALETTE.ink, "font-size": 12 }, sgn === 0 ? "0" : signed(sgn * maxAbs, spec.unit))
      );
    }
  });

  pts.forEach((p, idx) => {
    const r = rows[idx];
    const val = Number(p.y) || 0;
    const meta = p.meta || {};
    const hasCi = meta.ci_low != null && meta.ci_high != null;
    const barH = narrow ? 16 : 18;
    let barY;
    if (narrow) {
      addText(svg, 4, r.y + 14, r.lines, halo({ fill: PALETTE.ink, "font-size": 13, "font-weight": 400 }), 16);
      barY = r.y + r.lines.length * 16 + 4;
    } else {
      const mid = r.y + r.rowH / 2;
      addText(svg, labelCol - 10, mid - ((r.lines.length - 1) * 16) / 2 + 4.5, r.lines, halo({ "text-anchor": "end", fill: PALETTE.ink, "font-size": 13, "font-weight": 400 }), 16);
      barY = mid - barH / 2;
    }
    if (p.y == null) {
      const note = p.note || "Suppressed";
      const left = narrow ? 4 : labelCol;
      missingTrack(svg, left, barY, W - left - 4, barH, note);
      const hit = el("rect", { x: 0, y: r.y, width: W, height: r.rowH, fill: "transparent" });
      bindTooltip(hit, tooltipEl, [`<strong>${esc(p.x)}</strong>`, esc(note)]);
      svg.appendChild(hit);
      return;
    }
    const isPos = val >= 0;
    const barW = Math.max(2, (Math.abs(val) / maxAbs) * half);
    const x = isPos ? zeroX : zeroX - barW;
    svg.appendChild(el("rect", { class: isPos ? "mk-bar" : "mk-bar mk-neg", style: lag(idx), x, y: barY, width: barW, height: barH, rx: 3, fill: isPos ? PALETTE.ochre : PALETTE.green }));

    let endX = isPos ? x + barW : x;
    if (hasCi) {
      const lo = sx(Number(meta.ci_low));
      const hi = sx(Number(meta.ci_high));
      const cy = barY + barH / 2;
      const attrs = { class: "mk-fade", style: lag(idx), stroke: PALETTE.ink, "stroke-width": 1.4, "stroke-linecap": "butt" };
      svg.appendChild(el("line", { x1: lo, y1: cy, x2: hi, y2: cy, ...attrs }));
      svg.appendChild(el("line", { x1: lo, y1: cy - 5, x2: lo, y2: cy + 5, ...attrs }));
      svg.appendChild(el("line", { x1: hi, y1: cy - 5, x2: hi, y2: cy + 5, ...attrs }));
      endX = isPos ? Math.max(endX, hi) : Math.min(endX, lo);
    }
    svg.appendChild(
      el("text", { class: "mk-fade", style: lag(idx), x: isPos ? endX + 7 : endX - 7, y: barY + barH - 4, "text-anchor": isPos ? "start" : "end", fill: PALETTE.ink, "font-size": 13, "font-weight": 600 }, signed(val, spec.unit))
    );

    const hit = el("rect", { x: 0, y: r.y, width: W, height: r.rowH, fill: "transparent" });
    bindTooltip(hit, tooltipEl, [
      `<strong>${esc(p.x)}</strong>`,
      `Impact: ${signed(val, spec.unit, formatTooltipValue)}`,
      hasCi ? `95% CI: ${signed(meta.ci_low, spec.unit, formatTooltipValue)} to ${signed(meta.ci_high, spec.unit, formatTooltipValue)}` : "",
      meta.r != null ? `Correlation r: ${Number(meta.r).toFixed(2)}${meta.strength ? ` (${esc(meta.strength)})` : ""}` : "",
      meta.category ? `Source: ${esc(meta.category)}` : "",
    ].filter(Boolean));
    svg.appendChild(hit);
  });

  return svg;
}

/* --- column axis helpers shared by grouped and stacked columns --- */

function categoryLabels(svg, cats, leftPad, groupW, baseY, size = 12) {
  const maxW = Math.max(...cats.map((c) => textWidth(c, size)));
  if (maxW <= groupW - 8) {
    cats.forEach((c, i) => svg.appendChild(el("text", { x: leftPad + i * groupW + groupW / 2, y: baseY + 18, "text-anchor": "middle", fill: PALETTE.ink, "font-size": size }, c)));
    return 28;
  }
  const wrapped = cats.map((c) => wrapText(c, groupW - 6, size, 400, 3));
  const maxLines = Math.max(...wrapped.map((l) => l.length));
  const longestWord = Math.max(...cats.flatMap((c) => String(c).split(/\s+/).map((w) => textWidth(w, size))));
  if (maxLines <= 3 && longestWord <= groupW - 6) {
    wrapped.forEach((lines, i) => addText(svg, leftPad + i * groupW + groupW / 2, baseY + 17, lines, { "text-anchor": "middle", fill: PALETTE.ink, "font-size": size }, 14));
    return maxLines * 14 + 14;
  }
  cats.forEach((c, i) => {
    const lx = leftPad + i * groupW + groupW / 2 + 4;
    svg.appendChild(el("text", { x: lx, y: baseY + 14, "text-anchor": "end", transform: `rotate(-40 ${lx} ${baseY + 14})`, fill: PALETTE.ink, "font-size": size }, c));
  });
  return Math.min(150, Math.ceil(maxW * 0.65) + 22);
}

/* --- grouped bar --- */

function buildGroupedBarChart(spec, tooltipEl, W, colors) {
  const series = spec.series;
  const cats = series[0].points.map((p) => p.x);
  const narrow = W < 520;
  const allVals = series.flatMap((s) => s.points.map((p) => Number(p.y) || 0));
  const scale = niceScale(Math.max(...allVals, 1e-6), 4);
  const maxVal = scale.max;
  const maxYTickW = Math.max(...scale.ticks.map((t) => textWidth(formatValue(t, spec.unit), 12)), 32);
  const leftPad = Math.max(narrow ? 48 : 56, Math.ceil(maxYTickW) + 14);
  const rightPad = 12;
  const topPad = 14;
  const plotH = narrow ? 190 : 220;
  const plotW = W - leftPad - rightPad;
  const groupW = plotW / Math.max(cats.length, 1);

  // measure label space first on a scratch svg so the plot never clips
  const scratch = el("svg", {});
  const botPad = categoryLabels(scratch, cats, leftPad, groupW, 0);
  const height = topPad + plotH + botPad;
  const svg = newSvg(spec, W, height);

  scale.ticks.forEach((t) => {
    const y = topPad + plotH * (1 - t / maxVal);
    svg.appendChild(el("line", { x1: leftPad, y1: y, x2: W - rightPad, y2: y, stroke: t === 0 ? PALETTE.ink : PALETTE.grid, "stroke-width": 1 }));
    svg.appendChild(el("text", { x: leftPad - 8, y: y + 4, "text-anchor": "end", fill: PALETTE.ink, "font-size": 12 }, formatValue(t, spec.unit)));
  });

  const innerW = Math.min(groupW * 0.8, 24 * series.length + 8);
  const gap = 3;
  const barW = Math.max(5, (innerW - (series.length - 1) * gap) / series.length);

  cats.forEach((cat, ci) => {
    const gx = leftPad + ci * groupW + (groupW - (barW * series.length + gap * (series.length - 1))) / 2;
    series.forEach((s, si) => {
      const pt = s.points[ci];
      if (pt?.y == null) return;
      const bh = Math.max(1, (Number(pt.y) / maxVal) * plotH);
      svg.appendChild(el("rect", { class: "mk-col", style: lag(ci), x: gx + si * (barW + gap), y: topPad + plotH - bh, width: barW, height: bh, rx: 2, fill: colors[si] }));
    });
    const hit = el("rect", { x: leftPad + ci * groupW, y: topPad, width: groupW, height: plotH + 4, fill: "transparent" });
    bindTooltip(hit, tooltipEl, [
      `<strong>${esc(cat)}</strong>`,
      ...series.map((s, si) => {
        const pt = s.points[ci] || {};
        const n = pt.y != null && pt.n != null ? ` (n = ${Number(pt.n).toLocaleString()})` : "";
        return `${esc(s.name)}: ${formatTooltipValue(pt.y, spec.unit)}${n}`;
      }),
    ]);
    svg.appendChild(hit);
  });

  categoryLabels(svg, cats, leftPad, groupW, topPad + plotH);
  return svg;
}

/* --- stacked bar (horizontal by default, vertical on request) --- */

function segmentTextColor(fill) {
  return LIGHT_FILLS.has(fill) ? PALETTE.ink : PALETTE.onGreen;
}

function stackTooltip(cat, series, vals, si, unit) {
  const total = vals.includes(null) ? null : vals.reduce((a, b) => a + b, 0);
  const lines = [`<strong>${esc(cat)}</strong>`];
  series.forEach((s, i) => {
    const share = total > 0 ? ` (${((vals[i] / total) * 100).toFixed(0)}% of total)` : "";
    const row = `${esc(s.name)}: ${formatTooltipValue(vals[i], unit)}${share}`;
    lines.push(i === si ? `<strong>${row}</strong>` : row);
  });
  if (total !== null) lines.push(`Total: ${formatTooltipValue(total, unit)}`);
  return lines;
}

function buildStackedBarChart(spec, tooltipEl, W, colors) {
  const series = spec.series;
  const cats = series[0].points.map((p) => p.x);
  const matrix = cats.map((_, ci) => series.map((s) => {
    const y = s.points[ci]?.y;
    return y == null ? null : Math.max(0, Number(y));
  }));
  // Size the axis by visible segments, but never label a partial sum as a total.
  const visible = matrix.map((row) => row.reduce((a, b) => a + (b ?? 0), 0));
  const totals = matrix.map((row, i) => row.includes(null) ? null : visible[i]);
  const scale = niceScale(Math.max(...visible, 1e-6), 4);
  const narrow = W < 520;
  if (spec.orientation === "vertical") return buildStackedColumns(spec, tooltipEl, W, colors, cats, matrix, totals, scale, narrow);

  const leftPad = narrow ? 4 : Math.round(Math.min(230, Math.max(150, W * 0.3)));
  const rightPad = 64;
  const botPad = 28;
  const rows = rowLayout(cats, W, narrow, leftPad);
  const height = rows.length ? rows[rows.length - 1].y + rows[rows.length - 1].rowH + botPad : 40;
  const plotW = W - leftPad - rightPad;
  const sx = (v) => (v / scale.max) * plotW;
  const svg = newSvg(spec, W, height);

  scale.ticks.forEach((t) => {
    const x = leftPad + sx(t);
    svg.appendChild(el("line", { x1: x, y1: 4, x2: x, y2: height - botPad, stroke: t === 0 ? PALETTE.ink : PALETTE.grid, "stroke-width": 1 }));
    svg.appendChild(el("text", { x, y: height - 8, "text-anchor": t === 0 ? "start" : "middle", fill: PALETTE.ink, "font-size": 12 }, formatValue(t, spec.unit)));
  });

  cats.forEach((cat, ci) => {
    const r = rows[ci];
    const barH = narrow ? 18 : 20;
    let barY;
    if (narrow) {
      addText(svg, 4, r.y + 14, r.lines, halo({ fill: PALETTE.ink, "font-size": 13 }), 16);
      barY = r.y + r.lines.length * 16 + 4;
    } else {
      const mid = r.y + r.rowH / 2;
      addText(svg, leftPad - 10, mid - ((r.lines.length - 1) * 16) / 2 + 4.5, r.lines, halo({ "text-anchor": "end", fill: PALETTE.ink, "font-size": 13 }), 16);
      barY = mid - barH / 2;
    }
    const rowHit = el("rect", { x: 0, y: r.y, width: W, height: r.rowH, fill: "transparent" });
    bindTooltip(rowHit, tooltipEl, stackTooltip(cat, series, matrix[ci], -1, spec.unit));
    svg.appendChild(rowHit);

    let cursor = leftPad;
    matrix[ci].forEach((v, si) => {
      if (v <= 0) return;
      const w = sx(v);
      const seg = el("rect", { class: "mk-bar", style: lag(ci), x: cursor, y: barY, width: w, height: barH, fill: colors[si], stroke: PALETTE.card, "stroke-width": 1.5 });
      bindTooltip(seg, tooltipEl, stackTooltip(cat, series, matrix[ci], si, spec.unit));
      svg.appendChild(seg);
      const label = formatValue(v, spec.unit);
      if (w >= textWidth(label, 12, 600) + 10) {
        svg.appendChild(el("text", { class: "mk-fade", style: lag(ci), x: cursor + w / 2, y: barY + barH - 5, "text-anchor": "middle", fill: segmentTextColor(colors[si]), "font-size": 12, "font-weight": 600, "pointer-events": "none" }, label));
      }
      cursor += w;
    });
    svg.appendChild(el("text", { class: "mk-fade", style: lag(ci), x: cursor + 6, y: barY + barH - 5, fill: PALETTE.ink, "font-size": 13, "font-weight": 600, "pointer-events": "none" }, totals[ci] == null ? "Partial" : formatValue(totals[ci], spec.unit)));
  });

  return svg;
}

function buildStackedColumns(spec, tooltipEl, W, colors, cats, matrix, totals, scale, narrow) {
  const series = spec.series;
  const leftPad = narrow ? 44 : 52;
  const rightPad = 12;
  const topPad = 24;
  const plotH = narrow ? 200 : 230;
  const plotW = W - leftPad - rightPad;
  const groupW = plotW / Math.max(cats.length, 1);
  const scratch = el("svg", {});
  const botPad = categoryLabels(scratch, cats, leftPad, groupW, 0);
  const svg = newSvg(spec, W, topPad + plotH + botPad);
  const barW = Math.min(groupW * 0.62, 56);

  scale.ticks.forEach((t) => {
    const y = topPad + plotH * (1 - t / scale.max);
    svg.appendChild(el("line", { x1: leftPad, y1: y, x2: W - rightPad, y2: y, stroke: t === 0 ? PALETTE.ink : PALETTE.grid, "stroke-width": 1 }));
    svg.appendChild(el("text", { x: leftPad - 8, y: y + 4, "text-anchor": "end", fill: PALETTE.ink, "font-size": 12 }, formatValue(t, spec.unit)));
  });

  cats.forEach((cat, ci) => {
    const x = leftPad + ci * groupW + (groupW - barW) / 2;
    const colHit = el("rect", { x: leftPad + ci * groupW, y: topPad - 20, width: groupW, height: plotH + 24, fill: "transparent" });
    bindTooltip(colHit, tooltipEl, stackTooltip(cat, series, matrix[ci], -1, spec.unit));
    svg.appendChild(colHit);

    let cursor = topPad + plotH;
    matrix[ci].forEach((v, si) => {
      if (v <= 0) return;
      const h = (v / scale.max) * plotH;
      cursor -= h;
      const seg = el("rect", { class: "mk-col", style: lag(ci), x, y: cursor, width: barW, height: h, fill: colors[si], stroke: PALETTE.card, "stroke-width": 1.5 });
      bindTooltip(seg, tooltipEl, stackTooltip(cat, series, matrix[ci], si, spec.unit));
      svg.appendChild(seg);
      if (h >= 18 && barW >= textWidth(formatValue(v, spec.unit), 12, 600) + 8) {
        svg.appendChild(el("text", { class: "mk-fade", style: lag(ci), x: x + barW / 2, y: cursor + h / 2 + 4, "text-anchor": "middle", fill: segmentTextColor(colors[si]), "font-size": 12, "font-weight": 600, "pointer-events": "none" }, formatValue(v, spec.unit)));
      }
    });
    svg.appendChild(el("text", { class: "mk-fade", style: lag(ci), x: x + barW / 2, y: cursor - 6, "text-anchor": "middle", fill: PALETTE.ink, "font-size": 13, "font-weight": 600, "pointer-events": "none" }, totals[ci] == null ? "…" : formatValue(totals[ci], spec.unit)));
  });

  categoryLabels(svg, cats, leftPad, groupW, topPad + plotH);
  return svg;
}

/* --- line --- */

const SHORT_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
function formatAxisX(lbl) {
  const s = String(lbl ?? "");
  const m = /^(\d{4})-(\d{2})$/.exec(s);
  if (m) {
    const mi = Number(m[2]) - 1;
    if (mi >= 0 && mi < 12) return `${SHORT_MONTHS[mi]} '${m[1].slice(2)}`;
  }
  return s;
}

function buildLineChart(spec, tooltipEl, W, colors) {
  const series = spec.series;
  const xs = series[0].points.map((p) => p.x);
  const xTicks = xs.map(formatAxisX);
  const narrow = W < 520;
  const allVals = series.flatMap((s) => s.points.filter((p) => p.y != null).map((p) => Number(p.y)));
  const rawMin = allVals.length ? Math.min(...allVals) : 0;
  const rawMax = allVals.length ? Math.max(...allVals) : 1;
  // Use a focused range when all series cluster tightly well above zero (e.g., 55%-78% FEVS engagement scores).
  const tightBand = rawMin >= 25 && (rawMax - rawMin) < rawMax * 0.45 && series.length >= 2;
  const scale = tightBand
    ? niceRange(Math.max(0, rawMin - Math.max(2, (rawMax - rawMin) * 0.15)), rawMax + Math.max(2, (rawMax - rawMin) * 0.15), 4)
    : { min: 0, ...niceScale(Math.max(rawMax, 1e-6) * 1.04, 4) };
  const minVal = scale.min ?? 0;
  const maxVal = scale.max;
  const spanY = Math.max(maxVal - minVal, 1e-6);
  const maxYTickW = Math.max(...scale.ticks.map((t) => textWidth(formatValue(t, spec.unit), 12)), 32);
  const leftPad = Math.max(narrow ? 48 : 56, Math.ceil(maxYTickW) + 14);
  const rightPad = 24;
  const topPad = 24;
  const botPad = 32;
  const H = narrow ? 240 : 248;
  const plotW = W - leftPad - rightPad;
  const plotH = H - topPad - botPad;
  const svg = newSvg(spec, W, H);
  const yOf = (v) => topPad + plotH - ((Number(v) - minVal) / spanY) * plotH;

  scale.ticks.forEach((t, ti) => {
    const y = yOf(t);
    svg.appendChild(el("line", { x1: leftPad, y1: y, x2: W - rightPad, y2: y, stroke: ti === 0 ? PALETTE.ink : PALETTE.grid, "stroke-width": 1 }));
    svg.appendChild(el("text", { x: leftPad - 8, y: y + 4, "text-anchor": "end", fill: PALETTE.ink, "font-size": 12 }, formatValue(t, spec.unit)));
  });

  const stepX = xs.length > 1 ? plotW / (xs.length - 1) : 0;
  const xOf = (i) => (xs.length > 1 ? leftPad + i * stepX : leftPad + plotW / 2);

  // Collision-free x labels: compute exact pixel bounds and always preserve first & last without colliding.
  const maxLabelW = Math.max(...xTicks.map((x) => textWidth(x, 12)));
  const every = stepX > 0 ? Math.max(1, Math.ceil((maxLabelW + 14) / stepX)) : 1;
  const placedTicks = [];
  const tickMeta = (i) => {
    const lbl = xTicks[i];
    const w = textWidth(lbl, 12);
    const x = xOf(i);
    const isLast = i === xs.length - 1;
    const anchor = i === 0 && leftPad < w / 2 + 4 ? "start" : isLast && rightPad < w / 2 + 4 ? "end" : "middle";
    const left = anchor === "start" ? x : anchor === "end" ? x - w : x - w / 2;
    return { i, lbl, x, anchor, left, right: left + w };
  };
  for (let i = 0; i < xs.length; i += 1) {
    const isLast = i === xs.length - 1;
    if (i !== 0 && !isLast && i % every !== 0) continue;
    const cur = tickMeta(i);
    const prev = placedTicks[placedTicks.length - 1];
    if (prev && cur.left < prev.right + 10) {
      if (isLast && placedTicks.length > 1) {
        placedTicks.pop();
        placedTicks.push(cur);
      }
      continue;
    }
    placedTicks.push(cur);
  }
  placedTicks.forEach((tk) => {
    svg.appendChild(el("text", { x: tk.x, y: topPad + plotH + 20, "text-anchor": tk.anchor, fill: PALETTE.ink, "font-size": 12 }, tk.lbl));
  });

  const guide = el("line", { x1: 0, y1: topPad, x2: 0, y2: topPad + plotH, stroke: PALETTE.slate, "stroke-width": 1, "stroke-dasharray": "3 3", visibility: "hidden", "pointer-events": "none" });
  svg.appendChild(guide);

  const dotsBySeries = [];
  const placedLabels = [];
  series.forEach((s, si) => {
    const color = colors[si];
    const coords = s.points.map((p, i) => p.y == null ? null : [xOf(i), yOf(p.y)]);
    const pathD = coords.map((point, i) => {
      if (!point) return "";
      const [x, y] = point;
      return `${coords[i - 1] ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)}`;
    }).join(" ");
    svg.appendChild(el("path", { class: "mk-line", style: lag(si, 60), pathLength: 1, d: pathD, fill: "none", stroke: color, "stroke-width": 2.4, "stroke-linejoin": "round", "stroke-linecap": "round" }));

    const showAll = s.points.length <= 24;
    const dots = coords.map((point, i) => {
      if (!point) return null;
      const [cx, cy] = point;
      const dot = el("circle", { class: "mk-dot", style: lag(i, 16, 240), cx, cy, r: showAll ? 3.5 : 0, fill: color, stroke: PALETTE.card, "stroke-width": 1.5, "pointer-events": "none" });
      svg.appendChild(dot);
      return dot;
    });
    dotsBySeries.push({ dots, showAll });

    // A peak label in a dense comparison can cover another series' point.
    // Keep the lines readable and show exact values in the shared tooltip.
    if (series.length > 2) return;
    // peak label
    let peak = -1;
    s.points.forEach((p, i) => {
      if (p.y != null && (peak < 0 || Number(p.y) > Number(s.points[peak].y))) peak = i;
    });
    if (peak < 0) return;
    const [px, py] = coords[peak];
    dots[peak].setAttribute("r", 4.5);
    if (si === 0 && s.points.length > 2) {
      svg.appendChild(el("path", {
        d: `M${(px - 9).toFixed(1)} ${(py + 1).toFixed(1)}c.4-5.4 4.6-9 9.6-8.6s8.4 4.6 8 9.4-4.8 8.4-9.6 8-8.6-4.2-8.2-9.2c.1-1 .4-1.9.8-2.6`,
        fill: "none", stroke: PALETTE.ochre, "stroke-width": 2, "stroke-linecap": "round", "pointer-events": "none",
      }));
    }
    const text = formatValue(s.points[peak].y, spec.unit);
    const tw = textWidth(text, 12, 600);
    const above = py - 10 >= 12;
    const ly = above ? py - 9 : py + 19;
    const lx = Math.min(Math.max(px, leftPad + tw / 2), W - 4 - tw / 2);
    const box = { x: lx - tw / 2, y: ly - 12, w: tw, h: 14 };
    const coversPoint = series.some((other, j) => j !== si && other.points.some((p, i) =>
      p.y != null && Math.abs(xOf(i) - lx) <= tw / 2 + 6 && yOf(p.y) >= box.y - 6 && yOf(p.y) <= box.y + box.h + 6
    ));
    const clash = placedLabels.some((b) => box.x < b.x + b.w && box.x + box.w > b.x && box.y < b.y + b.h && box.y + box.h > b.y);
    if (!coversPoint && !clash) {
      placedLabels.push(box);
      svg.appendChild(el("text", halo({ class: "mk-fade", style: "--d:260ms", x: lx, y: ly, "text-anchor": "middle", fill: PALETTE.ink, "font-size": 12, "font-weight": 600, "pointer-events": "none" }), text));
    }
  });

  // hover surface: guideline + all series values at the nearest x
  const overlay = el("rect", { x: leftPad, y: topPad - 6, width: plotW, height: plotH + 12, fill: "transparent" });
  svg.style.touchAction = "pan-y pinch-zoom";
  overlay.style.cursor = "crosshair";
  overlay.setAttribute("data-tip", "1");
  let activeIdx = -1;
  const clear = () => {
    guide.setAttribute("visibility", "hidden");
    dotsBySeries.forEach(({ dots, showAll }) => dots.forEach((d) => d?.setAttribute("r", showAll ? 3.5 : 0)));
    activeIdx = -1;
    tooltipEl.hidden = true;
  };
  const move = (ev) => {
    const box = svg.getBoundingClientRect();
    const px = ((ev.clientX - box.left) / box.width) * W;
    const idx = xs.length > 1 ? Math.min(xs.length - 1, Math.max(0, Math.round((px - leftPad) / stepX))) : 0;
    if (idx !== activeIdx) {
      dotsBySeries.forEach(({ dots, showAll }) => {
        dots.forEach((d, i) => d?.setAttribute("r", i === idx ? 5.5 : showAll ? 3.5 : 0));
      });
      activeIdx = idx;
    }
    const gx = xOf(idx);
    guide.setAttribute("x1", gx);
    guide.setAttribute("x2", gx);
    guide.setAttribute("visibility", "visible");
    const lines = [`<strong>${esc(xs[idx])}</strong>`];
    series.forEach((s) => {
      const pt = s.points[idx] || {};
      const n = pt.y != null && pt.n != null ? ` (n = ${Number(pt.n).toLocaleString()})` : "";
      lines.push(`${esc(s.name || "Value")}: ${formatTooltipValue(pt.y, spec.unit)}${n}`);
    });
    placeTip(tooltipEl, lines, ev.clientX, ev.clientY);
  };
  ensureTipGlobals(tooltipEl);
  // A finger reads the line on a tap, or by sliding sideways along it. A touch that turns out to
  // be the start of a page scroll shows nothing.
  let down = null;
  const feel = (ev) => {
    if (ev.pointerType !== "touch") move(ev);
    else if (ev.type === "pointerdown") down = ev;
    else if (ev.type === "pointermove" && down && Math.abs(ev.clientX - down.clientX) > Math.max(5, Math.abs(ev.clientY - down.clientY))) move(ev);
  };
  overlay.addEventListener("pointerenter", feel);
  overlay.addEventListener("pointermove", feel);
  overlay.addEventListener("pointerdown", feel);
  overlay.addEventListener("pointercancel", () => { down = null; clear(); });
  overlay.addEventListener("pointerup", () => { down = null; });
  overlay.addEventListener("click", move);
  overlay.addEventListener("pointerleave", (ev) => {
    if (ev.pointerType === "mouse") clear();
  });
  svg.appendChild(overlay);

  return svg;
}

/* --- scatter with OLS trendline, headcount-scaled bubbles, labeled outliers --- */

function buildScatterChart(spec, tooltipEl, W) {
  const s = spec.series[0];
  const pts = s.points
    .map((p) => ({ ...p, x: Number(p.x), y: Number(p.y), n: p.n == null ? null : Number(p.n) }))
    .filter((p) => Number.isFinite(p.x) && Number.isFinite(p.y));
  const narrow = W < 520;
  const H = narrow ? 315 : Math.round(Math.min(345, Math.max(295, W * 0.43)));
  const xUnit = spec.x_unit || inferUnit(spec.x_label);
  const yUnit = spec.y_unit || spec.unit || inferUnit(spec.y_label);
  const xr = niceRange(Math.min(...pts.map((p) => p.x)), Math.max(...pts.map((p) => p.x)), narrow ? 4 : 6);
  const yr = niceRange(Math.min(...pts.map((p) => p.y)), Math.max(...pts.map((p) => p.y)), 5);
  const maxYTickW = Math.max(...yr.ticks.map((t) => textWidth(formatValue(t, yUnit), 12)), 34);
  const L = Math.max(narrow ? 62 : 70, Math.ceil(maxYTickW) + (spec.y_label ? 28 : 14));
  const R = 18;
  const T = 14;
  const B = 56;
  const svg = newSvg(spec, W, H);
  const plotW = W - L - R;
  const plotH = H - T - B;
  const sx = (v) => L + ((v - xr.min) / (xr.max - xr.min)) * plotW;
  const sy = (v) => T + plotH - ((v - yr.min) / (yr.max - yr.min)) * plotH;

  yr.ticks.forEach((t) => {
    const y = sy(t);
    svg.appendChild(el("line", { x1: L, y1: y, x2: W - R, y2: y, stroke: PALETTE.grid, "stroke-width": 1 }));
    svg.appendChild(el("text", { x: L - 8, y: y + 4, "text-anchor": "end", fill: PALETTE.ink, "font-size": 12 }, formatValue(t, yUnit)));
  });
  let lastXTickRight = -Infinity;
  xr.ticks.forEach((t, ti) => {
    const x = sx(t);
    svg.appendChild(el("line", { x1: x, y1: T, x2: x, y2: T + plotH, stroke: PALETTE.grid, "stroke-width": 1 }));
    const lbl = formatValue(t, xUnit);
    const tw = textWidth(lbl, 12);
    // Anchor leftmost tick 'start' at L+4 and rightmost 'end' at W-R so origin ticks never collide with y-axis labels.
    const isFirst = ti === 0;
    const isLast = ti === xr.ticks.length - 1;
    const anchor = isFirst ? "start" : isLast ? "end" : "middle";
    const tx = isFirst ? Math.max(x, L + 4) : isLast ? Math.min(x, W - R) : x;
    const left = anchor === "start" ? tx : anchor === "end" ? tx - tw : tx - tw / 2;
    if (left >= lastXTickRight + 8) {
      svg.appendChild(el("text", { x: tx, y: T + plotH + 18, "text-anchor": anchor, fill: PALETTE.ink, "font-size": 12 }, lbl));
      lastXTickRight = left + tw;
    }
  });
  svg.appendChild(el("line", { x1: L, y1: T + plotH, x2: W - R, y2: T + plotH, stroke: PALETTE.ink, "stroke-width": 1 }));
  svg.appendChild(el("line", { x1: L, y1: T, x2: L, y2: T + plotH, stroke: PALETTE.ink, "stroke-width": 1 }));

  // axis titles
  if (spec.x_label) {
    addText(svg, L + plotW / 2, H - 10, wrapText(spec.x_label, plotW, 13, 600, 1), { "text-anchor": "middle", fill: PALETTE.ink, "font-size": 13, "font-weight": 600 });
  }
  if (spec.y_label) {
    const yl = el("text", { x: 14, y: T + plotH / 2, "text-anchor": "middle", transform: `rotate(-90 14 ${T + plotH / 2})`, fill: PALETTE.ink, "font-size": 13, "font-weight": 600 }, spec.y_label);
    svg.appendChild(yl);
  }

  // trendline (clipped to the plot)
  const tl = spec.trendline;
  if (tl && Number.isFinite(Number(tl.slope)) && Number.isFinite(Number(tl.intercept))) {
    const id = `scatter-clip-${++uid}`;
    const clip = el("clipPath", { id });
    clip.appendChild(el("rect", { x: L, y: T, width: plotW, height: plotH }));
    svg.appendChild(clip);
    const y0 = Number(tl.slope) * xr.min + Number(tl.intercept);
    const y1 = Number(tl.slope) * xr.max + Number(tl.intercept);
    svg.appendChild(el("line", { class: "mk-fade", style: "--d:200ms", x1: sx(xr.min), y1: sy(y0), x2: sx(xr.max), y2: sy(y1), stroke: PALETTE.slate, "stroke-width": 1.8, "stroke-dasharray": "6 4", "clip-path": `url(#${id})`, "pointer-events": "none" }));
  }

  // outlier ranking: extreme x or y, or large headcount
  const mean = (a) => a.reduce((t, v) => t + v, 0) / a.length;
  const sd = (a, m) => Math.sqrt(a.reduce((t, v) => t + (v - m) ** 2, 0) / a.length) || 1;
  const mx = mean(pts.map((p) => p.x));
  const my = mean(pts.map((p) => p.y));
  const sdx = sd(pts.map((p) => p.x), mx);
  const sdy = sd(pts.map((p) => p.y), my);
  const ns = pts.map((p) => p.n).filter((v) => v != null);
  const minN = ns.length ? Math.min(...ns) : 0;
  const maxN = ns.length ? Math.max(...ns) : 0;
  pts.forEach((p) => {
    p.z = Math.max(Math.abs((p.x - mx) / sdx), Math.abs((p.y - my) / sdy));
    p.size = p.n != null && maxN > 0 ? Math.sqrt(p.n / maxN) : 0;
    p.score = p.z + 0.9 * p.size;
  });
  const labelWrapW = narrow ? 96 : 150;
  // very long names stay in the tooltip; the 6 labels go to the notable points that fit in 3 lines
  const labeled = [...pts]
    .sort((a, b) => b.score - a.score)
    .filter((p) => wrapText(String(p.label || p.x), labelWrapW, 12, 600, 99).length <= 3)
    .slice(0, 6);
  const labeledSet = new Set(labeled);

  const rMin = narrow ? 4.5 : 5;
  const rMax = narrow ? 11 : 15;
  pts.forEach((p) => {
    p.r = p.n != null && maxN > minN ? rMin + (rMax - rMin) * Math.sqrt((p.n - minN) / (maxN - minN)) : p.n != null ? (rMin + rMax) / 2 : 6;
    p.cx = sx(p.x);
    p.cy = sy(p.y);
    p.outlier = labeledSet.has(p) && p.z >= 1.5;
  });

  // draw big first so small bubbles stay clickable on top
  [...pts].sort((a, b) => b.r - a.r).forEach((p, order) => {
    const c = el("circle", {
      class: "mk-dot",
      style: lag(order, 12, 200),
      cx: p.cx,
      cy: p.cy,
      r: p.r,
      fill: PALETTE.green,
      "fill-opacity": 0.45,
      stroke: p.outlier ? PALETTE.ochre : PALETTE.card,
      "stroke-width": p.outlier ? 2.2 : 1.5,
    });
    const meta = p.meta || {};
    const extra = Object.entries(meta)
      .filter(([k, v]) => k !== "department" && v != null && typeof v !== "object")
      .slice(0, 4)
      .map(([k, v]) => `${esc(k.replaceAll("_", " "))}: ${esc(typeof v === "number" ? formatTooltipValue(v, null) : v)}`);
    bindTooltip(c, tooltipEl, [
      `<strong>${esc(p.label || p.x)}</strong>`,
      meta.department ? esc(meta.department) : "",
      `${esc(spec.x_label || "X")}: ${formatTooltipValue(p.x, xUnit)}`,
      `${esc(spec.y_label || "Y")}: ${formatTooltipValue(p.y, yUnit)}`,
      p.n != null ? `Headcount: ${Math.round(p.n).toLocaleString()}` : "",
      ...extra,
    ].filter(Boolean));
    svg.appendChild(c);
  });

  // non-overlapping labels for the notable outliers: pick the least-cluttered spot per label
  const placed = [];
  const plotBox = { x: L + 2, y: T + 2, w: plotW - 4, h: plotH - 4 };
  const overlaps = (a, b) => a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
  const hitsCircle = (b, c, pad) => {
    const nx = Math.max(b.x, Math.min(c.cx, b.x + b.w));
    const ny = Math.max(b.y, Math.min(c.cy, b.y + b.h));
    return (nx - c.cx) ** 2 + (ny - c.cy) ** 2 < (c.r + pad) ** 2;
  };
  const trend = tl && Number.isFinite(Number(tl.slope)) && Number.isFinite(Number(tl.intercept))
    ? (() => {
        const pts2 = [];
        for (let i = 0; i <= 40; i += 1) {
          const xv = xr.min + ((xr.max - xr.min) * i) / 40;
          pts2.push([sx(xv), sy(Number(tl.slope) * xv + Number(tl.intercept))]);
        }
        return pts2;
      })()
    : [];
  const hitsTrend = (b) => trend.some(([x, y]) => x >= b.x - 2 && x <= b.x + b.w + 2 && y >= b.y - 2 && y <= b.y + b.h + 2);
  labeled.forEach((p) => {
    const lines = wrapText(String(p.label || p.x), labelWrapW, 12, 600, 3);
    const w = Math.max(...lines.map((l) => textWidth(l, 12, 600)));
    const h = lines.length * 14;
    let best = null;
    [4, 14, 24].forEach((gap, ring) => {
      [
        { anchor: "start", x: p.cx + p.r + gap, y: p.cy - h / 2 },
        { anchor: "end", x: p.cx - p.r - gap, y: p.cy - h / 2 },
        { anchor: "middle", x: p.cx, y: p.cy - p.r - gap - h },
        { anchor: "middle", x: p.cx, y: p.cy + p.r + gap },
        { anchor: "start", x: p.cx + p.r + gap, y: p.cy - p.r - h - gap },
        { anchor: "end", x: p.cx - p.r - gap, y: p.cy - p.r - h - gap },
        { anchor: "start", x: p.cx + p.r + gap, y: p.cy + p.r + gap },
        { anchor: "end", x: p.cx - p.r - gap, y: p.cy + p.r + gap },
      ].forEach((o, k) => {
        const bx = { x: o.anchor === "start" ? o.x : o.anchor === "end" ? o.x - w : o.x - w / 2, y: o.y, w, h };
        if (bx.x < plotBox.x || bx.y < plotBox.y || bx.x + bx.w > plotBox.x + plotBox.w || bx.y + bx.h > plotBox.y + plotBox.h) return;
        if (placed.some((q) => overlaps(bx, q))) return;
        const circleHits = pts.filter((c) => hitsCircle(bx, c, 2)).length;
        const cost = circleHits * 20 + (hitsTrend(bx) ? 4 : 0) + ring * 2 + k * 0.1;
        if (!best || cost < best.cost) best = { cost, o, bx, circleHits };
      });
    });
    if (!best || best.circleHits > 0) return;
    placed.push(best.bx);
    addText(svg, best.o.x, best.bx.y + 11, lines, halo({ "text-anchor": best.o.anchor, fill: PALETTE.ink, "font-size": 12, "font-weight": 600, "pointer-events": "none" }), 14);
  });

  return svg;
}
