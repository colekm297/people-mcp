/**
 * Lightweight, high-contrast SVG chart renderer in Cole's editorial palette.
 * Supports: horizontal_bar, grouped_bar, bar, line, diverging.
 */

const PALETTE = {
  green: "#1b4d3e",
  slate: "#46617a",
  ochre: "#bc7e2e",
  ink: "#1c1a17",
};

const SVG_NS = "http://www.w3.org/2000/svg";

function el(tag, attrs = {}, text = null) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    node.setAttribute(k, String(v));
  }
  if (text !== null) node.textContent = text;
  return node;
}

export function formatValue(val, unit) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  const num = Number(val);
  if (unit === "usd") {
    if (Math.abs(num) >= 1000) return `$${Math.round(num / 1000)}K`;
    return `$${Math.round(num).toLocaleString()}`;
  }
  if (unit === "pct") return `${num.toFixed(1)}%`;
  if (unit === "ratio") return `${num.toFixed(2)}x`;
  if (unit === "count") {
    if (Math.abs(num) >= 1_000_000) return `${(num / 1_000_000).toFixed(2)}M`;
    if (Math.abs(num) >= 1_000) return `${(num / 1_000).toFixed(1)}K`;
    return Math.round(num).toLocaleString();
  }
  return num.toFixed(2);
}

function formatTooltipValue(val, unit) {
  if (val === null || val === undefined) return "Suppressed (<5)";
  const num = Number(val);
  if (unit === "usd") return `$${Math.round(num).toLocaleString()}`;
  if (unit === "pct") return `${num.toFixed(2)}%`;
  if (unit === "ratio") return `${num.toFixed(2)}`;
  if (unit === "count") return Math.round(num).toLocaleString();
  return String(val);
}

function truncateLabel(str, maxLen = 26) {
  const s = String(str ?? "");
  return s.length > maxLen ? `${s.slice(0, maxLen - 1)}…` : s;
}

function bindTooltip(node, tooltipEl, htmlLines) {
  node.style.cursor = "pointer";
  const show = (ev) => {
    tooltipEl.innerHTML = htmlLines.join("<br>");
    tooltipEl.hidden = false;
    const pad = 12;
    const rect = tooltipEl.getBoundingClientRect();
    let left = ev.clientX + pad;
    let top = ev.clientY - rect.height - pad;
    if (left + rect.width > window.innerWidth - 8) left = ev.clientX - rect.width - pad;
    if (left < 8) left = 8;
    if (top < 8) top = ev.clientY + pad;
    tooltipEl.style.left = `${left}px`;
    tooltipEl.style.top = `${top}px`;
  };
  node.addEventListener("mouseenter", show);
  node.addEventListener("mousemove", show);
  node.addEventListener("mouseleave", () => {
    tooltipEl.hidden = true;
  });
}

export function renderChart(container, spec, tooltipEl) {
  container.innerHTML = "";
  const series = spec.series || [];
  if (!series.length || !series[0].points || !series[0].points.length) {
    const empty = document.createElement("p");
    empty.textContent = "No reportable data points inside this scope.";
    container.appendChild(empty);
    return;
  }

  // Render legend when multiple series exist or diverging positive/negative
  if (series.length > 1 || spec.chart_type === "diverging") {
    const legend = document.createElement("div");
    legend.className = "chart-legend";
    if (spec.chart_type === "diverging") {
      [
        ["Increases / Positive", PALETTE.ochre],
        ["Reduces / Negative", PALETTE.green],
      ].forEach(([label, color]) => {
        const item = document.createElement("span");
        item.className = "legend-item";
        item.innerHTML = `<span class="legend-swatch" style="background:${color}"></span>${label}`;
        legend.appendChild(item);
      });
    } else {
      series.forEach((s) => {
        const color = PALETTE[s.color] || PALETTE.green;
        const item = document.createElement("span");
        item.className = "legend-item";
        item.innerHTML = `<span class="legend-swatch" style="background:${color}"></span>${s.name}`;
        legend.appendChild(item);
      });
    }
    container.appendChild(legend);
  }

  const wrap = document.createElement("div");
  wrap.className = "chart-wrap";
  container.appendChild(wrap);

  const type = spec.chart_type || "horizontal_bar";
  if (type === "line") {
    wrap.appendChild(buildLineChart(spec, tooltipEl));
  } else if (type === "diverging") {
    wrap.appendChild(buildDivergingChart(spec, tooltipEl));
  } else if (type === "grouped_bar") {
    wrap.appendChild(buildGroupedBarChart(spec, tooltipEl));
  } else {
    wrap.appendChild(buildHorizontalBarChart(spec, tooltipEl));
  }
}

