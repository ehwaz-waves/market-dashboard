/* Market Radar: reads the JSON the pipeline publishes in data/ and renders three views. */
(function () {
  "use strict";
  const $ = (s) => document.querySelector(s);
  const state = { screen: null, risk: null, hist: null, sort: { key: "u", dir: -1 } };

  const fmt = (v, d = 1, suffix = "") => (v == null || isNaN(v) ? "–" : Number(v).toFixed(d) + suffix);
  const sgn = (v, d = 1) => (v == null ? "–" : (v > 0 ? "+" : "") + Number(v).toFixed(d) + "%");
  const cls = (v) => (v == null ? "" : v > 0 ? "pos" : v < 0 ? "neg" : "");
  const cap = (m) => (m == null ? "–" : m >= 1e6 ? (m / 1e6).toFixed(2) + "T" : m >= 1e3 ? (m / 1e3).toFixed(1) + "B" : m.toFixed(0) + "M");
  const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const quote = (s) => `https://finance.yahoo.com/quote/${encodeURIComponent(s)}`;
  const FLAG = { volume: "Volume", move: "Move", gap: "Gap", range: "Range", high52: "52w high", low52: "52w low", sma200up: "↑200d", sma200down: "↓200d" };

  // Plain-English reasons a stock was flagged.
  function why(d) {
    const out = [];
    if (d.f.includes("volume")) out.push(d.rv >= 3 ? `Volume ${fmt(d.rv, 1)}× normal all week` : `One day traded ${fmt(d.rvMax, 1)}× normal volume`);
    if (d.f.includes("move")) out.push(`${sgn(d.r1w)} in 5 days (${fmt(Math.abs(d.z), 1)}σ, rare for this stock)`);
    if (d.f.includes("gap")) out.push(`Gapped ${sgn(d.gap)} at an open`);
    if (d.f.includes("range")) out.push(`Daily ranges ${fmt(d.atr, 1)}× wider than usual`);
    if (d.f.includes("high52")) out.push("New 52-week high");
    if (d.f.includes("low52")) out.push("New 52-week low");
    if (d.f.includes("sma200up")) out.push("Crossed above its 200-day average");
    if (d.f.includes("sma200down")) out.push("Fell below its 200-day average");
    return out.join(" · ");
  }

  async function getJSON(path) {
    const r = await fetch(path, { cache: "no-cache" });
    if (!r.ok) throw new Error(path + " " + r.status);
    return r.json();
  }

  // ---------- color scales (finviz-like red / grey / green) ----------
  function colorFor(metric) {
    if (metric === "u") return d3.scaleSequential([0, 3], d3.interpolateRgb("#30343f", "#f2c94c")).clamp(true);
    if (metric === "rv") return d3.scaleSequential([0, Math.log(5)], d3.interpolateRgb("#30343f", "#3b82f6")).clamp(true);
    const lim = metric === "r1d" ? 3 : 8;
    return d3.scaleLinear([-lim, -lim / 3, 0, lim / 3, lim], ["#f63538", "#8b444e", "#414554", "#35764e", "#30cc5a"]).clamp(true);
  }
  function valueFor(d, metric) {
    if (metric === "rv") return d.rv == null ? 0 : Math.log(Math.max(d.rv, 1));
    return d[metric];
  }
  function legend(metric) {
    const el = $("#m-legend");
    const sc = colorFor(metric);
    let stops;
    if (metric === "u") stops = [[0, "0"], [1, "1"], [2, "2"], [3, "3+"]];
    else if (metric === "rv") stops = [[0, "1×"], [Math.log(2), "2×"], [Math.log(3), "3×"], [Math.log(5), "5×+"]];
    else { const l = metric === "r1d" ? 3 : 8; stops = [-l, -l / 2, 0, l / 2, l].map((v) => [v, (v > 0 ? "+" : "") + v + "%"]); }
    el.innerHTML = stops.map(([v, t]) => `<span style="background:${sc(v)}">${t}</span>`).join("");
  }

  // ---------- market map ----------
  function renderMap() {
    const s = state.screen;
    if (!s) return;
    const n = +$("#m-universe").value;
    const metric = $("#m-color").value;
    const outline = $("#m-outline").checked;
    legend(metric);
    let rows = s.stocks.filter((d) => d.mc > 0).sort((a, b) => b.mc - a.mc);
    if (n) rows = rows.slice(0, n);
    const bySec = d3.group(rows, (d) => d.sec, (d) => d.ind);
    const root = d3.hierarchy({ name: "US", children: [...bySec].map(([sec, inds]) => ({ name: sec, children: [...inds].map(([ind, kids]) => ({ name: ind, children: kids })) })) })
      .sum((d) => (d.children ? 0 : d.mc)).sort((a, b) => b.value - a.value);
    const box = $("#map");
    const W = box.clientWidth, H = box.clientHeight;
    d3.treemap().size([W, H]).paddingOuter(1).paddingTop((d) => (d.depth === 1 ? 14 : 0)).paddingInner(1).round(true)(root);
    const sc = colorFor(metric);
    const svg = d3.create("svg").attr("width", W).attr("height", H);
    const secs = root.children || [];
    svg.append("g").selectAll("text").data(secs).join("text")
      .attr("x", (d) => d.x0 + 3).attr("y", (d) => d.y0 + 11).attr("font-size", 10).attr("font-weight", 700)
      .text((d) => (d.x1 - d.x0 > 50 ? d.data.name.toUpperCase() : ""));
    const leaves = root.leaves();
    const g = svg.append("g").selectAll("g").data(leaves).join("g").attr("transform", (d) => `translate(${d.x0},${d.y0})`);
    g.append("rect")
      .attr("width", (d) => Math.max(0, d.x1 - d.x0)).attr("height", (d) => Math.max(0, d.y1 - d.y0))
      .attr("fill", (d) => { const v = valueFor(d.data, metric); return v == null ? "#30343f" : sc(v); })
      .attr("stroke", (d) => (outline && d.data.unusual && d.data.liquid ? "#f2c94c" : "none"))
      .attr("stroke-width", (d) => (outline && d.data.unusual && d.data.liquid ? 2 : 0))
      .style("cursor", "pointer")
      .on("mousemove", (ev, d) => showTip(ev, d.data))
      .on("mouseleave", hideTip)
      .on("click", (ev, d) => window.open(quote(d.data.s), "_blank", "noopener"));
    g.each(function (d) {
      const w = d.x1 - d.x0, h = d.y1 - d.y0;
      if (w < 26 || h < 14) return;
      const fs = Math.max(8, Math.min(22, Math.sqrt(w * h) / 4.2));
      const t = d3.select(this).append("text").attr("x", w / 2).attr("text-anchor", "middle").attr("font-weight", 700);
      const showSub = h > fs * 2.3 && w > 38;
      t.append("tspan").attr("x", w / 2).attr("y", showSub ? h / 2 - fs * 0.1 : h / 2 + fs * 0.35).attr("font-size", fs).text(d.data.s);
      if (showSub) {
        const v = metric === "u" ? fmt(d.data.u, 1) : metric === "rv" ? fmt(d.data.rv, 1, "×") : sgn(d.data[metric], 1);
        t.append("tspan").attr("x", w / 2).attr("y", h / 2 + fs * 0.95).attr("font-size", fs * 0.7).attr("font-weight", 400).text(v);
      }
    });
    box.replaceChildren(svg.node());
    $("#sectors").innerHTML = s.sectors.map((x) =>
      `<button type="button" class="sector" data-sector="${esc(x.sector)}" title="Show this sector's unusual stocks"><span>${esc(x.sector)}</span><span><span class="${cls(x.r1w)}">${sgn(x.r1w)}</span> · ${x.unusualLiquid} unusual ›</span></button>`).join("");
    $("#sectors").querySelectorAll(".sector").forEach((b) => b.addEventListener("click", () => {
      $("#u-sector").value = b.dataset.sector;
      $("#u-flag").value = ""; $("#u-dir").value = ""; $("#u-search").value = ""; $("#u-liquid").checked = true;
      location.hash = "#unusual";
    }));
  }

  function showTip(ev, d) {
    const t = $("#tip");
    t.innerHTML = `<b>${esc(d.s)}</b> ${esc(d.n)}<br><span style="color:var(--muted)">${esc(d.ind)}</span>
      <div class="row"><span>Price</span><span>$${fmt(d.p, 2)}</span></div>
      <div class="row"><span>1-day / 5-day</span><span><span class="${cls(d.r1d)}">${sgn(d.r1d)}</span> / <span class="${cls(d.r1w)}">${sgn(d.r1w)}</span></span></div>
      <div class="row"><span>Move (std devs)</span><span>${fmt(d.z, 1)}</span></div>
      <div class="row"><span>Rel. volume</span><span>${fmt(d.rv, 1, "×")} (max day ${fmt(d.rvMax, 1, "×")})</span></div>
      <div class="row"><span>Largest gap</span><span>${sgn(d.gap)}</span></div>
      <div class="row"><span>Market cap</span><span>${cap(d.mc)}</span></div>
      <div class="row"><span>Unusual score</span><span>${fmt(d.u, 2)}</span></div>
      ${d.f.length ? `<div style="margin-top:6px;color:var(--accent)">${esc(why(d)).replace(/ · /g, "<br>")}</div>` : ""}
      <div style="margin-top:4px;color:var(--muted)">Click to open the quote</div>`;
    t.hidden = false;
    const x = Math.min(ev.clientX + 14, window.innerWidth - t.offsetWidth - 8);
    const y = Math.min(ev.clientY + 14, window.innerHeight - t.offsetHeight - 8);
    t.style.left = x + "px"; t.style.top = y + "px";
  }
  function hideTip() { $("#tip").hidden = true; }

  // ---------- unusual table ----------
  const COLS = [
    ["s", "Symbol", "l"], ["n", "Name", "l"], ["sec", "Sector", "l"], ["p", "Price"], ["r1d", "1D"], ["r1w", "5D"],
    ["z", "σ move"], ["rv", "Rel vol"], ["gap", "Max gap"], ["atr", "Range×"], ["fromHi", "From 52w hi"],
    ["mc", "Mkt cap"], ["u", "Score"], ["f", "Why it's unusual", "l"],
  ];
  function renderTable() {
    const s = state.screen;
    if (!s) return;
    const q = $("#u-search").value.trim().toLowerCase();
    const sec = $("#u-sector").value, flag = $("#u-flag").value, dir = $("#u-dir").value, liquid = $("#u-liquid").checked;
    let rows = s.stocks.filter((d) => (flag ? d.f.includes(flag) : d.unusual));
    if (liquid) rows = rows.filter((d) => d.liquid);
    if (sec) rows = rows.filter((d) => d.sec === sec);
    if (dir) rows = rows.filter((d) => (dir === "up" ? d.r1w > 0 : d.r1w < 0));
    if (q) rows = rows.filter((d) => d.s.toLowerCase().includes(q) || (d.n || "").toLowerCase().includes(q));
    const { key, dir: sd } = state.sort;
    rows.sort((a, b) => {
      const x = a[key], y = b[key];
      if (typeof x === "string" || typeof y === "string") return sd * String(x ?? "").localeCompare(String(y ?? ""));
      return sd * ((x ?? -Infinity) - (y ?? -Infinity));
    });
    $("#u-count").textContent = `${rows.length.toLocaleString()} stocks${rows.length > 400 ? " (showing 400)" : ""}`;
    const head = "<thead><tr>" + COLS.map(([k, t, a]) => `<th class="${a || ""}" data-k="${k}">${t}${key === k ? (sd < 0 ? " ▾" : " ▴") : ""}</th>`).join("") + "</tr></thead>";
    const body = rows.slice(0, 400).map((d) => `<tr>
      <td class="l"><a class="sym" href="${quote(d.s)}" target="_blank" rel="noopener">${esc(d.s)}</a></td>
      <td class="l name" title="${esc(d.n)}">${esc(d.n)}</td><td class="l">${esc(d.sec)}</td>
      <td>${fmt(d.p, 2)}</td><td class="${cls(d.r1d)}">${sgn(d.r1d)}</td><td class="${cls(d.r1w)}">${sgn(d.r1w)}</td>
      <td class="${cls(d.z)}">${fmt(d.z, 1)}</td><td>${fmt(d.rv, 1, "×")}</td><td class="${cls(d.gap)}">${sgn(d.gap)}</td>
      <td>${fmt(d.atr, 1, "×")}</td><td>${sgn(d.fromHi)}</td><td>${cap(d.mc)}</td><td><b>${fmt(d.u, 2)}</b></td>
      <td class="l why">${esc(why(d)) || "–"}</td></tr>`).join("");
    const tbl = $("#u-table");
    tbl.innerHTML = head + "<tbody>" + body + "</tbody>";
    tbl.querySelectorAll("th").forEach((th) => th.addEventListener("click", () => {
      const k = th.dataset.k;
      state.sort = { key: k, dir: state.sort.key === k ? -state.sort.dir : (["s", "n", "sec"].includes(k) ? 1 : -1) };
      renderTable();
    }));
  }

  // ---------- QQQ risk ----------
  const REGIME_COLOR = { "risk-on": "var(--up)", neutral: "#c5cad3", caution: "var(--accent)", "risk-off": "var(--down)" };
  function renderRisk() {
    const r = state.risk;
    if (!r) { $("#r-gauge").textContent = "Risk data not published yet."; return; }
    const gauge = (title, sub, c, color) => !c ? "" : `<div class="gauge" style="border-top:3px solid ${color}"><div style="color:var(--muted)">${title}</div>
      <div class="big" style="color:${REGIME_COLOR[c.regime] || "inherit"}">${c.score > 0 ? "+" : ""}${fmt(c.score, 2)}</div>
      <div class="regime" style="color:${REGIME_COLOR[c.regime] || "inherit"}">${esc(c.regime)}</div>
      <div style="color:var(--muted);margin-top:6px">${sub}<br>As of ${esc(r.asOf)} · ${Math.round(c.coverage * 100)}% of weight has data</div></div>`;
    const nAll = r.indicators.length, nFwd = r.indicators.filter((i) => i.forward).length;
    $("#r-gauge").innerHTML = gauge("Risk composite (−1 bearish … +1 benign)", `All ${nAll} indicators, incl. trend and valuation`, r.composite, "#f2c94c") +
      gauge("Forward-looking blend", `${nFwd} positioning, flow, sentiment, options and cross-asset signals`, r.forward, "#22d3ee");
    const cal = r.calendar;
    $("#r-cal").innerHTML = "<h3>Upcoming events</h3>" + (cal ? `<div><b>Options expirations</b>: ${cal.opex.map((o) => esc(o.date) + (o.quarterly ? " (quarterly)" : "")).join(", ")}</div>
      <div style="margin-top:6px"><b>Mega-cap earnings</b></div>` + (cal.earnings.length ? "<ul>" + cal.earnings.map((e) => `<li>${esc(e.symbol)} ${esc(e.date)}</li>`).join("") + "</ul>" : "<div class='fine'>Unavailable</div>") : "<div class='fine'>Unavailable</div>");
    renderAlt();
    renderBlendTest();
    $("#r-cats").innerHTML = r.categories.map((k) => {
      const v = k.score;
      const bar = v == null ? "" : `<i style="left:${v < 0 ? 50 + v * 50 : 50}%;width:${Math.abs(v) * 50}%;background:${v < 0 ? "var(--down)" : "var(--up)"}"></i>`;
      return `<div class="cat"><div style="display:flex;justify-content:space-between"><span>${esc(k.label)}</span><span>${v == null ? "–" : (v > 0 ? "+" : "") + v.toFixed(2)}</span></div><div class="bar">${bar}<i style="left:50%;width:1px;background:#555"></i></div></div>`;
    }).join("");
    renderHistory();
    const k = r.krinsky;
    $("#r-krinsky").innerHTML = k ? `<h3>Krinsky signal</h3>
      <div><span class="chip ${k.windowOpen ? "bearish" : "neutral"}">${k.windowOpen ? "Window open" : "No window"}</span>
      ${k.lastSignal ? "last signal " + esc(k.lastSignal) + (k.windowOpen ? ", open until " + esc(k.windowEnds) : "") : ""}</div>
      <div style="margin-top:6px">${esc(k.referenceSymbol)} ${fmt(k.referenceClose, 2)} is ${sgn(k.pctAboveReference)} vs the $${esc(k.referenceLevel)} reference level.</div>
      <div class="fine" style="margin-top:6px">${esc(k.definition)} Since ${esc(k.stats.since)}: ${k.stats.signals} signals; avg 30-day max drawdown afterwards ${fmt(k.stats.avgMaxDrawdown30d)}% vs ${fmt(k.stats.baselineAvgMaxDrawdown30d)}% on all days.</div>` : "<h3>Krinsky signal</h3>Unavailable";
    const b = r.burryPosture || {};
    $("#r-burry").innerHTML = `<h3>Burry posture</h3><div><b>${esc(b.stance || "not entered")}</b></div>
      ${b.ndxPuts ? `<div>NDX puts: ${esc(b.ndxPuts)}</div>` : ""}
      ${b.keptPuts && b.keptPuts.length ? `<div>Kept puts: ${b.keptPuts.map(esc).join(", ")}</div>` : ""}
      <div class="fine">As of ${esc(b.asOf || "–")}${b.verified === false ? " · unverified" : ""}</div>`;
    const note = r.notes && r.notes.latest;
    $("#r-note").innerHTML = "<h3>Daily note</h3>" + (note ? `<div class="fine">${esc(note.date)}</div><pre id="note-body">Loading…</pre>` : "<div class='fine'>No commentary yet.</div>");
    if (note) fetch("data/" + note.path).then((x) => x.text()).then((t) => { $("#note-body").textContent = t; }).catch(() => {});
    const catSel = $("#t-cat");
    if (catSel.options.length === 1) {
      r.categories.forEach((c) => catSel.insertAdjacentHTML("beforeend", `<option value="${esc(c.id)}">${esc(c.label)}</option>`));
      ["#t-blend", "#t-cat", "#t-state", "#t-search"].forEach((id) => $(id).addEventListener("input", renderRiskTable));
    }
    renderRiskTable();
    $("#r-disclaimer").textContent = r.disclaimer || "";
  }

  function renderRiskTable() {
    const r = state.risk;
    if (!r) return;
    const blend = $("#t-blend").value, cat = $("#t-cat").value, st = $("#t-state").value;
    const q = $("#t-search").value.trim().toLowerCase();
    const catLabel = (id) => r.categories.find((c) => c.id === id)?.label || id;
    const list = r.indicators.filter((i) =>
      (!blend || (blend === "forward" ? i.forward : !i.forward)) &&
      (!cat || i.category === cat) &&
      (!st || i.state === st) &&
      (!q || [i.label, i.note, i.source, catLabel(i.category)].join(" ").toLowerCase().includes(q)));
    const scored = list.filter((i) => i.score != null);
    const w = d3.sum(scored, (i) => i.weight);
    const avg = w ? d3.sum(scored, (i) => i.weight * i.score) / w : null;
    $("#t-count").textContent = `${list.length} of ${r.indicators.length} indicators` +
      (avg == null ? "" : ` · weighted score of these: ${avg > 0 ? "+" : ""}${avg.toFixed(2)}`);
    const rows = list.map((i) => `<tr>
      <td class="l">${esc(catLabel(i.category))}</td>
      <td class="l">${esc(i.label)}${i.forward ? ' <span class="chip" style="background:rgba(34,211,238,.15);color:#67e8f9" title="Part of the forward-looking blend">fwd</span>' : ""}</td><td><span class="chip ${i.state}">${i.state}</span></td>
      <td>${i.value == null ? "–" : typeof i.value === "boolean" ? (i.value ? "yes" : "no") : esc(i.value)}</td>
      <td>${fmt(i.weight, 2)}</td><td class="note">${esc(i.note || "")}</td><td class="l" style="color:var(--muted)">${esc(i.source || "")}</td></tr>`).join("");
    $("#r-table").innerHTML = `<thead><tr><th class="l">Category</th><th class="l">Indicator</th><th>State</th><th>Value</th><th>Weight</th><th class="l">Reading</th><th class="l">Source</th></tr></thead><tbody>${rows || '<tr><td class="l" colspan="7">No indicators match these filters.</td></tr>'}</tbody>`;
  }

  function renderHistory(extra = 0) {
    const h = state.hist;
    const el = $("#r-hist");
    if (!h || !h.rows.length) { el.textContent = ""; return; }
    const qrows = ((state.qqq && state.qqq.rows) || []).filter((q) => q.close != null);
    const qmap = new Map(qrows.map((q) => [q.date, q.close]));
    const smap = new Map(qrows.filter((q) => q.sma200 != null).map((q) => [q.date, q.sma200]));
    const vmap = new Map(qrows.filter((q) => q.vwap != null).map((q) => [q.date, q.vwap]));
    const vwN = (state.qqq && state.qqq.vwapWindow) || 20;
    let pts = h.rows.filter((x) => x.composite != null).map((x) => ({
      d: new Date(x.date + "T12:00:00"), date: x.date, c: x.composite, f: x.forward, q: qmap.get(x.date), ma: smap.get(x.date), vw: vmap.get(x.date) }));
    // QQQ trend score: how far QQQ is above/below its own 200-day average, on the blends' -1..+1 scale
    // (+20% above = +1, 20% below = -1, capped). Uses only past prices, so it doesn't depend on the chart
    // window or on later data, and it has no built-in uptrend. Distance = how far apart that line and a blend are.
    const qs = pts.filter((p) => p.q != null);
    const qmin = d3.min(qs, (p) => Math.min(p.q, p.vw ?? p.q)), qmax = d3.max(qs, (p) => Math.max(p.q, p.vw ?? p.q));
    const TREND_FULL = 0.20;
    pts = pts.map((p) => {
      const dev = p.q != null && p.ma ? p.q / p.ma - 1 : null;
      const qn = dev != null ? Math.max(-1, Math.min(1, dev / TREND_FULL)) : null;
      return { ...p, dev, qn, gc: qn != null ? Math.abs(qn - p.c) : null, gf: qn != null && p.f != null ? Math.abs(qn - p.f) : null };
    });
    const hidden = state.histHidden || (state.histHidden = new Set(["gf"]));
    const gapOn = !hidden.has("gc") || !hidden.has("gf");
    const W = el.clientWidth - 12 || 600, m = { l: 34, r: 48, t: 8, b: 18 };
    const mainH = 170 + extra, gapH = gapOn ? 96 : 0, H = m.t + mainH + gapH + m.b;
    const x = d3.scaleTime(d3.extent(pts, (p) => p.d), [m.l, W - m.r]);
    const y = d3.scaleLinear([-1, 1], [m.t + mainH - 4, m.t]);
    const yq = d3.scaleLinear([qmin, qmax], [m.t + mainH - 4, m.t]);
    const svg = d3.create("svg").attr("width", W).attr("height", H);
    svg.append("g").attr("transform", `translate(0,${H - m.b})`).call(d3.axisBottom(x).ticks(W / 90).tickSizeOuter(0)).attr("color", "#666");
    svg.append("g").attr("transform", `translate(${m.l},0)`).call(d3.axisLeft(y).ticks(4)).attr("color", "#666");
    svg.append("g").attr("transform", `translate(${W - m.r},0)`).call(d3.axisRight(yq).ticks(4).tickFormat((v) => "$" + Math.round(v))).attr("color", "#9ca3af");
    svg.append("line").attr("x1", m.l).attr("x2", W - m.r).attr("y1", y(0)).attr("y2", y(0)).attr("stroke", "#444");
    const line = (k, sc) => d3.line().defined((p) => p[k] != null).x((p) => x(p.d)).y((p) => sc(p[k]));
    if (!hidden.has("ma")) svg.append("path").datum(pts.filter((p) => p.ma != null && p.ma >= qmin && p.ma <= qmax)).attr("fill", "none").attr("stroke", "#fb923c").attr("stroke-width", 1.4).attr("d", line("ma", yq));
    if (!hidden.has("vw")) svg.append("path").datum(pts.filter((p) => p.vw != null)).attr("fill", "none").attr("stroke", "#60a5fa").attr("stroke-width", 1.4).attr("d", line("vw", yq));
    if (!hidden.has("q")) svg.append("path").datum(qs).attr("fill", "none").attr("stroke", "#d1d5db").attr("stroke-width", 1.3).attr("stroke-dasharray", "4 2").attr("d", line("q", yq));
    if (!hidden.has("c")) svg.append("path").datum(pts).attr("fill", "none").attr("stroke", "#f2c94c").attr("stroke-width", 1.5).attr("d", line("c", y));
    if (!hidden.has("f")) svg.append("path").datum(pts).attr("fill", "none").attr("stroke", "#22d3ee").attr("stroke-width", 1.5).attr("d", line("f", y));
    if (!hidden.has("t")) svg.append("path").datum(pts).attr("fill", "none").attr("stroke", "#86efac").attr("stroke-width", 1.6).attr("d", line("qn", y));
    // Gap panel under the main chart.
    if (gapOn) {
      const top = m.t + mainH + 10, bot = H - m.b;
      const vals = pts.flatMap((p) => [hidden.has("gc") ? null : p.gc, hidden.has("gf") ? null : p.gf]).filter((v) => v != null);
      const yg = d3.scaleLinear([0, Math.max(0.5, d3.max(vals) || 1)], [bot, top]).nice();
      svg.append("rect").attr("x", m.l).attr("width", W - m.l - m.r).attr("y", top).attr("height", bot - top).attr("fill", "rgba(255,255,255,.02)");
      svg.append("g").attr("transform", `translate(${m.l},0)`).call(d3.axisLeft(yg).ticks(3)).attr("color", "#666");
      svg.append("line").attr("x1", m.l).attr("x2", W - m.r).attr("y1", yg(0)).attr("y2", yg(0)).attr("stroke", "#555");
      svg.append("text").attr("x", m.l + 6).attr("y", top + 11).attr("fill", "#8a91a0").attr("font-size", 10).text("Distance between the green QQQ-vs-200-day line and the blend line (whichever is on top)");
      if (!hidden.has("gc")) svg.append("path").datum(pts).attr("fill", "none").attr("stroke", "#c084fc").attr("stroke-width", 1.4).attr("d", line("gc", yg));
      if (!hidden.has("gf")) svg.append("path").datum(pts).attr("fill", "none").attr("stroke", "#f472b6").attr("stroke-width", 1.4).attr("d", line("gf", yg));
    }
    const legend = document.createElement("div");
    legend.className = "hist-legend";
    legend.innerHTML = [["c", "Risk composite", "#f2c94c", ""], ["f", "Forward blend", "#22d3ee", ""], ["q", "QQQ (right axis)", "#d1d5db", "dash"],
      ["ma", "QQQ 200-day avg", "#fb923c", ""], ["vw", `QQQ ${vwN}-day VWAP`, "#60a5fa", ""], ["t", "QQQ vs its 200-day (−1…+1)", "#86efac", ""], ["gc", "Distance: QQQ vs composite", "#c084fc", ""], ["gf", "Distance: QQQ vs forward", "#f472b6", ""]]
      .map(([k, label, color, dash]) => `<button type="button" class="tog${hidden.has(k) ? " off" : ""}" data-k="${k}" aria-pressed="${!hidden.has(k)}" title="Click to ${hidden.has(k) ? "show" : "hide"}">
        <i class="sw ${dash}" style="${dash ? "" : "background:" + color}"></i>${label}</button>`).join("") +
      `<span class="fine">Click to show/hide · Green line = how far QQQ is above or below its own 200-day average (+20% = +1, −20% = −1). Distance = how far apart the green line and the blend line are. Both use only past data.</span>`;
    legend.querySelectorAll(".tog").forEach((b) => b.addEventListener("click", () => {
      const k = b.dataset.k;
      hidden.has(k) ? hidden.delete(k) : hidden.add(k);
      renderHistory();
    }));
    const cross = svg.append("line").attr("y1", m.t).attr("y2", H - m.b).attr("stroke", "#888").attr("visibility", "hidden");
    const bis = d3.bisector((p) => p.d).center;
    const signed = (v) => (v == null ? "–" : (v > 0 ? "+" : "") + v.toFixed(2));
    svg.append("rect").attr("x", m.l).attr("y", m.t).attr("width", W - m.l - m.r).attr("height", H - m.t - m.b).attr("fill", "transparent")
      .on("mousemove", (ev) => {
        const p = pts[bis(pts, x.invert(d3.pointer(ev)[0]))];
        cross.attr("x1", x(p.d)).attr("x2", x(p.d)).attr("visibility", "visible");
        const t = $("#tip");
        t.innerHTML = `<b>${p.date}</b>` +
          (hidden.has("c") ? "" : `<div class="row"><span><i class="sw" style="background:#f2c94c"></i>Risk composite</span><span>${signed(p.c)}</span></div>`) +
          (hidden.has("f") ? "" : `<div class="row"><span><i class="sw" style="background:#22d3ee"></i>Forward blend</span><span>${signed(p.f)}</span></div>`) +
          (hidden.has("q") ? "" : `<div class="row"><span><i class="sw dash"></i>QQQ</span><span>$${fmt(p.q, 2)}</span></div>`) +
          (p.dev == null ? "" : `<div class="row"><span><i class="sw" style="background:#86efac"></i>QQQ vs 200-day</span><span>${sgn(p.dev * 100)} → ${signed(p.qn)}</span></div>`) +
          (hidden.has("ma") || p.ma == null ? "" : `<div class="row"><span><i class="sw" style="background:#fb923c"></i>200-day avg</span><span>$${fmt(p.ma, 2)}${p.q ? ` (QQQ ${sgn((p.q / p.ma - 1) * 100)})` : ""}</span></div>`) +
          (hidden.has("vw") || p.vw == null ? "" : `<div class="row"><span><i class="sw" style="background:#60a5fa"></i>${vwN}-day VWAP</span><span>$${fmt(p.vw, 2)}${p.q ? ` (QQQ ${sgn((p.q / p.vw - 1) * 100)})` : ""}</span></div>`) +
          `<div class="row"><span><i class="sw" style="background:#c084fc"></i>Distance: QQQ vs composite</span><span><b>${fmt(p.gc, 2)}</b></span></div>` +
          `<div class="row"><span><i class="sw" style="background:#f472b6"></i>Distance: QQQ vs forward</span><span><b>${fmt(p.gf, 2)}</b></span></div>`;
        t.hidden = false;
        t.style.left = Math.min(ev.clientX + 14, window.innerWidth - t.offsetWidth - 8) + "px";
        t.style.top = ev.clientY + 14 + "px";
      })
      .on("mouseleave", () => { cross.attr("visibility", "hidden"); hideTip(); });
    el.replaceChildren(legend, svg.node());
    // Side by side with the gauges + category tiles: grow the chart to the left column's height, no empty gap.
    const left = document.querySelector(".risk-left");
    if (!extra && left && Math.abs(left.getBoundingClientRect().top - el.getBoundingClientRect().top) < 4) {
      const short = left.offsetHeight - el.offsetHeight;
      if (short > 4) renderHistory(short);
    }
  }

  // Fifths of the readings, named in words ("Q1" read like a calendar quarter).
  const FIFTH = ["lowest 20%", "20–40%", "middle 20%", "60–80%", "highest 20%"];
  // Positioning & alt-data cards: reading, 3-year sparkline, forward-return test by fifths of the readings.
  function renderAlt() {
    const alt = state.alt, r = state.risk;
    const el = $("#r-alt");
    if (!alt || !r) { el.innerHTML = "<div class='fine'>Alternative data not published yet.</div>"; return; }
    const byId = new Map(r.indicators.map((i) => [i.id, i]));
    el.innerHTML = Object.entries(alt.indicators).map(([id, a]) => {
      const i = byId.get(id) || {};
      const t = a.test;
      let tline = "Not enough history yet to test (recorded daily from now on).";
      if (t && t.enough) {
        const b = t.buckets;
        tline = `QQQ next 60 days: lowest 20% of readings ${sgn(b[0].avg60d)}, highest 20% ${sgn(b[4].avg60d)} (since ${t.since.slice(0, 4)}). Today: ${FIFTH[t.currentQuintile - 1]} of readings.`;
      }
      return `<div class="alt-card"><div class="hdr"><span class="ttl">${esc(a.label)}</span><span class="chip ${i.state || "unavailable"}">${esc(i.state || "unavailable")}</span></div>
        <div class="rd">${esc(i.note || "")}</div>
        <div class="row2"><div class="spark" data-id="${id}" style="flex:1"></div><div class="qbars" data-id="${id}"></div></div>
        <div class="tst">${tline}</div></div>`;
    }).join("");
    el.querySelectorAll(".spark").forEach((box) => {
      const a = alt.indicators[box.dataset.id];
      const pts = (a.series || []).map(([d, v]) => ({ d: new Date(d + "T12:00:00"), v })).filter((p) => p.v != null);
      const W = box.clientWidth || 220, H = 80;
      if (!pts.length) { box.innerHTML = "<div class='fine'>No history</div>"; return; }
      const x = d3.scaleTime(d3.extent(pts, (p) => p.d), [2, W - 2]);
      const y = d3.scaleLinear(d3.extent(pts, (p) => p.v), [H - 14, 4]).nice();
      const svg = d3.create("svg").attr("width", W).attr("height", H);
      if (y.domain()[0] < 0 && y.domain()[1] > 0) svg.append("line").attr("x1", 0).attr("x2", W).attr("y1", y(0)).attr("y2", y(0)).attr("stroke", "#444");
      svg.append("path").datum(pts).attr("fill", "none").attr("stroke", "#22d3ee").attr("stroke-width", 1.2).attr("d", d3.line().x((p) => x(p.d)).y((p) => y(p.v)));
      const last = pts[pts.length - 1];
      svg.append("circle").attr("cx", x(last.d)).attr("cy", y(last.v)).attr("r", 3).attr("fill", "#22d3ee");
      svg.append("text").attr("x", 2).attr("y", H - 2).attr("fill", "#666").attr("font-size", 9).text(pts[0].d.getFullYear());
      svg.append("text").attr("x", W - 2).attr("y", H - 2).attr("text-anchor", "end").attr("fill", "#666").attr("font-size", 9).text("now");
      svg.append("rect").attr("width", W).attr("height", H).attr("fill", "transparent")
        .on("mousemove", (ev) => {
          const p = pts[d3.bisector((q) => q.d).center(pts, x.invert(d3.pointer(ev)[0]))];
          const t = $("#tip"); t.innerHTML = `<b>${p.d.toISOString().slice(0, 10)}</b><div>${esc(a.label)}: ${fmt(p.v, 2)}</div>`;
          t.hidden = false; t.style.left = Math.min(ev.clientX + 14, window.innerWidth - t.offsetWidth - 8) + "px"; t.style.top = ev.clientY + 14 + "px";
        }).on("mouseleave", hideTip);
      box.replaceChildren(svg.node());
    });
    el.querySelectorAll(".qbars").forEach((box) => {
      const t = alt.indicators[box.dataset.id].test;
      if (!t || !t.enough) return;
      const W = 84, H = 80, vals = t.buckets.map((b) => b.avg60d || 0);
      const lim = Math.max(2, d3.max(vals.map(Math.abs)));
      const y = d3.scaleLinear([-lim, lim], [H - 14, 4]);
      const svg = d3.create("svg").attr("width", W).attr("height", H);
      svg.append("line").attr("x1", 0).attr("x2", W).attr("y1", y(0)).attr("y2", y(0)).attr("stroke", "#555");
      vals.forEach((v, k) => {
        svg.append("rect").attr("x", 4 + k * 16).attr("width", 12).attr("y", Math.min(y(v), y(0))).attr("height", Math.abs(y(v) - y(0)))
          .attr("fill", v >= 0 ? "#2fa65a" : "#e5484d").attr("stroke", k + 1 === t.currentQuintile ? "#fff" : "none").attr("stroke-width", 1.5)
          .append("title").text(`${FIFTH[k][0].toUpperCase() + FIFTH[k].slice(1)} of readings (${fmt(t.buckets[k].lo, 2)} to ${fmt(t.buckets[k].hi, 2)}): QQQ next 60d ${sgn(v)}, up ${t.buckets[k].up60d}% of the time`);
      });
      svg.append("text").attr("x", 4).attr("y", H - 2).attr("fill", "#666").attr("font-size", 9).text("low");
      svg.append("text").attr("x", W - 4).attr("y", H - 2).attr("text-anchor", "end").attr("fill", "#666").attr("font-size", 9).text("high");
      box.replaceChildren(svg.node());
    });
  }

  function renderBlendTest() {
    const b = state.alt && state.alt.blends;
    const el = $("#r-blendtest");
    if (!b) { el.innerHTML = ""; $("#r-blendnote").textContent = ""; return; }
    const rows = [["forward", "Forward blend"], ["composite", "Risk composite"]].filter(([k]) => b[k] && b[k].enough);
    if (!rows.length) { el.innerHTML = "<tbody><tr><td class='l'>Not enough history yet.</td></tr></tbody>"; return; }
    const today = { forward: state.risk?.forward?.score, composite: state.risk?.composite?.score };
    const signed = (v) => (v == null ? "–" : (v > 0 ? "+" : "") + Number(v).toFixed(2));
    el.innerHTML = `<thead><tr><th class="l">QQQ over the next 60 trading days, after days when the blend (−1 bearish … +1 benign) was in its…</th>${["Most bearish 20% of days", "20–40%", "Middle 20%", "60–80%", "Most benign 20% of days"].map((h) => `<th>${h}</th>`).join("")}<th>Rank correlation</th></tr></thead><tbody>` +
      rows.map(([k, label]) => { const t = b[k]; return `<tr><td class="l">${label} <span style="color:var(--muted)">(today ${signed(today[k])}; ${t.days} days since ${t.since})</span></td>` +
        t.buckets.map((x, i) => `<td class="${cls(x.avg60d)}"${i + 1 === t.currentQuintile ? ' style="outline:1px solid #f2c94c"' : ""}>${sgn(x.avg60d)} <span style="color:var(--muted)">(${x.up60d}% up)</span><div class="fine" style="color:var(--muted)">blend ${signed(x.lo)} to ${signed(x.hi)}</div></td>`).join("") +
        `<td>${fmt(t.spearman60d, 2)}</td></tr>`; }).join("") + `</tbody>`;
    $("#r-blendnote").textContent = "Each column is one fifth of all days, ranked by that day's blend reading (the range of readings is under each number); the cell is QQQ's average return over the following 60 trading days (about 3 months) and how often it was up. If a blend works, returns should rise from left to right and the rank correlation should be clearly positive. Outlined cell = today. Only ~3 years with overlapping windows, so treat this as a sanity check, not proof.";
  }

  // ---------- options & sentiment ----------
  function renderSentiment() {
    const pc = state.pc;
    if (!pc) { $("#s-chart").textContent = "Put/call history not published yet."; return; }
    const key = $("#s-series").value, yrs = +$("#s-range").value, showQ = $("#s-qqq").checked;
    let rows = pc.rows.map((r) => ({ d: new Date(r.date + "T00:00:00"), pc: r[key], vix: r.vix, qqq: r.qqq })).filter((r) => r.pc > 0);
    rows.forEach((r, i) => { const w = rows.slice(Math.max(0, i - 9), i + 1); r.avg = d3.mean(w, (x) => x.pc); });
    if (yrs) { const cut = new Date(rows[rows.length - 1].d); cut.setFullYear(cut.getFullYear() - yrs); rows = rows.filter((r) => r.d >= cut); }
    const all = pc.rows.map((r) => r[key]).filter((v) => v > 0);
    const sorted10 = []; // percentile bands from full-history 10-day averages
    for (let i = 9; i < all.length; i++) sorted10.push(d3.mean(all.slice(i - 9, i + 1)));
    sorted10.sort(d3.ascending);
    const p20 = d3.quantileSorted(sorted10, 0.2), p80 = d3.quantileSorted(sorted10, 0.8);

    const box = $("#s-chart");
    const W = box.clientWidth - 12, H = Math.max(320, Math.min(480, W * 0.42)), m = { l: 44, r: 44, t: 14, b: 26 };
    const x = d3.scaleTime(d3.extent(rows, (r) => r.d), [m.l, W - m.r]);
    const yP = d3.scaleLinear([d3.min(rows, (r) => r.pc) * 0.95, d3.max(rows, (r) => r.pc) * 1.02], [H - m.b, m.t]).nice();
    const yV = d3.scaleLinear([0, d3.max(rows, (r) => r.vix || 0) * 1.05], [H - m.b, m.t]).nice();
    const yQ = d3.scaleLinear(d3.extent(rows, (r) => r.qqq), [H - m.b, m.t]).nice();
    const svg = d3.create("svg").attr("width", W).attr("height", H);
    const band = (lo, hi, color) => svg.append("rect").attr("x", m.l).attr("width", W - m.l - m.r)
      .attr("y", yP(Math.min(hi, yP.domain()[1]))).attr("height", Math.max(0, yP(Math.max(lo, yP.domain()[0])) - yP(Math.min(hi, yP.domain()[1])))).attr("fill", color);
    band(p80, 99, "rgba(47,166,90,.10)");
    band(-1, p20, "rgba(229,72,77,.10)");
    svg.append("g").attr("transform", `translate(0,${H - m.b})`).call(d3.axisBottom(x).ticks(W / 90).tickSizeOuter(0)).attr("color", "#666");
    svg.append("g").attr("transform", `translate(${m.l},0)`).call(d3.axisLeft(yP).ticks(6)).attr("color", "#f2c94c");
    svg.append("g").attr("transform", `translate(${W - m.r},0)`).call(d3.axisRight(yV).ticks(6)).attr("color", "#60a5fa");
    const line = (f, y) => d3.line().defined((r) => f(r) != null).x((r) => x(r.d)).y((r) => y(f(r)));
    if (showQ) svg.append("path").datum(rows).attr("fill", "none").attr("stroke", "#9ca3af").attr("stroke-width", 1.2).attr("stroke-dasharray", "3 2").attr("d", line((r) => r.qqq, yQ));
    svg.append("path").datum(rows).attr("fill", "none").attr("stroke", "rgba(242,201,76,.25)").attr("d", line((r) => r.pc, yP));
    svg.append("path").datum(rows).attr("fill", "none").attr("stroke", "#60a5fa").attr("stroke-width", 1.3).attr("d", line((r) => r.vix, yV));
    svg.append("path").datum(rows).attr("fill", "none").attr("stroke", "#f2c94c").attr("stroke-width", 2).attr("d", line((r) => r.avg, yP));
    svg.append("text").attr("x", m.l + 6).attr("y", yP(p80) - 4).attr("fill", "#6fdc95").attr("font-size", 10).text(`Fear zone (top 20%, ≥ ${p80.toFixed(2)})`);
    svg.append("text").attr("x", m.l + 6).attr("y", yP(p20) + 12).attr("fill", "#ff8a8d").attr("font-size", 10).text(`Greed zone (bottom 20%, ≤ ${p20.toFixed(2)})`);
    const cross = svg.append("line").attr("y1", m.t).attr("y2", H - m.b).attr("stroke", "#888").attr("visibility", "hidden");
    const bis = d3.bisector((r) => r.d).center;
    svg.append("rect").attr("x", m.l).attr("y", m.t).attr("width", W - m.l - m.r).attr("height", H - m.t - m.b).attr("fill", "transparent")
      .on("mousemove", (ev) => {
        const r = rows[bis(rows, x.invert(d3.pointer(ev)[0]))];
        cross.attr("x1", x(r.d)).attr("x2", x(r.d)).attr("visibility", "visible");
        const t = $("#tip");
        t.innerHTML = `<b>${r.d.toISOString().slice(0, 10)}</b>
          <div class="row"><span><i class="sw" style="background:#f2c94c"></i>Put/call (10-day avg)</span><span>${fmt(r.avg, 2)}</span></div>
          <div class="row"><span><i class="sw" style="background:rgba(242,201,76,.4)"></i>Put/call (day)</span><span>${fmt(r.pc, 2)}</span></div>
          <div class="row"><span><i class="sw" style="background:#60a5fa"></i>VIX</span><span>${fmt(r.vix, 1)}</span></div>
          <div class="row"><span><i class="sw dash"></i>QQQ${showQ ? "" : " (line hidden)"}</span><span>$${fmt(r.qqq, 2)}</span></div>`;
        t.hidden = false;
        t.style.left = Math.min(ev.clientX + 14, window.innerWidth - t.offsetWidth - 8) + "px";
        t.style.top = ev.clientY + 14 + "px";
      })
      .on("mouseleave", () => { cross.attr("visibility", "hidden"); hideTip(); });
    box.replaceChildren(svg.node());
    $("#s-legend").innerHTML = `<i style="background:#f2c94c"></i>Put/call 10-day avg<i style="background:rgba(242,201,76,.35)"></i>daily<i style="background:#60a5fa"></i>VIX (right axis)${showQ ? '<i style="background:#9ca3af"></i>QQQ' : ""}`;

    const fs = pc.forwardStats, last = pc.rows[pc.rows.length - 1];
    $("#s-now").innerHTML = `<h3>Now (${esc(last.date)})</h3>
      <div>Equity put/call ${fmt(last.equity, 2)} · 10-day avg <b>${fmt(fs.current, 2)}</b> (${fmt(fs.currentPercentile, 0)}th percentile since 2019)</div>
      <div>Total ${fmt(last.total, 2)} · Index ${fmt(last.index, 2)} · VIX ${fmt(last.vix, 1)}</div>
      <div class="fine" style="margin-top:6px">High put/call = traders buying protection (fear). Historically that has been contrarian-bullish; very low readings (greed) are the classic warning.</div>`;
    const sn = state.sent && state.sent.rows.length ? state.sent.rows[state.sent.rows.length - 1] : null;
    const st = sn && sn.stocktwits, qo = sn && sn.qqqOptions;
    $("#s-crowd").innerHTML = `<h3>QQQ crowd (${sn ? esc(sn.date) : "–"})</h3>
      ${st ? `<div>Stocktwits: <b>${fmt(st.bullShare, 0)}% bullish</b> of ${st.tagged} tagged posts (${st.bullish} bull / ${st.bearish} bear, last ${fmt(st.windowHours, 0)}h of ${st.messages} posts)</div>` : "<div>Stocktwits: no reading</div>"}
      ${qo ? `<div>QQQ options put/call: ${fmt(qo.volumePC, 2)} by volume${qo.openInterestPC != null ? `, ${fmt(qo.openInterestPC, 2)} by open interest` : ""}</div>` : ""}
      <div class="fine" style="margin-top:6px">Recorded daily from Dec 2026 (no free history), so this becomes a chart over time. ${state.sent ? state.sent.rows.length : 0} day(s) so far.</div>`;
    renderCrowdChart();
    $("#s-stats").innerHTML = `<thead><tr><th class="l">10-day equity put/call</th><th>Range</th><th>Days</th><th>QQQ next 20d (avg)</th><th>% up</th><th>QQQ next 60d (avg)</th><th>% up</th></tr></thead><tbody>` +
      fs.buckets.map((b, i) => `<tr${fs.current >= b.range[0] && (i === 4 ? fs.current <= b.range[1] : fs.current < b.range[1]) ? ' class="today"' : ""}><td class="l">${esc(b.label)}</td><td>${fmt(b.range[0], 2)}–${fmt(b.range[1], 2)}</td><td>${b.days}</td>
        <td class="${cls(b.avg20d)}">${sgn(b.avg20d)}</td><td>${fmt(b.pctPositive20d, 0)}%</td><td class="${cls(b.avg60d)}">${sgn(b.avg60d)}</td><td>${fmt(b.pctPositive60d, 0)}%</td></tr>`).join("") + "</tbody>";
    $("#s-caveat").textContent = `${fs.basis}, since ${fs.since}. Highlighted row = today. ${fs.caveat}`;
  }

  // Stocktwits bull share (left, %) and QQQ options put/call (right), one point per recorded day.
  function renderCrowdChart() {
    const box = $("#s-crowd-chart");
    const rows = (state.sent ? state.sent.rows : []).map((r) => ({
      d: new Date(r.date + "T00:00:00"),
      bull: r.stocktwits ? r.stocktwits.bullShare : null,
      qpc: r.qqqOptions ? r.qqqOptions.volumePC : null,
    }));
    if (!rows.length) { box.textContent = "No crowd readings recorded yet."; return; }
    const W = box.clientWidth - 12, H = 220, m = { l: 44, r: 44, t: 24, b: 26 };
    let [d0, d1] = d3.extent(rows, (r) => r.d);
    if (+d0 === +d1) { d0 = d3.timeDay.offset(d0, -7); d1 = d3.timeDay.offset(d1, 7); }
    const x = d3.scaleTime([d0, d1], [m.l, W - m.r]);
    const yB = d3.scaleLinear([0, 100], [H - m.b, m.t]);
    const yQ = d3.scaleLinear([0, Math.max(2, d3.max(rows, (r) => r.qpc || 0) * 1.1)], [H - m.b, m.t]).nice();
    const svg = d3.create("svg").attr("width", W).attr("height", H);
    svg.append("line").attr("x1", m.l).attr("x2", W - m.r).attr("y1", yB(50)).attr("y2", yB(50)).attr("stroke", "#444").attr("stroke-dasharray", "3 3");
    svg.append("g").attr("transform", `translate(0,${H - m.b})`).call(d3.axisBottom(x).ticks(Math.min(8, W / 90)).tickSizeOuter(0)).attr("color", "#666");
    svg.append("g").attr("transform", `translate(${m.l},0)`).call(d3.axisLeft(yB).ticks(5).tickFormat((v) => v + "%")).attr("color", "#a78bfa");
    svg.append("g").attr("transform", `translate(${W - m.r},0)`).call(d3.axisRight(yQ).ticks(5)).attr("color", "#34d399");
    const series = [["bull", yB, "#a78bfa"], ["qpc", yQ, "#34d399"]];
    for (const [k, y, c] of series) {
      const pts = rows.filter((r) => r[k] != null);
      svg.append("path").datum(pts).attr("fill", "none").attr("stroke", c).attr("stroke-width", 1.8)
        .attr("d", d3.line().x((r) => x(r.d)).y((r) => y(r[k])));
      svg.append("g").selectAll("circle").data(pts).join("circle").attr("cx", (r) => x(r.d)).attr("cy", (r) => y(r[k])).attr("r", 3.5).attr("fill", c)
        .append("title").text((r) => `${r.d.toISOString().slice(0, 10)}: ${k === "bull" ? fmt(r.bull, 0) + "% bullish (Stocktwits)" : "QQQ put/call " + fmt(r.qpc, 2)}`);
    }
    svg.append("text").attr("x", m.l + 6).attr("y", 14).attr("fill", "#8a91a0").attr("font-size", 11)
      .text(`QQQ crowd, recorded daily since ${rows[0].d.toISOString().slice(0, 10)} (${rows.length} day${rows.length > 1 ? "s" : ""})`);
    svg.append("text").attr("x", W - m.r - 4).attr("y", 14).attr("text-anchor", "end").attr("font-size", 11)
      .html(`<tspan fill="#a78bfa">● Stocktwits % bullish (left)</tspan>  <tspan fill="#34d399">● QQQ options put/call (right)</tspan>`);
    box.replaceChildren(svg.node());
  }

  // ---------- my shorts ----------
  // No yellow: that's the Stocktwits blended line on the shorts charts.
  const POS_COLORS = ["#60a5fa", "#f472b6", "#a78bfa", "#fb923c", "#34d399", "#a3e635", "#22d3ee", "#e879f9"];
  function renderShorts() {
    const p = state.shorts;
    if (!p) { $("#p-cards").textContent = "No positions published yet."; return; }
    // Every short closed: summary cards over the Closed trades log, and the live sections (charts, exit plans, puts) hide.
    $("#p-open").hidden = !p.positions.length;
    if (!p.positions.length) { renderNoneOpen(p); renderClosed(p); return; }
    const color = {};
    p.positions.forEach((r, i) => (color[r.symbol] = POS_COLORS[i % POS_COLORS.length]));
    const pnlCls = (v) => (v == null ? "" : v > 0 ? "pos" : v < 0 ? "neg" : "");
    const tog = (sym) => `data-sym="${esc(sym)}" role="button" tabindex="0" aria-pressed="${!hiddenLines.has(sym)}" title="Click to show or hide this line on the chart"`;
    $("#p-cards").innerHTML = `<div class="card total toggle${hiddenLines.has("ALL") ? " off" : ""}" ${tog("ALL")}><div class="lbl">All shorts (${esc(p.weighting)})</div>
        <div class="num ${pnlCls(p.portfolio.pnlPct)}">${sgn(p.portfolio.pnlPct, 2)}</div>
        <div class="lbl">${p.portfolio.pnlPct > 0 ? "Above water" : "Under water"} since ${esc(p.positions[0]?.entryDate)}</div>
        ${p.options ? `<div class="lbl putline">Puts <b class="${pnlCls(p.options.pnlPct)}">${sgn(p.options.pnlPct, 1)}</b> ${showUsd() ? `${usd(p.options.pnlDollars)} on $${p.options.costDollars.toLocaleString()}` : ""}</div>` : ""}</div>` +
      p.positions.map((r) => `<div class="card toggle${hiddenLines.has(r.symbol) ? " off" : ""}" ${tog(r.symbol)} style="border-top:3px solid ${color[r.symbol]}"><div class="lbl"><b style="color:var(--text)">${esc(r.symbol)}</b> short</div>
        <div class="num ${pnlCls(r.pnlPct)}">${sgn(r.pnlPct, 2)}</div>
        <div class="lbl">$${fmt(r.entryPrice, 2)} → $${fmt(r.price, 2)}</div>
        ${r.option ? `<div class="lbl putline">$${fmt(r.option.strike, 0)} put <b class="${pnlCls(r.option.pnlPct)}">${sgn(r.option.pnlPct, 1)}</b></div>` : ""}</div>`).join("") +
      (() => {
        const bl = (p.sentiment && p.sentiment.blended) || [];
        const b = bl[bl.length - 1];
        return b ? `<div class="card toggle${hiddenLines.has("SENT") ? " off" : ""}" ${tog("SENT")} style="border-top:3px dashed #fde047"><div class="lbl"><b style="color:var(--text)">Stocktwits</b> line</div>
        <div class="num" style="color:#fde047">${fmt(b.share, 0)}%</div><div class="lbl">blended % bullish (${esc(b.date.slice(5))})</div></div>` : "";
      })();

    const toggleLine = (card) => {
      const sym = card.dataset.sym;
      if (hiddenLines.has(sym)) hiddenLines.delete(sym); else hiddenLines.add(sym);
      const off = hiddenLines.has(sym);
      card.classList.toggle("off", off);
      card.setAttribute("aria-pressed", String(!off));
      $("#p-chart").querySelectorAll(`[data-sym="${CSS.escape(sym)}"]`).forEach((n) => n.setAttribute("display", off ? "none" : "inline"));
    };
    $("#p-cards").onclick = (ev) => { const c = ev.target.closest(".card.toggle"); if (c) toggleLine(c); };
    $("#p-cards").onkeydown = (ev) => {
      const c = ev.target.closest(".card.toggle");
      if (c && (ev.key === "Enter" || ev.key === " ")) { ev.preventDefault(); toggleLine(c); }
    };

    // Above/below-water chart: hourly P&L, x = bar index so nights and weekends don't leave gaps.
    const box = $("#p-chart");
    const times = p.portfolio.series.map((d) => d.t);
    const idx = new Map(times.map((t, i) => [t, i]));
    const W = box.clientWidth - 12, H = Math.max(300, Math.min(440, W * 0.38)), m = { l: 48, r: 70, t: 16, b: 28 };
    const allVals = [...p.portfolio.series.map((d) => d.pnl), ...Object.values(p.series).flat().map((d) => d.pnl)];
    const lim = Math.max(1, d3.max(allVals.map(Math.abs)) * 1.1);
    const x = d3.scaleLinear([0, Math.max(1, times.length - 1)], [m.l, W - m.r]);
    const y = d3.scaleLinear([-lim, lim], [H - m.b, m.t]).nice();
    const svg = d3.create("svg").attr("width", W).attr("height", H);
    svg.append("rect").attr("x", m.l).attr("width", W - m.l - m.r).attr("y", m.t).attr("height", y(0) - m.t).attr("fill", "rgba(47,166,90,.07)");
    svg.append("rect").attr("x", m.l).attr("width", W - m.l - m.r).attr("y", y(0)).attr("height", H - m.b - y(0)).attr("fill", "rgba(229,72,77,.07)");
    svg.append("text").attr("x", m.l + 6).attr("y", m.t + 12).attr("fill", "#6fdc95").attr("font-size", 11).text("Above water (short is profitable)");
    svg.append("text").attr("x", m.l + 6).attr("y", H - m.b - 6).attr("fill", "#ff8a8d").attr("font-size", 11).text("Under water (price above entry)");
    const dayStarts = times.map((t, i) => [t, i]).filter(([t, i]) => i === 0 || t.slice(0, 10) !== times[i - 1].slice(0, 10));
    svg.append("g").attr("transform", `translate(0,${H - m.b})`)
      .call(d3.axisBottom(x).tickValues(dayStarts.map(([, i]) => i)).tickFormat((i) => { const t = times[i]; return i === 0 ? "Entry " + t.slice(5, 10) : t.slice(5, 10); }).tickSizeOuter(0)).attr("color", "#666");
    svg.append("g").attr("transform", `translate(${m.l},0)`).call(d3.axisLeft(y).ticks(6).tickFormat((v) => (v > 0 ? "+" : "") + v + "%")).attr("color", "#888");
    svg.append("line").attr("x1", m.l).attr("x2", W - m.r).attr("y1", y(0)).attr("y2", y(0)).attr("stroke", "#888");
    const line = d3.line().x((d) => x(idx.get(d.t))).y((d) => y(d.pnl));
    for (const [sym, pts] of Object.entries(p.series)) {
      const ok = pts.filter((d) => idx.has(d.t));
      const hide = hiddenLines.has(sym) ? "none" : null;
      svg.append("path").datum(ok).attr("data-sym", sym).attr("display", hide).attr("fill", "none").attr("stroke", color[sym]).attr("stroke-width", 1.4).attr("opacity", 0.85).attr("d", line);
      const last = ok[ok.length - 1];
      if (last) svg.append("text").attr("data-sym", sym).attr("display", hide).attr("x", x(idx.get(last.t)) + 4).attr("y", y(last.pnl) + 4).attr("fill", color[sym]).attr("font-size", 11).text(sym);
    }
    const area = d3.area().x((d) => x(idx.get(d.t))).y0(y(0)).y1((d) => y(d.pnl));
    const hideAll = hiddenLines.has("ALL") ? "none" : null;
    svg.append("path").datum(p.portfolio.series).attr("data-sym", "ALL").attr("display", hideAll).attr("fill", "rgba(255,255,255,.08)").attr("d", area);
    svg.append("path").datum(p.portfolio.series).attr("data-sym", "ALL").attr("display", hideAll).attr("fill", "none").attr("stroke", "#fff").attr("stroke-width", 2.6).attr("d", line);
    // Blended Stocktwits % bullish on the right axis, one point at each day's last bar.
    const SENT = "#fde047";
    const yS = d3.scaleLinear([0, 100], [H - m.b, m.t]);
    const blendBy = new Map(((p.sentiment && p.sentiment.blended) || []).map((b) => [b.date, b]));
    const sentPts = dayStarts.map(([t], k) => {
      const endIdx = k + 1 < dayStarts.length ? dayStarts[k + 1][1] - 1 : times.length - 1;
      const b = blendBy.get(t.slice(0, 10));
      return b ? { i: endIdx, v: b.share, n: b.tickers } : null;
    }).filter(Boolean);
const hideS = hiddenLines.has("SENT") ? "none" : null;
    svg.append("g").attr("data-sym", "SENT").attr("display", hideS).attr("transform", `translate(${W - m.r + 34},0)`).call(d3.axisRight(yS).ticks(5).tickFormat((v) => v + "%")).attr("color", SENT);
    if (sentPts.length) {
      svg.append("path").datum(sentPts).attr("data-sym", "SENT").attr("display", hideS).attr("fill", "none").attr("stroke", SENT).attr("stroke-width", 1.6).attr("stroke-dasharray", "5 3")
        .attr("d", d3.line().x((d) => x(d.i)).y((d) => y0s(d.v)));
      svg.append("g").attr("data-sym", "SENT").attr("display", hideS).selectAll("circle").data(sentPts).join("circle").attr("cx", (d) => x(d.i)).attr("cy", (d) => y0s(d.v)).attr("r", 3.5).attr("fill", SENT);
    }
    function y0s(v) { return yS(v); }
    svg.append("text").attr("data-sym", "SENT").attr("display", hideS).attr("x", W - m.r - 4).attr("y", m.t + 12).attr("text-anchor", "end").attr("fill", SENT).attr("font-size", 11).text("- - Stocktwits blended % bullish (right axis)");
    const lp = p.portfolio.series[p.portfolio.series.length - 1];
    svg.append("text").attr("data-sym", "ALL").attr("display", hideAll).attr("x", x(times.length - 1) + 4).attr("y", y(lp.pnl) - 8).attr("fill", "#fff").attr("font-size", 11).attr("font-weight", 700).text("All");
    const cross = svg.append("line").attr("y1", m.t).attr("y2", H - m.b).attr("stroke", "#888").attr("visibility", "hidden");
    svg.append("rect").attr("x", m.l).attr("y", m.t).attr("width", W - m.l - m.r).attr("height", H - m.t - m.b).attr("fill", "transparent")
      .on("mousemove", (ev) => {
        const i = Math.max(0, Math.min(times.length - 1, Math.round(x.invert(d3.pointer(ev)[0]))));
        const t = times[i];
        cross.attr("x1", x(i)).attr("x2", x(i)).attr("visibility", "visible");
        const val = (sym) => { const pts = p.series[sym].filter((d) => d.t <= t); return pts.length ? pts[pts.length - 1].pnl : null; };
        const tip = $("#tip");
        tip.innerHTML = `<b>${t.replace("T", " ")} ET</b>
          ${hiddenLines.has("ALL") ? "" : `<div class="row"><span><i class="sw" style="background:#fff"></i>All shorts</span><span class="${pnlCls(p.portfolio.series[i].pnl)}">${sgn(p.portfolio.series[i].pnl, 2)}</span></div>`}` +
          p.positions.filter((r) => !hiddenLines.has(r.symbol)).map((r) => { const v = val(r.symbol); return `<div class="row"><span><i class="sw" style="background:${color[r.symbol]}"></i>${esc(r.symbol)}</span><span class="${pnlCls(v)}">${sgn(v, 2)}</span></div>`; }).join("") +
          (blendBy.get(t.slice(0, 10)) && !hiddenLines.has("SENT") ? `<div class="row"><span><i class="sw" style="background:${SENT}"></i>Stocktwits blended (day)</span><span>${fmt(blendBy.get(t.slice(0, 10)).share, 0)}% bullish</span></div>` : "");
        tip.hidden = false;
        tip.style.left = Math.min(ev.clientX + 14, window.innerWidth - tip.offsetWidth - 8) + "px";
        tip.style.top = ev.clientY + 14 + "px";
      })
      .on("mouseleave", () => { cross.attr("visibility", "hidden"); hideTip(); });
    box.replaceChildren(svg.node());
    renderExitPlans(p, color);
    renderShortSentiment(p, color);
    renderPutsTable(p);
    renderClosed(p);

    $("#p-table").innerHTML = `<thead><tr><th class="l">Symbol</th><th>Entry</th><th>Price</th><th>Today</th><th>P&amp;L</th><th>Volume vs 50d</th>
      <th>Short % float</th><th>Days to cover</th><th>Stocktwits bullish</th><th>Analyst target</th><th>52-week range</th><th>P/E</th></tr></thead><tbody>` +
      p.positions.map((r) => `<tr><td class="l"><i class="sw" style="background:${color[r.symbol]}"></i><a class="sym" href="${quote(r.symbol)}" target="_blank" rel="noopener">${esc(r.symbol)}</a> <span style="color:var(--muted)">${esc(r.name || "")}</span></td>
        <td>$${fmt(r.entryPrice, 2)}${r.entryIsClose ? "*" : ""}</td><td>$${fmt(r.price, 2)}</td>
        <td class="${cls(-r.dayPct)}">${sgn(r.dayPct, 2)}</td><td class="${pnlCls(r.pnlPct)}"><b>${sgn(r.pnlPct, 2)}</b></td>
        <td>${fmt(r.relVolume, 2, "×")}</td><td>${fmt(r.shortPctFloat, 2, "%")}</td><td>${fmt(r.daysToCover, 1)}</td>
        <td>${r.stocktwits && r.stocktwits.bullShare != null ? fmt(r.stocktwits.bullShare, 0) + "% <span style='color:var(--muted)'>(" + r.stocktwits.bullish + "/" + r.stocktwits.bearish + ")</span>" : "–"}</td>
        <td>${r.targetMeanPrice ? "$" + fmt(r.targetMeanPrice, 0) + ` <span class="${cls(r.targetMeanPrice - r.price)}">(${sgn((r.targetMeanPrice / r.price - 1) * 100, 0)})</span>` : "–"}</td>
        <td>$${fmt(r.fiftyTwoWeekLow, 0)}–$${fmt(r.fiftyTwoWeekHigh, 0)}</td><td>${fmt(r.trailingPE, 1)}</td></tr>`).join("") + "</tbody>";

  }


  // Formatting for the Your puts table.
  const ivp = (x) => (x == null ? "–" : fmt(x * 100, 1) + "%");
  const usd = (v) => (v == null ? "–" : (v < 0 ? "−" : "+") + "$" + Math.abs(Math.round(v)).toLocaleString());
  // Dollar P&L only means something with your real contract counts (local private file). The public page,
  // which has no sizes, shows percentages only: P&L in %, time decay and IV sensitivity as % of the put's value.
  const showUsd = () => !!(state.shorts && state.shorts.private);
  const ofValue = (x, o) => (x == null || !o.value ? null : x / (100 * (o.contracts || 1)) / o.value * 100);
  const decayTxt = (o) => (o.thetaPerDay == null ? "–" : showUsd() ? "−$" + fmt(-o.thetaPerDay, 2) : "−" + fmt(-ofValue(o.thetaPerDay, o), 2) + "%");
  const vegaTxt = (o) => (o.vegaPerPoint == null ? "–" : showUsd() ? "$" + fmt(o.vegaPerPoint, 0) : fmt(ofValue(o.vegaPerPoint, o), 1) + "%");
  const openChecks = new Set(); // exit cards whose Checks dropdown is open (survives re-renders)
  const hiddenLines = new Set(); // P&L chart lines toggled off from the cards above it ("ALL" = the all-shorts line)
  function renderNoneOpen(p) {
    const list = p.closed || []; // newest exit first
    const done = list.filter((t) => t.pnlPct != null);
    const n = (r) => done.filter((t) => t.result === r).length;
    const avg = done.length ? d3.mean(done, (t) => t.pnlPct) : null;
    const cls = (v) => (v == null ? "" : v > 0 ? "pos" : v < 0 ? "neg" : "");
    $("#p-cards").innerHTML = `<div class="card total"><div class="lbl">Open shorts</div><div class="num">None</div>
        <div class="lbl">${list.length ? `All closed · last exit <span style="white-space:nowrap">${esc(list[0].exitDate)}</span>` : "Nothing tracked yet"}</div></div>` +
      (done.length ? `<div class="card"><div class="lbl">Closed trades</div><div class="num">${list.length}</div>
        <div class="lbl">${n("win")} won · ${n("loss")} lost</div></div>
        <div class="card"><div class="lbl">Average short P&amp;L</div><div class="num ${cls(avg)}">${sgn(avg, 2)}</div>
        <div class="lbl">per trade, equal weight</div></div>` : "");
  }

  function renderClosed(p) {
    const list = p.closed || [];
    $("#p-closed-sec").hidden = !list.length;
    if (!list.length) return;
    const cls = (v) => (v == null ? "" : v > 0 ? "pos" : v < 0 ? "neg" : "");
    $("#p-closed").innerHTML = `<thead><tr><th class="l">Trade</th><th>Result</th><th>Entry</th><th>Exit</th><th>Short P&amp;L</th><th>Days held</th><th class="l">Put</th><th class="l">Note</th></tr></thead><tbody>` +
      list.map((t) => { const o = t.option; return `<tr><td class="l"><b>${esc(t.symbol)}</b> <span class="muted">${esc(t.name || "")}</span></td>
        <td>${t.result === "win" ? '<span class="pos">✅ Win</span>' : t.result === "loss" ? '<span class="neg">Loss</span>' : "–"}</td>
        <td>$${fmt(t.entryPrice, 2)} <span class="muted">${esc(t.entryDate)}</span></td><td>$${fmt(t.exitPrice, 2)} <span class="muted">${esc(t.exitDate)}</span></td>
        <td class="${cls(t.pnlPct)}"><b>${sgn(t.pnlPct, 2)}</b></td><td>${t.daysHeld ?? "–"}</td>
        <td class="l">${o ? `$${fmt(o.strike, 0)} ${esc(o.type || "put")} <span class="muted">${esc(o.expiry || "")}</span>${o.exitPremium ? ` sold at $${fmt(o.exitPremium, 2)}` : ""}` : "–"}</td>
        <td class="l">${esc(t.note || "")}</td></tr>`; }).join("") + "</tbody>";
  }

  function renderPutsTable(p) {
    const legs = p.positions.filter((r) => r.option);
    const el = $("#p-puts");
    if (!legs.length) { el.innerHTML = ""; $("#p-puts-sec").hidden = true; return; }
    $("#p-puts-sec").hidden = false;
    el.innerHTML = `<thead><tr><th class="l">Put</th><th>Days left</th><th>Paid</th><th>Now (bid / ask)</th><th>P&amp;L</th>${showUsd() ? "<th>$ P&amp;L</th>" : ""}
      <th>IV now (bought)</th><th>Delta</th><th>Decay / day</th><th>Per IV point</th><th>Breakeven</th><th>Chance ITM</th><th>At your stop</th><th>Spread</th></tr></thead><tbody>` +
      legs.map((r) => { const o = r.option; return `<tr><td class="l"><b>${esc(r.symbol)}</b> $${fmt(o.strike, 0)} put <span class="muted">${esc(o.expiry)}</span></td>
        <td>${o.daysLeft}</td><td>$${fmt(o.premium, 2)}${o.premiumSource === "your fill" ? "" : `<span title="Estimated from the contract's closing trade on the purchase day">*</span>`}</td>
        <td>$${fmt(o.value, 2)} <span class="muted">(${fmt(o.bid, 2)} / ${fmt(o.ask, 2)})</span></td>
        <td class="${cls(o.pnlPct)}"><b>${sgn(o.pnlPct, 1)}</b></td>${showUsd() ? `<td class="${cls(o.pnlDollars)}">${usd(o.pnlDollars)}</td>` : ""}
        <td>${ivp(o.iv)} <span class="muted">(${ivp(o.ivAtPurchase)})</span></td><td>${fmt(o.delta, 2)}</td>
        <td>${decayTxt(o)}</td><td>${vegaTxt(o)}</td>
        <td>$${fmt(o.breakeven, 2)}</td><td>${fmt(o.probItm, 0)}%</td>
        <td>${o.atStop == null ? "–" : "$" + fmt(o.atStop, 2) + ` <span class="${cls(o.atStop - o.premium)}">(${sgn((o.atStop / o.premium - 1) * 100, 0)})</span>`}</td>
        <td class="${o.spreadPct > 10 ? "neg" : ""}">${fmt(o.spreadPct, 0)}%</td></tr>`; }).join("") + "</tbody>";
  }

  // Exit-plan cards: status, key levels, price chart with entry/stop/50-day/200-day/52-week high, checklist.
  function renderExitPlans(p, color) {
    const el = $("#p-exit");
    const order = { "exit signal": 0, "take profit": 1, "target hit": 2, "under pressure": 3, holding: 4 };
    const rows = p.positions.filter((r) => r.exit).sort((a, b) => (order[a.exit.status] - order[b.exit.status]) ||
      ((b.exit.lossBudgetUsedPct || 0) - (a.exit.lossBudgetUsedPct || 0)) || (a.pnlPct - b.pnlPct));
    if (!rows.length) { el.innerHTML = "<div class='fine'>No exit-plan data yet.</div>"; return; }
    const icon = { ok: "✅", warn: "⚠️", fail: "⛔", info: "ℹ️", profit: "🎯", armed: "🔒" };
    const stCls = { holding: "holding", "under pressure": "pressure", "exit signal": "exit", "take profit": "profit", "target hit": "armed" };
    // Status describes the exit rules, not profit: a short can be losing money and still have no exit signal.
    const stLabel = { holding: "No exit signal", "under pressure": "Warning signs", "exit signal": "Exit signal", "take profit": "Take profit", "target hit": "Target hit · trailing" };
    el.innerHTML = rows.map((r) => {
      const e = r.exit, L = e.levels;
      const maxLoss = (L.stop / L.entry - 1) * 100;          // loss if stopped out, % of entry
      const lossNow = Math.max(0, -r.pnlPct);
      const used = maxLoss > 0 ? Math.min(100, (lossNow / maxLoss) * 100) : null;
      const budget = r.pnlPct >= 0
        ? `In profit ${sgn(r.pnlPct, 1)}. If stopped out at $${fmt(L.stop, 2)} the loss would be −${fmt(maxLoss, 1)}% from entry.`
        : `Losing ${fmt(lossNow, 1)}% of a planned maximum ${fmt(maxLoss, 1)}% (stop $${fmt(L.stop, 2)}): <b>${fmt(used, 0)}% of the loss budget used</b>.`;
      const pill = `<span class="st ${stCls[e.status]}" title="Status of the exit rules, not of profit">${stLabel[e.status] || esc(e.status)}</span>`;
      const sameTP = L.trail != null && Math.abs(L.trail - L.stop) < 0.005;
      const n = (k) => e.checks.filter((c) => c.status === k).length;
      const tally = [["fail", "⛔", "exit"], ["profit", "🎯", "take profit"], ["armed", "🔒", "armed"], ["warn", "⚠️", "warning"], ["ok", "✅", "fine"], ["info", "ℹ️", "info"]]
        .filter(([k]) => n(k)).map(([k, ic, word]) => `<span class="tally ${k}">${ic} ${n(k)} ${word}${n(k) > 1 && k === "warn" ? "s" : ""}</span>`).join("");
      return `<div class="exit-card" style="border-top:3px solid ${color[r.symbol]}">
        <div class="hdr"><span><b style="font-size:15px">${esc(r.symbol)}</b> short <span class="${r.pnlPct >= 0 ? "pos" : "neg"}">${sgn(r.pnlPct, 2)}</span>${r.option && r.option.pnlPct != null ? `<span class="hdr-put" title="Your put, measured from what you paid">$${fmt(r.option.strike, 0)} put <span class="${r.option.pnlPct >= 0 ? "pos" : "neg"}">${sgn(r.option.pnlPct, 1)}</span>${showUsd() && r.option.pnlDollars != null ? ` <span class="${r.option.pnlDollars >= 0 ? "pos" : "neg"}">${usd(r.option.pnlDollars)}</span>` : ""}</span>` : ""}</span>
          <span class="hdr-r">${pill}</span></div>
        <div class="budget">${budget}<div class="bar"><i style="width:${used ?? 0}%;background:${(used ?? 0) >= 75 ? "#e5484d" : (used ?? 0) >= 40 ? "#f2c94c" : "#2fa65a"}"></i></div></div>
        <div class="lv"><span>Price <b>$${fmt(L.last, 2)}</b></span><span>Entry <b>$${fmt(L.entry, 2)}</b></span>
          <span>${sameTP ? "Stop = take-profit" : "Stop"} <b style="color:${sameTP ? "#a7f3c0" : "#ff8a8d"}">$${fmt(L.stop, 2)}</b> (${sgn((L.stop / L.last - 1) * 100)} away)</span>
          ${L.target ? `<span>Target <b style="color:#6fdc95">$${fmt(L.target, 2)}</b> (${sgn((L.target / L.last - 1) * 100)} away)</span>` : ""}
          ${L.trail && !sameTP ? `<span>Trailing take-profit <b style="color:#a7f3c0">$${fmt(L.trail, 2)}</b> (${sgn((L.trail / L.last - 1) * 100)} away)</span>` : ""}
</div>
        <div class="exit-chart" data-sym="${esc(r.symbol)}"></div>
        <details class="checks-dd" data-sym="${esc(r.symbol)}"${openChecks.has(r.symbol) ? " open" : ""}>
          <summary><span class="dd-l">Checks (${e.checks.length})</span><span class="dd-r">${tally}</span></summary>
          <ul class="checks">${e.checks.map((c) => `<li><span>${icon[c.status] || ""}</span><span class="nm">${esc(c.name)}</span><span>${esc(c.detail)}</span></li>`).join("")}</ul>
        </details></div>`;
    }).join("");
    el.querySelectorAll(".checks-dd").forEach((d) => d.addEventListener("toggle", () => {
      d.open ? openChecks.add(d.dataset.sym) : openChecks.delete(d.dataset.sym);
    }));
    el.querySelectorAll(".exit-chart").forEach((box) => {
      const r = rows.find((x) => x.symbol === box.dataset.sym), e = r.exit, L = e.levels;
      const pts = e.chart.map(([d, c, m50, m200]) => ({ d: new Date(d + "T12:00:00"), date: d, c, m50, m200 }));
      const W = box.clientWidth || 340, H = 150, m = { l: 44, r: 60, t: 6, b: 18 };
      const sameTP = L.trail != null && Math.abs(L.trail - L.stop) < 0.005;
      const lvls = [[sameTP ? "Stop = TP" : "Stop", L.stop, sameTP ? "#a7f3c0" : "#ff8a8d", "5 3"], ["Entry", L.entry, "#60a5fa", "2 2"], ["52-wk high", L.high52, "#f2c94c", "1 3"], ["Target", L.target, "#6fdc95", "4 2"], ["Trail TP", sameTP ? null : L.trail, "#a7f3c0", ""]];
      const vals = pts.flatMap((p0) => [p0.c, p0.m50, p0.m200]).concat(lvls.map((l) => l[1])).filter((v) => v != null);
      const x = d3.scaleTime(d3.extent(pts, (p0) => p0.d), [m.l, W - m.r]);
      const y = d3.scaleLinear(d3.extent(vals), [H - m.b, m.t]).nice();
      const svg = d3.create("svg").attr("width", W).attr("height", H);
      svg.append("g").attr("transform", `translate(0,${H - m.b})`).call(d3.axisBottom(x).ticks(4).tickSizeOuter(0)).attr("color", "#666");
      svg.append("g").attr("transform", `translate(${m.l},0)`).call(d3.axisLeft(y).ticks(4).tickFormat((v) => "$" + v)).attr("color", "#666");
      const placed = lvls.filter((l) => l[1] != null).map((l) => ({ l, ly: y(l[1]) + 3 })).sort((a, b) => a.ly - b.ly);
      for (let k = 1; k < placed.length; k++) if (placed[k].ly - placed[k - 1].ly < 11) placed[k].ly = placed[k - 1].ly + 11;
      for (const { l: [label, v, col, dash], ly } of placed) {
        svg.append("line").attr("x1", m.l).attr("x2", W - m.r).attr("y1", y(v)).attr("y2", y(v)).attr("stroke", col).attr("stroke-dasharray", dash);
        svg.append("text").attr("x", W - m.r + 4).attr("y", ly).attr("fill", col).attr("font-size", 10).text(label);
      }
      const ln = (k) => d3.line().defined((p0) => p0[k] != null).x((p0) => x(p0.d)).y((p0) => y(p0[k]));
      svg.append("path").datum(pts).attr("fill", "none").attr("stroke", "#9ca3af").attr("stroke-width", 1).attr("d", ln("m200"));
      svg.append("path").datum(pts).attr("fill", "none").attr("stroke", "#fb923c").attr("stroke-width", 1.2).attr("d", ln("m50"));
      svg.append("path").datum(pts).attr("fill", "none").attr("stroke", "#fff").attr("stroke-width", 1.5).attr("d", ln("c"));
      const cross = svg.append("line").attr("y1", m.t).attr("y2", H - m.b).attr("stroke", "#888").attr("visibility", "hidden");
      svg.append("rect").attr("x", m.l).attr("y", m.t).attr("width", W - m.l - m.r).attr("height", H - m.t - m.b).attr("fill", "transparent")
        .on("mousemove", (ev) => {
          const p0 = pts[d3.bisector((q) => q.d).center(pts, x.invert(d3.pointer(ev)[0]))];
          cross.attr("x1", x(p0.d)).attr("x2", x(p0.d)).attr("visibility", "visible");
          const t = $("#tip");
          t.innerHTML = `<b>${esc(r.symbol)} ${p0.date}</b>
            <div class="row"><span><i class="sw" style="background:#fff"></i>Close</span><span>$${fmt(p0.c, 2)}</span></div>
            <div class="row"><span><i class="sw" style="background:#fb923c"></i>50-day</span><span>$${fmt(p0.m50, 2)}</span></div>
            <div class="row"><span><i class="sw" style="background:#9ca3af"></i>200-day</span><span>$${fmt(p0.m200, 2)}</span></div>`;
          t.hidden = false;
          t.style.left = Math.min(ev.clientX + 14, window.innerWidth - t.offsetWidth - 8) + "px";
          t.style.top = ev.clientY + 14 + "px";
        })
        .on("mouseleave", () => { cross.attr("visibility", "hidden"); hideTip(); });
      box.replaceChildren(svg.node());
    });
  }

  // Per-ticker Stocktwits % bullish by day, plus the blended line. Legend chips toggle tickers.
  const sentHidden = new Set();
  function renderShortSentiment(p, color) {
    const box = $("#p-sent");
    const S = p.sentiment;
    if (!S) { box.textContent = "No Stocktwits history yet."; return; }
    const SENT = "#fde047";
    const syms = p.positions.map((r) => r.symbol);
    const series = syms.map((s) => ({ key: s, color: color[s], width: 1.5,
      pts: (S.daily[s] || []).filter((d) => d.share != null).map((d) => ({ d: new Date(d.date + "T12:00:00"), v: d.share, n: d.bull + d.bear })) }));
    series.push({ key: "Blended", color: SENT, width: 3, pts: S.blended.map((b) => ({ d: new Date(b.date + "T12:00:00"), v: b.share, n: b.tickers })) });
    $("#p-sent-legend").innerHTML = series.map((s) => `<span class="tog" data-k="${s.key}" style="cursor:pointer;opacity:${sentHidden.has(s.key) ? 0.35 : 1}"><i style="background:${s.color}"></i>${s.key}${s.key !== "Blended" && !s.pts.length ? " (too few posts)" : ""}</span>`).join("");
    $("#p-sent-legend").querySelectorAll(".tog").forEach((el) => el.addEventListener("click", () => {
      const k = el.dataset.k; sentHidden.has(k) ? sentHidden.delete(k) : sentHidden.add(k); renderShortSentiment(p, color);
    }));
    const shown = series.filter((s) => !sentHidden.has(s.key) && s.pts.length);
    const allPts = series.flatMap((s) => s.pts);
    if (!allPts.length) { box.textContent = "No Stocktwits history yet."; return; }
    const W = box.clientWidth - 12, H = Math.max(300, Math.min(440, W * 0.38)), m = { l: 44, r: 16, t: 14, b: 26 };
    const x = d3.scaleTime(d3.extent(allPts, (d) => d.d), [m.l, W - m.r]);
    const y = d3.scaleLinear([0, 100], [H - m.b, m.t]);
    const svg = d3.create("svg").attr("width", W).attr("height", H);
    svg.append("rect").attr("x", m.l).attr("width", W - m.l - m.r).attr("y", y(100)).attr("height", y(70) - y(100)).attr("fill", "rgba(229,72,77,.07)");
    svg.append("text").attr("x", m.l + 6).attr("y", y(100) + 12).attr("fill", "#ff8a8d").attr("font-size", 10).text("Crowd very bullish (risky for a short)");
    svg.append("line").attr("x1", m.l).attr("x2", W - m.r).attr("y1", y(50)).attr("y2", y(50)).attr("stroke", "#555").attr("stroke-dasharray", "3 3");
    svg.append("g").attr("transform", `translate(0,${H - m.b})`).call(d3.axisBottom(x).ticks(Math.min(10, W / 80)).tickSizeOuter(0)).attr("color", "#666");
    svg.append("g").attr("transform", `translate(${m.l},0)`).call(d3.axisLeft(y).ticks(5).tickFormat((v) => v + "%")).attr("color", "#888");
    for (const s of shown) {
      svg.append("path").datum(s.pts).attr("fill", "none").attr("stroke", s.color).attr("stroke-width", s.width)
        .attr("d", d3.line().x((d) => x(d.d)).y((d) => y(d.v)));
      svg.append("g").selectAll("circle").data(s.pts).join("circle").attr("cx", (d) => x(d.d)).attr("cy", (d) => y(d.v)).attr("r", s.key === "Blended" ? 3.5 : 2.5).attr("fill", s.color)
        .append("title").text((d) => `${s.key} ${d.d.toISOString().slice(0, 10)}: ${d.v}% bullish (${d.n} ${s.key === "Blended" ? "tickers" : "tagged posts"})`);
    }
    const cross = svg.append("line").attr("y1", m.t).attr("y2", H - m.b).attr("stroke", "#888").attr("visibility", "hidden");
    svg.append("rect").attr("x", m.l).attr("y", m.t).attr("width", W - m.l - m.r).attr("height", H - m.t - m.b).attr("fill", "transparent")
      .on("mousemove", (ev) => {
        const day = d3.timeDay.floor(x.invert(d3.pointer(ev)[0])).toISOString().slice(0, 10);
        cross.attr("x1", x(new Date(day + "T12:00:00"))).attr("x2", x(new Date(day + "T12:00:00"))).attr("visibility", "visible");
        const tip = $("#tip");
        tip.innerHTML = `<b>${day}</b>` + series.map((s) => {
          const pt = s.pts.find((d) => d.d.toISOString().slice(0, 10) === day);
          return `<div class="row"><span><i class="sw" style="background:${s.color}"></i>${s.key}</span><span>${pt ? pt.v + "% <span style='color:var(--muted)'>(" + pt.n + ")</span>" : "–"}</span></div>`;
        }).join("");
        tip.hidden = false;
        tip.style.left = Math.min(ev.clientX + 14, window.innerWidth - tip.offsetWidth - 8) + "px";
        tip.style.top = ev.clientY + 14 + "px";
      })
      .on("mouseleave", () => { cross.attr("visibility", "hidden"); hideTip(); });
    box.replaceChildren(svg.node());
  }

  // ---------- Insider buys & sells ----------
  // Data: data/insider/latest.json (pipeline/insider.py), from SEC Form 4 filings via OpenInsider.
  const money = (v) => (v == null ? "–" : (v < 0 ? "−" : "") + "$" + (Math.abs(v) >= 1e9 ? (Math.abs(v) / 1e9).toFixed(2) + "B" : Math.abs(v) >= 1e6 ? (Math.abs(v) / 1e6).toFixed(1) + "M" : Math.abs(v) >= 1e3 ? Math.round(Math.abs(v) / 1e3) + "K" : Math.round(Math.abs(v))));
  const MICRO = 300;  // $M: below this, market caps and "% of the company" get unreliable and trades are noisy
  const ROLE_TXT = { top: "Top exec", officer: "Officer", director: "Director", owner: "10% owner" };
  const insSort = { unusual: { key: "date", dir: -1 }, companies: { key: "rank", dir: -1 } };

  // Company-level signals for a window: clusters, and a change of pace vs the 60 days before (30-day window only).
  function insSignals(c, win) {
    const w = c[win], p = c.prior60, out = [];
    const pace = (n) => n / 2;  // prior 60 days -> a 30-day pace
    if (win === "w30") {
      if (w.buyers >= 3) out.push(w.buyers > pace(p.buyers) * 1.5 ? ["buy", 3, `Cluster buying: ${w.buyers} insiders`] : ["routine", 0, `Routine buying (${w.buyers}, same pace as before)`]);
      else if (w.buyers >= 2 && p.buyers === 0) out.push(["buy", 2, "Buying starts: 2 insiders, none in the prior 60 days"]);
      if (w.sellers >= 5 && w.sellers > pace(p.sellers) * 1.5) out.push(["sell", 3, `Cluster selling: ${w.sellers} insiders`]);
      else if (w.sellers >= 3 && p.sellers === 0) out.push(["sell", 2, `Selling starts: ${w.sellers} insiders, none in the prior 60 days`]);
    } else {
      if (w.buyers >= 4) out.push(["buy", 3, `Cluster buying: ${w.buyers} insiders`]);
      if (w.sellers >= 8) out.push(["sell", 3, `Cluster selling: ${w.sellers} insiders`]);
    }
    if (w.netMcapPct != null && w.netMcapPct >= 0.1 && w.buyValue >= 1e6) out.push(["buy", 1, `Net buying ${fmt(w.netMcapPct, 2)}% of the company`]);
    if (w.netMcapPct != null && w.netMcapPct <= -1 && w.sellValue >= 1e7) out.push(["sell", 1, `Net selling ${fmt(-w.netMcapPct, 1)}% of the company`]);
    if (w.topBuyers >= 1 && w.buyValue >= 250e3) out.push(["buy", 1, `${w.topBuyers === 1 ? "CEO/CFO/chair" : w.topBuyers + " top execs"} buying`]);
    return out;
  }

  function insiderCards(d) {
    const t = d.totals.d30;
    const full = d.weeks.slice(0, -1);  // the current week is still filling up
    const ratio = (w) => (w.sellers ? w.buyers / w.sellers : null);
    const sum = (ws, k) => ws.reduce((a, w) => a + w[k], 0);
    const last4 = full.slice(-4), year = full;
    const r4 = sum(last4, "buyers") / Math.max(1, sum(last4, "sellers"));
    const rY = sum(year, "buyers") / Math.max(1, sum(year, "sellers"));
    const clusters = d.companies.filter((c) => insSignals(c, "w30").some((s) => s[0] === "buy" && s[1] === 3)).length;
    const shortsBuying = [...new Set(d.yourShorts.filter((x) => x.type === "P" && x.date >= d.windows.d30).map((x) => x.s))];
    const card = (lbl, num, sub, color) => `<div class="card"${color ? ` style="border-top:3px solid ${color}"` : ""}><div class="lbl">${lbl}</div><div class="num">${num}</div><div class="lbl">${sub}</div></div>`;
    $("#i-cards").innerHTML =
      card("Insiders buying, 30 days", t.buyers.toLocaleString(), `${money(t.buyValue)} bought · ${t.topBuyers} CEOs/CFOs/chairs`, "#2fa65a") +
      card("Insiders selling, 30 days", t.sellers.toLocaleString(), `${money(t.sellValue)} sold · ${t.topSellers} CEOs/CFOs/chairs`, "#e5484d") +
      card("Buyers per seller, last 4 weeks", fmt(r4, 2), `<span class="${r4 >= rY ? "pos" : "neg"}">${r4 >= rY ? "Above" : "Below"}</span> the 1-year average of ${fmt(rY, 2)}`, "#60a5fa") +
      card("Cluster buys, 30 days", clusters, "companies with 3+ insiders buying, faster than usual", "#a7f3c0") +
      card("Insiders buying your shorts", shortsBuying.length ? `<span class="neg">${shortsBuying.length}</span>` : "0", shortsBuying.length ? esc(shortsBuying.join(", ")) + " (last 30 days)" : "none in the last 30 days", "#f2c94c");
  }

  function insiderShorts(d) {
    const el = $("#i-shorts");
    if (!d.shorts.length) { el.innerHTML = ""; return; }
    const rows = d.shorts.map((s) => {
      const c = d.companies.find((x) => x.s === s);
      const xs = d.yourShorts.filter((x) => x.s === s);
      const buys = xs.filter((x) => x.type === "P").sort((a, b) => b.value - a.value);
      const big = buys[0];
      const w = c ? c.w90 : null;
      return `<tr${buys.length ? ' class="warnrow"' : ""}><td class="l"><b>${esc(s)}</b></td>
        <td>${w ? w.buyers : 0}</td><td>${w ? w.sellers : 0}</td><td class="pos">${w && w.buyValue ? money(w.buyValue) : "–"}</td><td class="neg">${w && w.sellValue ? money(w.sellValue) : "–"}</td>
        <td class="l">${big ? `⚠️ <b>${esc(big.who)}</b> (${esc(big.title)}) bought ${money(big.value)} on ${esc(big.date)} at $${fmt(big.price, 2)}${big.url ? ` · <a href="${esc(big.url)}" target="_blank" rel="noopener">Form 4</a>` : ""}` : xs.length ? "Only selling: no insider has bought in 90 days" : "No insider trades in 90 days"}</td></tr>`;
    }).join("");
    el.innerHTML = `<h2 class="sec">Your shorts: insider activity, last 90 days</h2><div class="table-wrap"><table>
      <thead><tr><th class="l">Short</th><th>Insiders buying</th><th>Insiders selling</th><th>$ bought</th><th>$ sold</th><th class="l">What stands out</th></tr></thead><tbody>${rows}</tbody></table></div>
      <p class="fine">Insiders buying a stock you're short is a warning: they're betting their own money it goes up. Selling is common (pay, taxes, pre-planned 10b5-1 plans) and says less.</p>`;
  }

  function insiderChart(d) {
    const box = $("#i-chart");
    const ws = d.weeks;
    if (!ws.length) { box.textContent = "No weekly history yet."; return; }
    const W = box.clientWidth - 12, H = Math.max(300, Math.min(420, W * 0.42)), m = { l: 48, r: 48, t: 22, b: 26 };
    const x = d3.scaleBand(ws.map((w) => w.week), [m.l, W - m.r]).padding(0.18);
    const lim = d3.max(ws, (w) => Math.max(w.buyers, w.sellers)) * 1.08;
    const y = d3.scaleLinear([-lim, lim], [H - m.b, m.t]).nice();
    const ratios = ws.map((w) => (w.sellers ? w.buyers / w.sellers : null));
    const yR = d3.scaleLinear([0, Math.max(1, d3.max(ratios) * 1.1)], [H - m.b, m.t]);
    const full = ws.slice(0, -1);
    const avg = d3.sum(full, (w) => w.buyers) / Math.max(1, d3.sum(full, (w) => w.sellers));
    const svg = d3.create("svg").attr("width", W).attr("height", H);
    const months = ws.filter((w, i) => i === 0 || w.week.slice(5, 7) !== ws[i - 1].week.slice(5, 7)).map((w) => w.week);
    svg.append("g").attr("transform", `translate(0,${H - m.b})`).call(d3.axisBottom(x).tickValues(months).tickFormat((k) => new Date(k + "T12:00:00").toLocaleString("en-US", { month: "short" })).tickSizeOuter(0)).attr("color", "#666");
    svg.append("g").attr("transform", `translate(${m.l},0)`).call(d3.axisLeft(y).ticks(6).tickFormat((v) => Math.abs(v))).attr("color", "#888");
    svg.append("g").attr("transform", `translate(${W - m.r},0)`).call(d3.axisRight(yR).ticks(5).tickFormat((v) => v.toFixed(1))).attr("color", "#60a5fa");
    const last = ws[ws.length - 1].week;
    svg.append("g").selectAll("rect").data(ws).join("rect").attr("x", (w) => x(w.week)).attr("width", x.bandwidth())
      .attr("y", (w) => y(w.buyers)).attr("height", (w) => y(0) - y(w.buyers)).attr("fill", "#2fa65a").attr("opacity", (w) => (w.week === last ? 0.4 : 0.85));
    svg.append("g").selectAll("rect").data(ws).join("rect").attr("x", (w) => x(w.week)).attr("width", x.bandwidth())
      .attr("y", y(0)).attr("height", (w) => y(-w.sellers) - y(0)).attr("fill", "#e5484d").attr("opacity", (w) => (w.week === last ? 0.4 : 0.85));
    svg.append("line").attr("x1", m.l).attr("x2", W - m.r).attr("y1", y(0)).attr("y2", y(0)).attr("stroke", "#888");
    svg.append("line").attr("x1", m.l).attr("x2", W - m.r).attr("y1", yR(avg)).attr("y2", yR(avg)).attr("stroke", "#60a5fa").attr("stroke-dasharray", "3 4").attr("opacity", 0.7);
    svg.append("path").datum(full.map((w, i) => [w.week, ratios[i]])).attr("fill", "none").attr("stroke", "#60a5fa").attr("stroke-width", 2)
      .attr("d", d3.line().defined((p) => p[1] != null).x((p) => x(p[0]) + x.bandwidth() / 2).y((p) => yR(p[1])));
    svg.append("text").attr("x", m.l + 4).attr("y", m.t - 8).attr("fill", "#6fdc95").attr("font-size", 11).text("▲ insiders buying");
    svg.append("text").attr("x", m.l + 4).attr("y", H - m.b - 6).attr("fill", "#ff8a8d").attr("font-size", 11).text("▼ insiders selling");
    svg.append("text").attr("x", W - m.r - 4).attr("y", m.t - 8).attr("text-anchor", "end").attr("fill", "#60a5fa").attr("font-size", 11).text(`— buyers per seller (right) · - - 1-yr avg ${avg.toFixed(2)}`);
    svg.append("rect").attr("x", m.l).attr("y", m.t).attr("width", W - m.l - m.r).attr("height", H - m.t - m.b).attr("fill", "transparent")
      .on("mousemove", (ev) => {
        const px = d3.pointer(ev)[0];
        const w = ws[Math.max(0, Math.min(ws.length - 1, Math.floor((px - m.l) / x.step())))];
        const t = $("#tip");
        t.innerHTML = `<b>Week of ${esc(w.week)}${w.week === last ? " (so far)" : ""}</b>
          <div class="row"><span><i class="sw" style="background:#2fa65a"></i>Insiders buying</span><span>${w.buyers} at ${w.buyCos} companies · ${money(w.buyValue)}</span></div>
          <div class="row"><span><i class="sw" style="background:#e5484d"></i>Insiders selling</span><span>${w.sellers} at ${w.sellCos} companies · ${money(w.sellValue)}</span></div>
          <div class="row"><span><i class="sw" style="background:#60a5fa"></i>Buyers per seller</span><span>${w.sellers ? (w.buyers / w.sellers).toFixed(2) : "–"}</span></div>`;
        t.hidden = false;
        t.style.left = Math.min(ev.clientX + 14, window.innerWidth - t.offsetWidth - 8) + "px";
        t.style.top = ev.clientY + 14 + "px";
      })
      .on("mouseleave", hideTip);
    box.replaceChildren(svg.node());
  }

  function insiderWeeks(d) {
    const full = d.weeks.slice(0, -1);
    const avg = d3.sum(full, (w) => w.buyers) / Math.max(1, d3.sum(full, (w) => w.sellers));
    const rows = d.weeks.slice(-12).reverse();
    $("#i-weeks").innerHTML = `<thead><tr><th class="l">Week of</th><th>Buying</th><th>Selling</th><th>Buyers per seller</th><th>$ bought</th><th>$ sold</th></tr></thead><tbody>` +
      rows.map((w, i) => { const r = w.sellers ? w.buyers / w.sellers : null; return `<tr><td class="l">${esc(w.week.slice(5))}${i === 0 ? ' <span class="muted">(so far)</span>' : ""}</td>
        <td class="pos">${w.buyers}</td><td class="neg">${w.sellers}</td><td class="${r == null ? "" : r >= avg ? "pos" : "neg"}"><b>${r == null ? "–" : r.toFixed(2)}</b></td>
        <td>${money(w.buyValue)}</td><td>${money(w.sellValue)}</td></tr>`; }).join("") +
      `</tbody>`;
    $("#i-weeks-note").textContent = `Green = more buyers per seller than the 1-year average (${avg.toFixed(2)}). Distinct insiders per week, by trade date.`;
  }

  function sortRows(rows, srt, get) {
    return rows.sort((a, b) => {
      const x = get(a, srt.key), y = get(b, srt.key);
      if (typeof x === "string" || typeof y === "string") return srt.dir * String(x ?? "").localeCompare(String(y ?? ""));
      return srt.dir * ((x ?? -Infinity) - (y ?? -Infinity));
    });
  }
  function sortHead(cols, srt) {
    return "<thead><tr>" + cols.map(([k, t, a]) => `<th class="${a || ""}"${k ? ` data-k="${k}"` : ""}>${t}${srt.key === k ? (srt.dir < 0 ? " ▾" : " ▴") : ""}</th>`).join("") + "</tr></thead>";
  }
  function bindSort(tbl, srt, redraw, textKeys) {
    tbl.querySelectorAll("th[data-k]").forEach((th) => th.addEventListener("click", () => {
      const k = th.dataset.k;
      srt.dir = srt.key === k ? -srt.dir : textKeys.includes(k) ? 1 : -1;
      srt.key = k;
      redraw();
    }));
  }

  function insiderUnusual() {
    const d = state.insider;
    const q = $("#i-search").value.trim().toUpperCase(), side = $("#i-side").value, role = $("#i-role").value, micro = $("#i-micro").checked;
    let rows = d.unusual.filter((u) => (!side || u.type === side) && (!role || (role === "insiders" ? u.role !== "owner" : u.role === role))
      && (!micro || (u.mc ?? 0) >= MICRO) && (!q || u.s.includes(q) || (u.n || "").toUpperCase().includes(q) || (u.who || "").toUpperCase().includes(q)));
    const get = (u, k) => (k === "pct" ? u.mcapPct : u[k]);
    rows = sortRows(rows, insSort.unusual, get);
    $("#i-ucount").textContent = `${rows.length.toLocaleString()} trades${rows.length > 300 ? " (showing 300)" : ""}`;
    const cols = [["date", "Trade date", "l"], ["s", "Ticker", "l"], ["n", "Company", "l"], ["who", "Insider", "l"], ["role", "Role", "l"], ["type", "Type"],
      ["value", "Value"], ["price", "Price"], ["ownChg", "Stake change"], ["pct", "% of company"], ["mc", "Market cap"], ["score", "Unusual score"], ["", "Why it's unusual", "l"], ["", "Filing", "l"]];
    const tbl = $("#i-unusual");
    tbl.innerHTML = sortHead(cols, insSort.unusual) + "<tbody>" + rows.slice(0, 300).map((u) => `<tr${d.shorts.includes(u.s) ? ' class="warnrow"' : ""}>
      <td class="l">${esc(u.date)}</td><td class="l"><a class="sym" href="${quote(u.s)}" target="_blank" rel="noopener">${esc(u.s)}</a></td>
      <td class="l name" title="${esc(u.n)}">${esc(u.n)}</td><td class="l name" title="${esc(u.who)}${u.jointFilers ? ` (+${u.jointFilers} related filers for the same shares)` : ""}">${esc(u.who)}${u.jointFilers ? ` <span class="muted">+${u.jointFilers}</span>` : ""}</td>
      <td class="l" title="${esc(u.title)}">${esc(ROLE_TXT[u.role])} <span class="muted">${esc(u.title)}</span></td>
      <td><span class="pill ${u.type === "P" ? "buy" : "sell"}">${u.type === "P" ? "Buy" : "Sell"}</span></td>
      <td><b>${money(u.value)}</b></td><td>$${fmt(u.price, 2)}</td>
      <td class="${u.type === "P" ? "pos" : "neg"}">${u.newStake ? "new stake" : u.ownChg == null ? "–" : (u.ownChg > 0 ? "+" : "") + fmt(u.ownChg, 0) + "%"}</td>
      <td>${u.mcapPct == null ? "–" : fmt(u.mcapPct, u.mcapPct < 0.1 ? 3 : 2) + "%"}</td><td>${cap(u.mc)}</td><td><b>${fmt(u.score, 1)}</b></td>
      <td class="l why">${esc(u.why.join(" · "))}${u.afterExercise ? ' <span class="muted">· after exercising options</span>' : ""}</td>
      <td class="l">${u.url ? `<a href="${esc(u.url)}" target="_blank" rel="noopener">Form 4</a>` : "–"}</td></tr>`).join("") + "</tbody>";
    bindSort(tbl, insSort.unusual, insiderUnusual, ["date", "s", "n", "who", "role", "type"]);
  }

  function insiderCompanies() {
    const d = state.insider;
    const win = $("#i-win").value, sig = $("#i-sig").value, sec = $("#i-sec").value, micro = $("#i-cmicro").checked;
    const q = $("#i-csearch").value.trim().toUpperCase();
    let rows = d.companies.map((c) => ({ c, sg: insSignals(c, win) }));
    rows = rows.filter(({ c, sg }) => (!micro || (c.mc ?? 0) >= MICRO || c.short) && (!sec || c.sec === sec)
      && (!q || c.s.includes(q) || (c.n || "").toUpperCase().includes(q))
      && (sig === "all" || (sig === "any" ? sg.some((s) => s[1] > 0) : sig === "short" ? c.short : sg.some((s) => s[0] === sig && s[1] >= 2))));
    const rank = (r) => (d3.max(r.sg, (s) => (s[0] === "routine" ? 0 : s[1])) || 0) * 1000 + r.c[win].buyers * 3 + r.c[win].sellers;
    const get = (r, k) => (k === "rank" ? rank(r) : k in r.c[win] ? r.c[win][k] : r.c[k]);
    rows = sortRows(rows, insSort.companies, get);
    $("#i-ccount").textContent = `${rows.length.toLocaleString()} companies${rows.length > 300 ? " (showing 300)" : ""}`;
    const label = win === "w30" ? "30 days" : "90 days";
    const cols = [["s", "Ticker", "l"], ["n", "Company", "l"], ["sec", "Sector", "l"], ["rank", "Signal", "l"], ["buyers", `Insiders buying (${label})`], ["sellers", "Insiders selling"],
      ["buyValue", "$ bought"], ["sellValue", "$ sold"], ["net", "Net"], ["netMcapPct", "Net, % of company"]]
      .concat(win === "w30" ? [["", "Prior 60 days (buy / sell)"]] : []).concat([["r1w", "5-day %"], ["fromHi", "From 52-wk high"], ["mc", "Market cap"], ["last", "Last trade"]]);
    const tbl = $("#i-companies");
    tbl.innerHTML = sortHead(cols, insSort.companies) + "<tbody>" + rows.slice(0, 300).map(({ c, sg }) => { const w = c[win]; return `<tr${c.short ? ' class="warnrow"' : ""}>
      <td class="l"><a class="sym" href="${quote(c.s)}" target="_blank" rel="noopener">${esc(c.s)}</a>${c.short ? ' <span class="chip" style="background:#f2c94c;color:#111">your short</span>' : ""}</td>
      <td class="l name" title="${esc(c.n)}">${esc(c.n)}</td><td class="l">${esc(c.sec || "–")}</td>
      <td class="l why">${sg.length ? sg.map((s) => `<span class="sig ${s[0]}">${esc(s[2])}</span>`).join(" ") : '<span class="muted">–</span>'}</td>
      <td class="pos"><b>${w.buyers || "–"}</b>${w.topBuyers ? ` <span class="muted">(${w.topBuyers} top)</span>` : ""}</td><td class="neg">${w.sellers || "–"}${w.topSellers ? ` <span class="muted">(${w.topSellers} top)</span>` : ""}</td>
      <td>${w.buyValue ? money(w.buyValue) : "–"}</td><td>${w.sellValue ? money(w.sellValue) : "–"}</td><td class="${cls(w.net)}">${money(w.net)}</td>
      <td class="${cls(w.netMcapPct)}">${w.netMcapPct == null ? "–" : (w.netMcapPct > 0 ? "+" : "") + fmt(w.netMcapPct, Math.abs(w.netMcapPct) < 0.1 ? 3 : 2) + "%"}</td>
      ${win === "w30" ? `<td class="muted">${c.prior60.buyers} / ${c.prior60.sellers}</td>` : ""}
      <td class="${cls(c.r1w)}">${sgn(c.r1w)}</td><td>${sgn(c.fromHi)}</td><td>${cap(c.mc)}</td><td>${esc(c.last)}</td></tr>`; }).join("") + "</tbody>";
    bindSort(tbl, insSort.companies, insiderCompanies, ["s", "n", "sec", "last"]);
  }

  function insiderSectors(d) {
    const rows = d.sectors.filter((s) => s.buyers + s.sellers >= 10);
    const all = d.totals.d30, mkt = all.buyers / Math.max(1, all.sellers);
    $("#i-sectors").innerHTML = `<thead><tr><th class="l">Sector</th><th>Insiders buying</th><th>Insiders selling</th><th>Buyers per seller</th><th>Companies with buying</th><th>Companies with selling</th><th>$ bought</th><th>$ sold</th></tr></thead><tbody>` +
      rows.sort((a, b) => b.buyers / Math.max(1, b.sellers) - a.buyers / Math.max(1, a.sellers)).map((s) => { const r = s.buyers / Math.max(1, s.sellers); return `<tr>
        <td class="l">${esc(s.sector)}</td><td class="pos">${s.buyers}</td><td class="neg">${s.sellers}</td><td class="${r >= mkt ? "pos" : "neg"}"><b>${r.toFixed(2)}</b></td>
        <td>${s.companiesBuying}</td><td>${s.companiesSelling}</td><td>${money(s.buyValue)}</td><td>${money(s.sellValue)}</td></tr>`; }).join("") + "</tbody>";
    $("#i-sectors-note").textContent = `Last 30 days. Green = more buyers per seller than the market as a whole (${mkt.toFixed(2)}).`;
  }

  let insiderBound = false;
  function renderInsider() {
    const d = state.insider;
    if (!d) { $("#i-cards").textContent = "Insider data not published yet."; return; }
    if (!insiderBound) {
      insiderBound = true;
      [...new Set(d.companies.map((c) => c.sec).filter(Boolean))].sort().forEach((x) => $("#i-sec").insertAdjacentHTML("beforeend", `<option>${esc(x)}</option>`));
      ["#i-search", "#i-side", "#i-role", "#i-micro"].forEach((id) => $(id).addEventListener("input", insiderUnusual));
      ["#i-csearch", "#i-win", "#i-sig", "#i-sec", "#i-cmicro"].forEach((id) => $(id).addEventListener("input", insiderCompanies));
      $("#i-asof").textContent = `Form 4 filings through ${d.asOf}. Updated ${d.generatedAt.replace("T", " ").slice(0, 16)} UTC.`;
    }
    insiderCards(d);
    insiderShorts(d);
    insiderChart(d);
    insiderWeeks(d);
    insiderUnusual();
    insiderCompanies();
    insiderSectors(d);
  }

  // ---------- LLM paper trades ----------
  const SETUP_TXT = { breakout: "Breakout", pullback: "Pullback", insider: "Insider buying", breakdown: "Breakdown" };
  const STRAT_TXT = { range90: "90-min range breakout", pullback: "Pullback to VWAP", orb15: "Opening-range breakout (old rules)", vwap: "VWAP pullback (old rules)" };
  const VOTE_TXT = { vwap: ["VWAP", "Price above (▲) or below (▼) VWAP at 11:00"], held: ["Held", "Closed on one side of VWAP for 70%+ of the 5-minute bars"],
    slope: ["Slope", "VWAP rising or falling since 10:00"], range: ["Range", "In the top or bottom third of its 9:30–11:00 range"],
    vsQQQ: ["vs QQQ", "Up or down more than QQQ since the open, in daily ranges"], volume: ["Volume", "Volume on up bars vs down bars, 1.3× or more"],
    market: ["QQQ", "QQQ above or below its own VWAP"] };
  const NOTE_TXT = { close: "Evening journal", outlook: "Outlook for the next session", premarket: "Pre-market check", morning: "Morning" };
  const ppSort = { watch: { key: "rank", dir: -1 } };
  const rTxt = (v) => (v == null ? "–" : (v > 0 ? "+" : "") + Number(v).toFixed(2) + "R");
  const px = (v) => (v == null ? "–" : "$" + Number(v).toFixed(2));
  const dShort = (d) => (d ? new Date(d.slice(0, 10) + "T12:00:00").toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" }) : "–");
  const whenTxt = (t) => (t ? new Date(t).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "–");
  const byTxt = (by) => (!by ? "–" : by === "claude" ? "Claude" : by.startsWith("rules") ? "Rules" + (by.length > 5 ? ` <span class="muted">${esc(by.slice(5).trim())}</span>` : "") : esc(by));
  const sidePill = (s) => `<span class="pill ${s === "long" ? "buy" : s === "short" ? "sell" : "neutral"}">${esc(s)}</span>`;
  const emptyBox = (t) => `<div class="empty">${t}</div>`;
  const INS_SIG = { clusterBuy: "cluster buying", buyingStarts: "buying starts", topBuy: "CEO/CFO/chair buying", clusterSell: "cluster selling", sellingStarts: "selling starts" };
  // Insider activity (last 30 days) as the rules saw it. Green/red = counts as a buying/selling signal; grey = activity that doesn't.
  function insChips(b) {
    if (!b) return '<span class="muted">–</span>';
    const big = (x, verb) => (x ? `Biggest ${verb}: ${x.who} (${x.title}) ${money(x.value)} on ${x.date}` : "");
    const tip = [b.buyers ? `${b.buyers} insider${b.buyers > 1 ? "s" : ""} bought ${money(b.buyValue)}` : "", b.sellers ? `${b.sellers} sold ${money(b.sellValue)}` : "",
      (b.signals || []).map((k) => INS_SIG[k] || k).join(", "), big(b.bigBuy, "buy"), big(b.bigSell, "sale")].filter(Boolean).join("\n");
    const chips = [];
    if (b.buyers || b.bigBuy) chips.push(`<span class="sig ${b.buying ? "buy" : "routine"}">${b.buyers || 1} buying ${money(b.buyValue || (b.bigBuy || {}).value)}</span>`);
    if (b.sellers || b.bigSell) chips.push(`<span class="sig ${b.selling ? "sell" : "routine"}">${b.sellers || 1} selling ${money(b.sellValue || (b.bigSell || {}).value)}</span>`);
    return `<span title="${esc(tip)}">${chips.join("")}</span>`;
  }

  function tradeStats(ts) {
    const rs = ts.map((t) => t.r).filter((r) => r != null);
    return { n: ts.length, win: ts.length ? (ts.filter((t) => t.pnl > 0).length / ts.length) * 100 : null,
      avgR: rs.length ? d3.mean(rs) : null, sumR: d3.sum(rs), avgPct: ts.length ? d3.mean(ts, (t) => t.pnlPct) : null,
      avgDays: ts.length && ts[0].days != null ? d3.mean(ts, (t) => t.days) : null };
  }

  function statsTable(groups, label, withDays) {
    return `<div class="table-wrap"><table><thead><tr><th class="l">${label}</th><th>Trades</th><th>Won</th><th>Avg P&amp;L</th><th>Avg R</th><th>Total R</th>${withDays ? "<th>Avg sessions</th>" : ""}</tr></thead><tbody>` +
      groups.map(([name, ts]) => { const s = tradeStats(ts); return `<tr><td class="l">${name}</td><td>${s.n}</td><td>${s.win == null ? "–" : fmt(s.win, 0) + "%"}</td>
        <td class="${cls(s.avgPct)}">${sgn(s.avgPct, 2)}</td><td class="${cls(s.avgR)}">${rTxt(s.avgR)}</td><td class="${cls(s.sumR)}"><b>${rTxt(s.sumR)}</b></td>${withDays ? `<td>${fmt(s.avgDays, 1)}</td>` : ""}</tr>`; }).join("") + "</tbody></table></div>";
  }

  function paperCards(d) {
    const sw = d.swing, eq = sw.equity, last = eq[eq.length - 1], first = eq[0];
    const ret = last ? (last.equity / d.rules.swing.start - 1) * 100 : 0;
    const spy = last && first && first.spy ? (last.spy / first.spy - 1) * 100 : null;
    const st = tradeStats(sw.closed), dst = tradeStats(d.day.trades);
    const watch = Object.values(sw.watch);
    const ready = watch.filter((w) => w.progress && w.progress.ready).length;
    const orders = sw.pending.filter((o) => o.status !== "skipped").length;
    const dayRet = (d.day.equity / d.rules.day.start - 1) * 100;
    const llm = d.llm || {};
    const lastBy = llm.morning && (!llm.evening || llm.morning > llm.evening) ? llm.morningBy : llm.eveningBy;
    const live = lastBy === "claude";
    const card = (lbl, num, sub, color) => `<div class="card"${color ? ` style="border-top:3px solid ${color}"` : ""}><div class="lbl">${lbl}</div><div class="num">${num}</div><div class="lbl">${sub}</div></div>`;
    $("#pp-cards").innerHTML =
      card("Swing book", `<span class="${cls(ret)}">${sgn(ret, 2)}</span>`, `S&amp;P 500 ${sgn(spy, 2)} over the same days · started ${dShort(d.startedAt)}`, "#60a5fa") +
      card("Swing trades", `${sw.positions.length} open`, `${st.n} closed${st.n ? ` · ${fmt(st.win, 0)}% won · avg ${rTxt(st.avgR)}` : ""} · ${orders} order${orders === 1 ? "" : "s"} for the next open`, "#a78bfa") +
      card("Building", watch.length, `ideas gathering evidence · ${ready} with the trigger fired today · ${watch.filter((w) => w.insider && w.insider.buying).length} with insiders buying`, "#f2c94c") +
      card("Day-trading experiment", `<span class="${cls(dayRet)}">${sgn(dayRet, 2)}</span>`, dst.n ? `${dst.n} trades · ${fmt(dst.win, 0)}% won · avg ${rTxt(dst.avgR)}` : "no trades replayed yet", "#fb923c") +
      card("Reviewed by", live ? "Claude" : "Rules only", live ? `Opus 5.5 · last review ${whenTxt(llm.morning && llm.morning > (llm.evening || "") ? llm.morning : llm.evening)}` : lastBy ? esc(lastBy.replace(/^rules\s*/, "").replace(/[()]/g, "")) || "no Claude review" : "no run yet", live ? "#6fdc95" : "#666");
  }

  function paperNotes(d) {
    const latest = {};
    d.notes.forEach((n) => { latest[n.run] = n; });
    const order = ["premarket", "outlook", "close"].filter((k) => latest[k]);
    $("#pp-notes").innerHTML = order.map((k) => { const n = latest[k]; return `<div class="pp-note${n.by === "claude" ? "" : " rules"}">
      <div class="hd"><b>${NOTE_TXT[k] || esc(k)}</b> · ${whenTxt(n.at)} · ${byTxt(n.by)}</div><div class="tx">${esc(n.text)}</div></div>`; }).join("");
  }

  function ppLine(box, series, empty) {
    const dates = [...new Set(series.flatMap((s) => s.pts.map((p) => p[0])))].sort();
    if (dates.length < 2) { box.innerHTML = emptyBox(empty); return; }
    const W = box.clientWidth - 12, H = Math.max(240, Math.min(340, W * 0.42)), m = { l: 46, r: 16, t: 26, b: 26 };
    const x = d3.scalePoint(dates, [m.l, W - m.r]);
    const vals = series.flatMap((s) => s.pts.map((p) => p[1]));
    const [lo, hi] = d3.extent(vals.concat([0]));
    const pad = Math.max(0.5, (hi - lo) * 0.12);
    const y = d3.scaleLinear([lo - pad, hi + pad], [H - m.b, m.t]).nice();
    const svg = d3.create("svg").attr("width", W).attr("height", H);
    const every = Math.max(1, Math.ceil(dates.length / 7));
    svg.append("g").attr("transform", `translate(0,${H - m.b})`).call(d3.axisBottom(x).tickValues(dates.filter((_, i) => i % every === 0))
      .tickFormat((k) => new Date(k + "T12:00:00").toLocaleDateString("en-US", { month: "short", day: "numeric" })).tickSizeOuter(0)).attr("color", "#666");
    svg.append("g").attr("transform", `translate(${m.l},0)`).call(d3.axisLeft(y).ticks(6).tickFormat((v) => (v > 0 ? "+" : "") + v + "%")).attr("color", "#888");
    svg.append("line").attr("x1", m.l).attr("x2", W - m.r).attr("y1", y(0)).attr("y2", y(0)).attr("stroke", "#888").attr("stroke-dasharray", "2 3");
    series.forEach((s) => {
      svg.append("path").datum(s.pts).attr("fill", "none").attr("stroke", s.color).attr("stroke-width", s.width || 2).attr("stroke-dasharray", s.dash || null)
        .attr("d", d3.line().x((p) => x(p[0])).y((p) => y(p[1])));
      if (dates.length <= 40) svg.append("g").selectAll("circle").data(s.pts).join("circle").attr("cx", (p) => x(p[0])).attr("cy", (p) => y(p[1])).attr("r", 2.5).attr("fill", s.color);
    });
    let lx = m.l + 4;
    series.forEach((s) => {
      const lastV = s.pts.length ? s.pts[s.pts.length - 1][1] : null;
      const t = svg.append("text").attr("x", lx).attr("y", m.t - 10).attr("fill", s.color).attr("font-size", 11).text(`— ${s.name} ${sgn(lastV, 2)}`);
      lx += t.node().getComputedTextLength ? (t.node().getComputedTextLength() || 120) + 16 : 140;
    });
    const step = dates.length > 1 ? x(dates[1]) - x(dates[0]) : W;
    svg.append("rect").attr("x", m.l - step / 2).attr("y", m.t).attr("width", W - m.l - m.r + step).attr("height", H - m.t - m.b).attr("fill", "transparent")
      .on("mousemove", (ev) => {
        const i = Math.max(0, Math.min(dates.length - 1, Math.round((d3.pointer(ev)[0] - m.l) / step)));
        const dd = dates[i], tip = $("#tip");
        tip.innerHTML = `<b>${dShort(dd)}</b>` + series.map((s) => { const p = s.pts.find((q) => q[0] === dd); return `<div class="row"><span><i class="sw" style="background:${s.color}"></i>${esc(s.name)}</span><span>${p ? sgn(p[1], 2) : "–"}</span></div>`; }).join("");
        tip.hidden = false;
        tip.style.left = Math.min(ev.clientX + 14, window.innerWidth - tip.offsetWidth - 8) + "px";
        tip.style.top = ev.clientY + 14 + "px";
      })
      .on("mouseleave", hideTip);
    box.replaceChildren(svg.node());
  }

  function paperCharts(d) {
    const eq = d.swing.equity, start = d.rules.swing.start, f = eq[0] || {};
    ppLine($("#pp-chart-swing"), [
      { name: "Swing book", color: "#60a5fa", width: 2.5, pts: eq.map((e) => [e.d, (e.equity / start - 1) * 100]) },
      { name: "S&P 500", color: "#9aa0aa", dash: "4 3", pts: f.spy ? eq.map((e) => [e.d, (e.spy / f.spy - 1) * 100]) : [] },
      { name: "Nasdaq 100", color: "#a78bfa", dash: "2 3", width: 1.5, pts: f.qqq ? eq.map((e) => [e.d, (e.qqq / f.qqq - 1) * 100]) : [] },
    ], `Started ${dShort(d.startedAt)}. The line appears after the second evening run.`);
    const dc = d.day.equityCurve, ds = d.rules.day.start;
    const pts = dc.length ? [[d.startedAt, 0]].concat(dc.filter((e) => e.d > d.startedAt).map((e) => [e.d, (e.equity / ds - 1) * 100])) : [];
    ppLine($("#pp-chart-day"), [{ name: "Day book", color: "#fb923c", width: 2.5, pts }],
      d.day.plan ? `First replay after the close on ${dShort(d.day.plan.date)}.` : "No day-trade plan yet.");
  }

  function paperOrders(d) {
    const sw = d.swing;
    const rows = sw.pending.slice().sort((a, b) => (a.status === "skipped") - (b.status === "skipped") || b.avg3 - a.avg3);
    const status = (o) => o.status === "approved" ? `<span class="pill buy">Fills at the next open</span>` : o.status === "skipped" ? `<span class="pill neutral" title="${esc(o.skipReason || "")}">Skipped</span>` : `<span class="pill neutral">Waiting for review</span>`;
    let html = rows.length ? `<div class="table-wrap"><table><thead><tr><th class="l">Ticker</th><th class="l">Company</th><th class="l">Side</th><th class="l">Setup</th><th>Score</th><th>Avg (3)</th><th>Signal close</th><th class="l">Decision</th><th class="l">By</th><th>Conviction</th><th class="l">Insiders, 30 days</th><th class="l">Thesis</th><th class="l">What would prove it wrong</th><th>Pre-market</th></tr></thead><tbody>` +
      rows.map((o) => `<tr${o.status === "skipped" ? ' class="dim"' : ""}><td class="l"><a class="sym" href="${quote(o.s)}" target="_blank" rel="noopener">${esc(o.s)}</a></td><td class="l name" title="${esc(o.name)}">${esc(o.name || "")}</td>
        <td class="l">${sidePill(o.side)}</td><td class="l">${esc(SETUP_TXT[o.setup] || o.setup)}</td><td>${fmt(o.score, 0)}</td><td><b>${fmt(o.avg3, 0)}</b></td><td>${px(o.refClose)}</td>
        <td class="l">${status(o)}</td><td class="l">${byTxt(o.approvedBy)}</td><td>${o.conviction ? "●".repeat(o.conviction) + '<span class="muted">' + "●".repeat(5 - o.conviction) + "</span>" : "–"}</td>
        <td class="l">${insChips(o.insider)}</td><td class="note">${esc(o.status === "skipped" && o.skipReason ? o.skipReason : o.thesis || (o.notes || []).join(" · "))}</td><td class="note">${esc(o.invalidation || "–")}</td>
        <td class="${cls(o.preGapAtr)}">${o.preGapAtr == null ? "–" : (o.preGapAtr > 0 ? "+" : "") + fmt(o.preGapAtr, 2) + " ATR"}</td></tr>`).join("") + "</tbody></table></div>"
      : emptyBox("No orders for the next open. An idea needs at least 3 sessions of evidence, so the first orders can appear on the third evening at the earliest.");
    const log = (sw.orderLog || []).slice(-12).reverse();
    if (log.length) html += `<details class="dd"><summary>Recent orders and what happened (${log.length})</summary><div class="table-wrap"><table><thead><tr><th class="l">Decided</th><th class="l">Ticker</th><th class="l">Side</th><th class="l">Setup</th><th class="l">By</th><th class="l">Outcome</th></tr></thead><tbody>` +
      log.map((o) => `<tr><td class="l">${esc(o.decided)}</td><td class="l">${esc(o.s)}</td><td class="l">${sidePill(o.side)}</td><td class="l">${esc(SETUP_TXT[o.setup] || o.setup)}</td><td class="l">${byTxt(o.approvedBy)}</td><td class="note">${esc(o.outcome || "")}</td></tr>`).join("") + "</tbody></table></div></details>";
    $("#pp-orders").innerHTML = html;
  }

  function paperPositions(d) {
    const ps = d.swing.positions;
    if (!ps.length) { $("#pp-positions").innerHTML = emptyBox("No open positions yet."); return; }
    const stopKind = (p) => { const s = p.side === "long" ? 1 : -1; return p.stop === p.initStop ? "initial" : s * (p.stop - p.entry) > 0.0001 ? "trailing" : "breakeven"; };
    $("#pp-positions").innerHTML = `<div class="table-wrap"><table><thead><tr><th class="l">Ticker</th><th class="l">Side</th><th class="l">Setup</th><th class="l">Opened</th><th>Sessions</th><th>Entry</th><th>Last</th><th>P&amp;L</th><th>R</th><th>Stop</th><th class="l">Next</th><th class="l">Insiders, 30 days</th><th class="l">Thesis</th></tr></thead><tbody>` +
      ps.map((p) => { const s = p.side === "long" ? 1 : -1, pnl = p.last && p.entry ? s * (p.last / p.entry - 1) * 100 : null; return `<tr${p.exitNext || p.insiderAlert ? ' class="warnrow"' : ""}>
        <td class="l"><a class="sym" href="${quote(p.s)}" target="_blank" rel="noopener">${esc(p.s)}</a></td><td class="l">${sidePill(p.side)}</td><td class="l">${esc(SETUP_TXT[p.setup] || p.setup)}</td>
        <td class="l">${esc(p.opened)}</td><td>${p.days ?? 0}</td><td>${px(p.entry)}</td><td>${px(p.last)}</td><td class="${cls(pnl)}"><b>${sgn(pnl, 2)}</b></td><td class="${cls(p.r)}">${rTxt(p.r)}</td>
        <td>${px(p.stop)} <span class="muted">${stopKind(p)}</span></td><td class="l">${p.exitNext ? "Exit at the open: " + esc(p.exitNext) : '<span class="muted">hold</span>'}</td>
        <td class="l">${insChips(p.insider)}${p.insiderAlert ? `<div class="neg" style="white-space:normal;max-width:260px">⚠️ ${esc(p.insiderAlert)}</div>` : ""}</td>
        <td class="note" title="${esc(p.invalidation ? "Wrong if: " + p.invalidation : "")}">${esc(p.thesis || "")}${p.approvedBy === "claude" ? ' <span class="muted">(Claude)</span>' : ""}</td></tr>`; }).join("") + "</tbody></table></div>";
  }

  function paperWatch() {
    const d = state.paper, sw = d.swing;
    const q = $("#pp-wsearch").value.trim().toUpperCase(), side = $("#pp-wside").value, setup = $("#pp-wsetup").value, insOnly = $("#pp-wins").checked;
    const need = d.rules.swing.minObs, avgNeed = d.rules.swing.minAvgScore;
    let rows = Object.values(sw.watch).map((w) => ({ w, last: w.obs[w.obs.length - 1], pr: w.progress || {} }));
    rows = rows.filter(({ w, last }) => (!side || w.side === side) && (!setup || last.setup === setup) && (!insOnly || (w.insider && w.insider.buying))
      && (!q || w.s.includes(q) || (w.name || "").toUpperCase().includes(q)));
    const get = (r, k) => (k === "rank" ? (r.pr.ready ? 1000 : 0) + (r.pr.sessions || 0) * 100 + (r.pr.avg3 || 0) : k === "setup" ? r.last.setup : k === "score" ? r.last.score : k === "ins" ? (r.w.insider ? (r.w.insider.buying ? 1e6 : 0) + (r.w.insider.buyers || 0) * 10 - (r.w.insider.sellers || 0) : -1) : k in r.pr ? r.pr[k] : r.w[k]);
    rows = sortRows(rows, ppSort.watch, get);
    $("#pp-wcount").textContent = `${rows.length} ideas${rows.length > 200 ? " (showing 200)" : ""}`;
    const cols = [["s", "Ticker", "l"], ["name", "Company", "l"], ["side", "Side", "l"], ["setup", "Setup", "l"], ["sessions", "Sessions"], ["", "Score trend", "l"], ["score", "Latest"], ["avg3", "Avg (3)"], ["rank", "Trigger", "l"], ["ins", "Insiders, 30 days", "l"], ["", "Evidence", "l"], ["sector", "Sector", "l"], ["first", "First seen", "l"]];
    const tbl = $("#pp-watch");
    tbl.innerHTML = sortHead(cols, ppSort.watch) + "<tbody>" + rows.slice(0, 200).map(({ w, last, pr }) => {
      const trend = w.obs.slice(-5).map((o) => `<span class="${o.score >= avgNeed ? "pos" : ""}" title="${esc(o.d)}: ${esc(SETUP_TXT[o.setup] || o.setup)}">${fmt(o.score, 0)}</span>`).join('<span class="muted"> → </span>');
      const ev = (last.notes || []).filter((n) => !n.startsWith("waiting:") && !n.startsWith("insiders (30 days)"));
      const waiting = (last.notes || []).find((n) => n.startsWith("waiting:"));
      const dots = "●".repeat(Math.min(need, pr.sessions || 0)) + '<span class="muted">' + "●".repeat(Math.max(0, need - (pr.sessions || 0))) + "</span>";
      return `<tr${pr.blocked ? ' class="warnrow"' : ""}><td class="l"><a class="sym" href="${quote(w.s)}" target="_blank" rel="noopener">${esc(w.s)}</a></td><td class="l name" title="${esc(w.name)}">${esc(w.name || "")}</td>
        <td class="l">${sidePill(w.side)}</td><td class="l">${esc(SETUP_TXT[last.setup] || last.setup)}</td><td title="${pr.sessions || 0} of the last 6 sessions">${dots}</td><td class="l">${trend}</td>
        <td>${fmt(last.score, 0)}</td><td class="${(pr.avg3 || 0) >= avgNeed ? "pos" : ""}"><b>${fmt(pr.avg3, 0)}</b></td>
        <td class="l">${pr.blocked ? `<span class="neg">${esc(pr.blocked)}</span>` : pr.ready ? '<span class="pos">✓ fired</span>' : `<span class="muted">${esc((waiting || "waiting").replace("waiting: ", ""))}</span>`}</td>
        <td class="l">${insChips(w.insider)}</td><td class="note">${esc(ev.join(" · "))}</td><td class="l muted">${esc(w.sector || "–")}</td><td class="l">${esc(w.first)}</td></tr>`; }).join("") + "</tbody>";
    bindSort(tbl, ppSort.watch, paperWatch, ["s", "name", "side", "setup", "sector", "first"]);
  }

  function paperClosed(d) {
    const cl = d.swing.closed;
    if (!cl.length) { $("#pp-closed").innerHTML = emptyBox("No closed trades yet."); return; }
    const groups = [["All", cl]].concat(Object.keys(SETUP_TXT).map((k) => [SETUP_TXT[k], cl.filter((t) => t.setup === k)]).filter((g) => g[1].length))
      .concat([["Approved by Claude", cl.filter((t) => t.approvedBy === "claude")], ["Approved by the rules", cl.filter((t) => t.approvedBy !== "claude")]].filter((g) => g[1].length));
    $("#pp-closed").innerHTML = statsTable(groups, "Setup", true) + `<div class="table-wrap" style="margin-top:10px"><table><thead><tr><th class="l">Ticker</th><th class="l">Side</th><th class="l">Setup</th><th class="l">Opened</th><th class="l">Closed</th><th>Sessions</th><th>Entry</th><th>Exit</th><th>P&amp;L</th><th>R</th><th class="l">Why it closed</th><th class="l">Approved by</th></tr></thead><tbody>` +
      cl.slice(-60).reverse().map((t) => `<tr><td class="l"><a class="sym" href="${quote(t.s)}" target="_blank" rel="noopener">${esc(t.s)}</a></td><td class="l">${sidePill(t.side)}</td><td class="l">${esc(SETUP_TXT[t.setup] || t.setup)}</td>
        <td class="l">${esc(t.opened)}</td><td class="l">${esc(t.closedOn)}</td><td>${t.days}</td><td>${px(t.entry)}</td><td>${px(t.exit)}</td><td class="${cls(t.pnlPct)}"><b>${sgn(t.pnlPct, 2)}</b></td><td class="${cls(t.r)}">${rTxt(t.r)}</td>
        <td class="note">${esc(t.reason)}</td><td class="l">${byTxt(t.approvedBy)}</td></tr>`).join("") + "</tbody></table></div>";
  }

  function paperPlan(d) {
    const p = d.day.plan;
    if (!p) { $("#pp-plan").innerHTML = emptyBox("No plan yet: the evening run makes the next session's list."); return; }
    const checked = p.checkedAt ? `checked pre-market by ${byTxt(p.checkedBy)} at ${whenTxt(p.checkedAt)}` : "pre-market check not run yet";
    $("#pp-plan").innerHTML = `<p class="pp-meta">Plan for <b>${dShort(p.date)}</b> · picked by ${byTxt(p.by)} at ${whenTxt(p.madeAt)} · ${checked} · no trades before 11:00: the first 90 minutes set the direction</p>` +
      (p.tickers.length ? `<div class="table-wrap"><table><thead><tr><th class="l">Ticker</th><th class="l">Company</th><th>Move that day</th><th>Week</th><th>Volume vs normal</th><th>Daily range (ATR)</th><th>Pre-market gap</th><th class="l">Insiders, 30 days</th><th class="l">Bias</th><th class="l">Note</th></tr></thead><tbody>` +
        p.tickers.map((t) => `<tr${t.bias === "skip" ? ' class="dim"' : ""}><td class="l"><a class="sym" href="${quote(t.s)}" target="_blank" rel="noopener">${esc(t.s)}</a></td><td class="l name" title="${esc(t.name)}">${esc(t.name || "")}</td>
          <td class="${cls(t.r1d)}"><b>${sgn(t.r1d)}</b></td><td class="${cls(t.r1w)}">${sgn(t.r1w)}</td><td>${t.relVol == null ? "–" : fmt(t.relVol, 1) + "×"}</td><td>${fmt(t.atrPct, 1)}%</td>
          <td class="${cls(t.preGap)}">${sgn(t.preGap, 2)}</td><td class="l">${insChips(t.insider)}</td><td class="l">${sidePill(t.bias)}${t.biasEvening ? ` <span class="muted">was ${esc(t.biasEvening)}</span>` : ""}</td><td class="note">${esc(t.note || "")}</td></tr>`).join("") + "</tbody></table></div>"
        : emptyBox("Claude skipped every candidate for this session: no day trades.")) +
      (p.watchedButSkipped.length ? `<p class="fine">Also in play, not picked: ${p.watchedButSkipped.map(esc).join(", ")}</p>` : "");
  }

  function paperReads(d) {
    const rs = d.day.reads || [];
    if (!rs.length) { $("#pp-reads").innerHTML = emptyBox("The first read is recorded after the next replayed session."); return; }
    const last = rs[rs.length - 1].date, today = rs.filter((r) => r.date === last);
    const calls = rs.filter((r) => r.read !== "neutral"), right = calls.filter((r) => r.right).length;
    const sideStat = (side) => { const c = calls.filter((r) => r.read === side); return c.length ? `${side} ${c.filter((r) => r.right).length}/${c.length}` : ""; };
    const chip = (k, v) => `<span class="sig ${v > 0 ? "buy" : v < 0 ? "sell" : "routine"}" title="${esc(VOTE_TXT[k][1])}">${VOTE_TXT[k][0]} ${v > 0 ? "▲" : v < 0 ? "▼" : "–"}</span>`;
    $("#pp-reads").innerHTML = `<p class="pp-meta">${dShort(last)}: what the first 90 minutes said, and what the stock did from 11:00 to the close. So far: <b>${calls.length ? Math.round((right / calls.length) * 100) + "%" : "–"}</b> of ${calls.length} calls right (${[sideStat("long"), sideStat("short")].filter(Boolean).join(", ") || "none"}), ${rs.length - calls.length} neutral.</p>` +
      `<div class="table-wrap"><table><thead><tr><th class="l">Ticker</th><th class="l">Bias</th><th class="l">Read at 11:00</th><th class="l">The seven votes</th><th>9:30–11:00</th><th>vs QQQ</th><th>Up/down volume</th><th>11:00 → close</th><th class="l">Right?</th><th class="l">Trade</th></tr></thead><tbody>` +
      today.map((r) => `<tr><td class="l"><a class="sym" href="${quote(r.s)}" target="_blank" rel="noopener">${esc(r.s)}</a></td><td class="l">${sidePill(r.bias)}</td>
        <td class="l">${r.read === "neutral" ? '<span class="pill neutral">neutral</span>' : sidePill(r.read)} <span class="muted">${r.score > 0 ? "+" : ""}${r.score} of 7</span></td>
        <td class="l">${Object.keys(VOTE_TXT).map((k) => chip(k, (r.votes || {})[k] || 0)).join("")}</td>
        <td class="${cls(r.chg)}">${sgn(r.chg, 2)}</td><td class="${cls(r.rs)}">${r.rs == null ? "–" : (r.rs > 0 ? "+" : "") + fmt(r.rs, 2) + " ATR"}</td><td>${fmt(r.udv, 2)}</td>
        <td class="${cls(r.after)}"><b>${sgn(r.after, 2)}</b></td><td class="l">${r.right == null ? '<span class="muted">–</span>' : r.right ? '<span class="pos">✓</span>' : '<span class="neg">✗</span>'}</td>
        <td class="l">${esc(STRAT_TXT[r.traded] || r.traded || "–")}</td></tr>`).join("") + "</tbody></table></div>";
  }

  function paperDayTrades(d) {
    const ts = d.day.trades, days = d.day.days || [];
    if (!ts.length) { $("#pp-daytrades").innerHTML = emptyBox(days.length ? `${days.length} session${days.length === 1 ? "" : "s"} replayed, no rule fired yet.` : "No day trades replayed yet."); return; }
    const groups = [["All", ts]];
    ["orb15", "vwap"].forEach((k) => ["long", "short"].forEach((s) => { const g = ts.filter((t) => t.strategy === k && t.side === s); if (g.length) groups.push([`${STRAT_TXT[k]}, ${s}`, g]); }));
    const quiet = days.filter((x) => !x.trades).length;
    $("#pp-daytrades").innerHTML = statsTable(groups, "Strategy", false) + `<p class="fine">${days.length} sessions replayed, ${quiet} with no trade.</p>` +
      `<div class="table-wrap"><table><thead><tr><th class="l">Date</th><th class="l">Ticker</th><th class="l">Strategy</th><th class="l">Side</th><th class="l">In → out</th><th>Entry</th><th>Stop</th><th>Target</th><th>Exit</th><th>P&amp;L</th><th>R</th><th class="l">Exit</th></tr></thead><tbody>` +
      ts.slice(-80).reverse().map((t) => `<tr><td class="l">${esc(t.date)}</td><td class="l"><a class="sym" href="${quote(t.s)}" target="_blank" rel="noopener">${esc(t.s)}</a></td><td class="l">${esc(STRAT_TXT[t.strategy] || t.strategy)}</td><td class="l">${sidePill(t.side)}</td>
        <td class="l">${esc(t.entryTime)} → ${esc(t.exitTime)}</td><td>${px(t.entry)}</td><td>${px(t.stop)}</td><td>${px(t.target)}</td><td>${px(t.exit)}</td>
        <td class="${cls(t.pnlPct)}">${sgn(t.pnlPct, 2)}</td><td class="${cls(t.r)}"><b>${rTxt(t.r)}</b></td><td class="l">${esc(t.reason)}</td></tr>`).join("") + "</tbody></table></div>";
  }

  let paperBound = false;
  function renderPaper() {
    const d = state.paper;
    if (!d) { $("#pp-cards").textContent = "Paper trading has not run yet."; return; }
    if (!paperBound) {
      paperBound = true;
      ["#pp-wsearch", "#pp-wside", "#pp-wsetup", "#pp-wins"].forEach((id) => $(id).addEventListener("input", paperWatch));
      const llm = d.llm || {};
      $("#pp-asof").textContent = `Updated ${whenTxt(d.updatedAt)} (your time). Last evening run: ${llm.evening ? whenTxt(llm.evening) : "–"}; last pre-market check: ${llm.morning ? whenTxt(llm.morning) : "–"}.`;
    }
    paperCards(d);
    paperNotes(d);
    paperCharts(d);
    paperOrders(d);
    paperPositions(d);
    paperWatch();
    paperClosed(d);
    paperPlan(d);
    paperReads(d);
    paperDayTrades(d);
  }

  // ---------- tabs / boot ----------
  function show() {
    const tab = (location.hash || "#map").slice(1);
    document.querySelectorAll(".tab").forEach((s) => (s.hidden = s.id !== "tab-" + tab));
    document.querySelectorAll(".tabs a").forEach((a) => a.classList.toggle("on", a.dataset.tab === tab));
    if (tab === "map") renderMap();
    if (tab === "risk") renderRisk();
    if (tab === "unusual") renderTable();
    if (tab === "sentiment") renderSentiment();
    if (tab === "shorts") renderShorts();
    if (tab === "insider") renderInsider();
    if (tab === "paper") renderPaper();
  }

  async function boot() {
    const [screen, risk, hist, pc, sent, shorts] = await Promise.allSettled([getJSON("data/screener/latest.json"), getJSON("data/latest.json"),
      getJSON("data/history/indicators.json"), getJSON("data/history/putcall.json"), getJSON("data/history/sentiment.json"), getJSON("data/shorts/latest.json")]);
    // Your real option sizes live only in a local, gitignored file; the public site doesn't have it and uses latest.json.
    const priv = await getJSON("data/shorts/latest.private.json").catch(() => null);
    state.insider = await getJSON("data/insider/latest.json").catch(() => null);
    state.paper = await getJSON("data/paper/state.json").catch(() => null);
    state.shorts = priv || shorts.value || null;
    const [alt, qqqHist] = await Promise.allSettled([getJSON("data/history/altdata.json"), getJSON("data/history/qqq.json")]);
    state.alt = alt.value || null;
    state.qqq = qqqHist.value || null;
    state.pc = pc.value || null;
    state.sent = sent.value || null;
    ["#s-range", "#s-series", "#s-qqq"].forEach((id) => $(id).addEventListener("change", renderSentiment));
    state.screen = screen.value || null;
    state.risk = risk.value || null;
    state.hist = hist.value || null;
    const s = state.screen;
    const bits = [];
    if (s) {
      bits.push(`Screen: week ${s.window.start} → ${s.window.end}, ${s.screened.toLocaleString()} stocks, ${s.unusualLiquidCount} unusual (liquid)`);
      [...new Set(s.stocks.map((d) => d.sec))].sort().forEach((x) => $("#u-sector").insertAdjacentHTML("beforeend", `<option>${esc(x)}</option>`));
      const t = s.thresholds;
      $("#u-method").textContent = `Each stock's last ${t.windowDays} sessions vs the prior ${t.baselineDays}. Flags: volume (avg ≥ ${t.rvolThreshold}× or any day ≥ ${t.rvolDayThreshold}×), move (≥ ${t.zThreshold} std devs and ≥ ${t.minMovePct}%), gap (≥ ${t.gapThreshold * 100}%), range (ATR ≥ ${t.atrThreshold}×). Score: 1.0 = one threshold hit. Liquid = price ≥ $${t.liquidMinPrice} and avg dollar volume ≥ $${t.liquidMinDollarVolume / 1e6}M. Generated ${s.generatedAt}.`;
    }
    if (state.risk) bits.push(`QQQ risk: ${state.risk.asOf}`);
    $("#stamp").textContent = bits.join(" · ") || "No data yet";
    ["#m-universe", "#m-color", "#m-outline"].forEach((id) => $(id).addEventListener("change", renderMap));
    ["#u-search", "#u-sector", "#u-flag", "#u-dir", "#u-liquid"].forEach((id) => $(id).addEventListener("input", renderTable));
    let rt; window.addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(show, 150); });
    window.addEventListener("hashchange", show);
    show();
  }
  boot();
})();