function buildHorizontalBarChart(spec, tooltipEl) {
  const s = spec.series[0];
  const pts = s.points;
  const color = PALETTE[s.color] || PALETTE.green;
  const width = 680;
  const rowH = 32;
  const leftPad = 195;
  const rightPad = 68;
  const topPad = 12;
  const botPad = 24;
  const height = topPad + pts.length * rowH + botPad;
  const plotW = width - leftPad - rightPad;
  const maxVal = Math.max(...pts.map((p) => Number(p.y) || 0), 1e-6);

  const svg = el("svg", { class: "chart-svg", viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": spec.title });

  // Vertical gridlines
  [0, 0.5, 1].forEach((frac) => {
    const x = leftPad + frac * plotW;
    svg.appendChild(el("line", { x1: x, y1: topPad, x2: x, y2: height - botPad, stroke: "#d6cbb8", "stroke-width": 1 }));
    svg.appendChild(
      el("text", { x, y: height - 6, "text-anchor": frac === 0 ? "start" : frac === 1 ? "end" : "middle", fill: "#46617a", "font-size": 11 }, formatValue(maxVal * frac, spec.unit))
    );
  });

  pts.forEach((p, idx) => {
    const y = topPad + idx * rowH;
    const val = Number(p.y) || 0;
    const barW = Math.max(2, (val / maxVal) * plotW);

    svg.appendChild(
      el("text", { x: leftPad - 10, y: y + 18, "text-anchor": "end", fill: "#1c1a17", "font-size": 12.5, "font-weight": 500 }, truncateLabel(p.x, 28))
    );

    const rect = el("rect", {
      x: leftPad,
      y: y + 5,
      width: barW,
      height: 18,
      rx: 3,
      fill: color,
    });
    const lines = [
      `<strong>${p.x}</strong>`,
      `${s.name}: ${formatTooltipValue(p.y, spec.unit)}`,
      p.n != null ? `Sample / Count: ${Number(p.n).toLocaleString()}` : "",
    ].filter(Boolean);
    bindTooltip(rect, tooltipEl, lines);
    svg.appendChild(rect);

    svg.appendChild(
      el("text", { x: leftPad + barW + 6, y: y + 18, fill: "#1c1a17", "font-size": 12, "font-weight": 600 }, formatValue(val, spec.unit))
    );
  });

  return svg;
}

function buildDivergingChart(spec, tooltipEl) {
  const s = spec.series[0];
  const pts = s.points;
  const width = 700;
  const rowH = 34;
  const leftPad = 275;
  const rightPad = 56;
  const topPad = 14;
  const botPad = 24;
  const height = topPad + pts.length * rowH + botPad;
  const plotW = width - leftPad - rightPad;
  const maxAbs = Math.max(...pts.map((p) => Math.abs(Number(p.y) || 0)), 1e-6);
  const zeroX = leftPad + plotW / 2;

  const svg = el("svg", { class: "chart-svg", viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": spec.title });

  // Grid & center zero line
  [-1, 0, 1].forEach((sgn) => {
    const x = zeroX + sgn * (plotW / 2);
    svg.appendChild(el("line", { x1: x, y1: topPad, x2: x, y2: height - botPad, stroke: sgn === 0 ? "#1c1a17" : "#d6cbb8", "stroke-width": sgn === 0 ? 1.2 : 1 }));
    svg.appendChild(
      el("text", { x, y: height - 6, "text-anchor": "middle", fill: "#46617a", "font-size": 11 }, sgn === 0 ? "0" : `${sgn > 0 ? "+" : ""}${formatValue(sgn * maxAbs, spec.unit)}`)
    );
  });

  pts.forEach((p, idx) => {
    const y = topPad + idx * rowH;
    const val = Number(p.y) || 0;
    const barW = Math.max(2, (Math.abs(val) / maxAbs) * (plotW / 2));
    const isPos = val >= 0;
    const x = isPos ? zeroX : zeroX - barW;
    const fill = isPos ? PALETTE.ochre : PALETTE.green;

    svg.appendChild(
      el("text", { x: leftPad - 10, y: y + 19, "text-anchor": "end", fill: "#1c1a17", "font-size": 12, "font-weight": 400 }, truncateLabel(p.x, 42))
    );

    const rect = el("rect", { x, y: y + 6, width: barW, height: 18, rx: 3, fill });
    const meta = p.meta || {};
    const lines = [
      `<strong>${p.x}</strong>`,
      `Impact: ${val > 0 ? "+" : ""}${formatTooltipValue(val, spec.unit)}`,
      meta.r != null ? `Correlation r: ${Number(meta.r).toFixed(2)} (${meta.strength || ""})` : "",
      meta.category ? `Source: ${meta.category}` : "",
    ].filter(Boolean);
    bindTooltip(rect, tooltipEl, lines);
    svg.appendChild(rect);

    const labelX = isPos ? x + barW + 5 : x - 5;
    svg.appendChild(
      el("text", {
        x: labelX,
        y: y + 19,
        "text-anchor": isPos ? "start" : "end",
        fill: "#1c1a17",
        "font-size": 11.5,
        "font-weight": 600,
      }, `${val > 0 ? "+" : ""}${formatValue(val, spec.unit)}`)
    );
  });

  return svg;
}

function buildGroupedBarChart(spec, tooltipEl) {
  const series = spec.series;
  const cats = series[0].points.map((p) => p.x);
  const width = 680;
  const height = 280;
  const leftPad = 48;
  const rightPad = 16;
  const topPad = 16;
  const botPad = 68;
  const plotW = width - leftPad - rightPad;
  const plotH = height - topPad - botPad;

  const allVals = series.flatMap((s) => s.points.map((p) => Number(p.y) || 0));
  const maxVal = Math.max(...allVals, 1e-6) * 1.12;

  const svg = el("svg", { class: "chart-svg", viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": spec.title });

  // Horizontal gridlines
  [0, 0.25, 0.5, 0.75, 1].forEach((f) => {
    const y = topPad + plotH * (1 - f);
    svg.appendChild(el("line", { x1: leftPad, y1: y, x2: width - rightPad, y2: y, stroke: f === 0 ? "#1c1a17" : "#d6cbb8", "stroke-width": 1 }));
    svg.appendChild(el("text", { x: leftPad - 8, y: y + 4, "text-anchor": "end", fill: "#46617a", "font-size": 11 }, formatValue(maxVal * f, spec.unit)));
  });

  const groupW = plotW / Math.max(cats.length, 1);
  const innerW = Math.min(groupW * 0.76, 66);
  const barW = Math.max(6, (innerW - (series.length - 1) * 3) / series.length);

  cats.forEach((cat, ci) => {
    const gx = leftPad + ci * groupW + (groupW - innerW) / 2;
    series.forEach((s, si) => {
      const pt = s.points[ci] || { x: cat, y: 0 };
      const val = Number(pt.y) || 0;
      const bh = Math.max(1, (val / maxVal) * plotH);
      const x = gx + si * (barW + 3);
      const y = topPad + plotH - bh;
      const rect = el("rect", { x, y, width: barW, height: bh, rx: 2, fill: PALETTE[s.color] || PALETTE.green });
      const lines = [
        `<strong>${cat}</strong>`,
        `${s.name}: ${formatTooltipValue(pt.y, spec.unit)}`,
        pt.n != null ? `Count: ${Number(pt.n).toLocaleString()}` : "",
      ].filter(Boolean);
      bindTooltip(rect, tooltipEl, lines);
      svg.appendChild(rect);
    });

    const lx = leftPad + ci * groupW + groupW / 2;
    const lbl = el("text", {
      x: lx,
      y: topPad + plotH + 16,
      "text-anchor": cats.length > 6 ? "end" : "middle",
      transform: cats.length > 6 ? `rotate(-28 ${lx} ${topPad + plotH + 16})` : "",
      fill: "#1c1a17",
      "font-size": 11.5,
      "font-weight": 500,
    }, truncateLabel(cat, 18));
    svg.appendChild(lbl);
  });

  return svg;
}

function buildLineChart(spec, tooltipEl) {
  const series = spec.series;
  const xs = series[0].points.map((p) => p.x);
  const width = 680;
  const height = 260;
  const leftPad = 48;
  const rightPad = 20;
  const topPad = 16;
  const botPad = 48;
  const plotW = width - leftPad - rightPad;
  const plotH = height - topPad - botPad;

  const allVals = series.flatMap((s) => s.points.map((p) => Number(p.y) || 0));
  const maxVal = Math.max(...allVals, 1e-6) * 1.15;

  const svg = el("svg", { class: "chart-svg", viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": spec.title });

  [0, 0.25, 0.5, 0.75, 1].forEach((f) => {
    const y = topPad + plotH * (1 - f);
    svg.appendChild(el("line", { x1: leftPad, y1: y, x2: width - rightPad, y2: y, stroke: f === 0 ? "#1c1a17" : "#d6cbb8", "stroke-width": 1 }));
    svg.appendChild(el("text", { x: leftPad - 8, y: y + 4, "text-anchor": "end", fill: "#46617a", "font-size": 11 }, formatValue(maxVal * f, spec.unit)));
  });

  const stepX = xs.length > 1 ? plotW / (xs.length - 1) : plotW;

  xs.forEach((lbl, i) => {
    if (xs.length > 8 && i % 2 !== 0 && i !== xs.length - 1) return;
    const x = leftPad + i * stepX;
    svg.appendChild(el("text", { x, y: topPad + plotH + 20, "text-anchor": "middle", fill: "#1c1a17", "font-size": 11 }, lbl));
  });

  series.forEach((s) => {
    const color = PALETTE[s.color] || PALETTE.green;
    const coords = s.points.map((p, i) => [leftPad + i * stepX, topPad + plotH - ((Number(p.y) || 0) / maxVal) * plotH]);
    const pathD = coords.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
    svg.appendChild(el("path", { d: pathD, fill: "none", stroke: color, "stroke-width": 2.4, "stroke-linejoin": "round" }));

    s.points.forEach((p, i) => {
      const [cx, cy] = coords[i];
      const dot = el("circle", { cx, cy, r: 4, fill: color, stroke: "#fffefb", "stroke-width": 1.5 });
      const lines = [
        `<strong>${p.x}</strong>`,
        `${s.name}: ${formatTooltipValue(p.y, spec.unit)}`,
        p.n != null ? `Exits: ${Number(p.n).toLocaleString()}` : "",
      ].filter(Boolean);
      bindTooltip(dot, tooltipEl, lines);
      svg.appendChild(dot);
    });
  });

  return svg;
}
