/* 星座追踪仪表盘 */
"use strict";

const $ = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));

const state = {
  meta: null,
  summary: null,
  daily: null,
  monthly: null,
  shells: null,
  batches: null,
  quality: null,
  planes: null,
  sources: [],
  decays: [],
  sats: null,
  consId: "starlink",
  cmp: new Set(),
  rendered: {},
  satSelected: null,
};

const charts = {};
const nf = new Intl.NumberFormat("zh-CN");

const fmt = (n) => (n === null || n === undefined ? "—" : nf.format(n));
const fmtPct = (n) => (n === null || n === undefined ? "—" : n.toFixed(1) + "%");
const fmtDelta = (n) => (n > 0 ? "+" + fmt(n) : fmt(n));
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const AXIS = {
  axisLine: { lineStyle: { color: "#24344f" } },
  axisTick: { show: false },
  axisLabel: { color: "#8fa3bf", fontSize: 11 },
  splitLine: { lineStyle: { color: "rgba(30,43,69,0.55)" } },
};
const TOOLTIP = {
  backgroundColor: "rgba(9,15,26,0.95)",
  borderColor: "#24344f",
  borderWidth: 1,
  textStyle: { color: "#e6edf7", fontSize: 12 },
  axisPointer: { lineStyle: { color: "#38bdf8", opacity: 0.35 } },
};
const LEGEND = {
  textStyle: { color: "#8fa3bf", fontSize: 12 },
  icon: "roundRect",
  itemWidth: 10,
  itemHeight: 10,
  top: 0,
};

async function getJSON(path) {
  const r = await fetch(path, { cache: "no-store" });
  if (!r.ok) throw new Error(`${path}: HTTP ${r.status}`);
  return r.json();
}

function chart(id) {
  const dom = document.getElementById(id);
  if (!dom) return null;
  if (!charts[id]) charts[id] = echarts.init(dom, null, { renderer: "canvas" });
  return charts[id];
}

/* ------------------------------------------------------------------ */
/* 初始化                                                              */
/* ------------------------------------------------------------------ */

async function loadRemote() {
  const [meta, summary, daily, monthly, shells, batches, quality, planes, sources, decays, recon] =
    await Promise.all([
      getJSON("data/meta.json"),
      getJSON("data/summary.json"),
      getJSON("data/series_daily.json"),
      getJSON("data/series_monthly.json"),
      getJSON("data/shells.json"),
      getJSON("data/batches.json"),
      getJSON("data/quality.json"),
      
      getJSON("data/sources.json").catch(() => []),
      getJSON("data/decays.json").catch(() => []),
      getJSON("data/recon.json").catch(() => []),
    ]);
  return {
    meta, summary, series_daily: daily, series_monthly: monthly,
    shells, batches, quality, planes, sources, decays, recon,
  };
}

async function boot() {
  const D = window.__DATA__ || (await loadRemote());
  Object.assign(state, {
    meta: D.meta,
    summary: D.summary,
    daily: D.series_daily,
    monthly: D.series_monthly,
    shells: D.shells,
    batches: D.batches,
    quality: D.quality,

    sources: D.sources || [],
    decays: D.decays || [],
    recon: D.recon || [],
    sats: D.satellites || null,
  });

  const cons = state.summary.constellations;
  state.cmp = new Set(cons.map((c) => c.id));
  state.consId = cons[0]?.id || "starlink";

  renderHeader();
  renderSources();
  renderOverview();
  renderDecays();
  renderRecon();
  state.rendered.overview = true;

  bindTabs();
  bindResize();

  const tab = new URLSearchParams(location.search).get("tab");
  if (tab && ["overview", "compare", "constellation", "satellite"].includes(tab)) activateTab(tab);
}

const SOURCE_LABEL = {
  "celestrak-omm": "CelesTrak OMM",
  "celestrak": "CelesTrak",
  "celestrak-gp": "CelesTrak GP",
  "spacetrack": "Space-Track",
  "spacetrack-satcat": "Space-Track",
  "spacetrack-gp": "Space-Track GP",
  "celestrak-satcat": "CelesTrak",
  "unknown": "未知",
};

function renderSources() {
  const src = state.sources || [];
  const cat = src.find((s) => s.kind === "satcat");
  const gp = src.find((s) => s.kind === "gp");
  const gc = src.find((s) => s.kind === "gcat");
  const dec = src.find((s) => s.kind === "decay");
  const chips = [];

  chips.push(srcChip("编目", cat ? `${SOURCE_LABEL[cat.source] || cat.source} · ${fmt(cat.rows)} 条${cat.status !== "ok" ? "（缓存）" : ""}` : "未知",
    cat?.status === "ok" ? "ok" : "err"));
  chips.push(srcChip("GP 轨道", gp && gp.rows > 0
    ? `${SOURCE_LABEL[gp.source] || gp.source} · ${fmt(gp.rows)} 条${gp.status !== "ok" ? "（缓存）" : ""}`
    : "无数据（轨道面功能不可用）", gp && gp.rows > 0 && gp.status === "ok" ? "ok" : "warn"));
  chips.push(srcChip("运营状态", gc && gc.rows > 0
    ? `GCAT · ${fmt(gc.rows)} 条`
    : "无数据（无法区分运营/失效）", gc && gc.rows > 0 ? "ok" : "warn"));
  const dc = state.meta.decay_counts || {};
  const decayCollected = dc.collected ?? (dec ? dec.rows : 0);
  chips.push(srcChip("再入预报", dec
    ? `Space-Track · ${fmt(decayCollected)} 条${dec.status !== "ok" ? "（本次未更新）" : ""}`
    : "未启用（配置账号后可用）", dec && dec.status === "ok" ? "ok" : "warn"));
  chips.push(srcChip("快照", `${state.meta.snapshot_date} UTC · ${fmt(state.meta.global.tracked_in_orbit)} 颗在轨`, "ok"));

  $("#source-strip").innerHTML = chips.join("");
}

function srcChip(label, value, level) {
  const cls = level === "ok" ? "" : level === "warn" ? "warn" : "err";
  return `<span class="src-chip ${cls}"><span class="dot"></span>${esc(label)} <b>${esc(value)}</b></span>`;
}

function renderRecon() {
  const rows = state.recon || [];
  if (!rows.length) return;
  const cons = Object.fromEntries(state.summary.constellations.map((c) => [c.id, c]));
  const body = rows
    .map((r) => {
      const c = cons[r.constellation_id];
      const d1 = (r.ours_launched ?? 0) - (r.gcat_launched ?? 0);
      const d2 = (r.ours_in_orbit ?? 0) - (r.gcat_in_orbit ?? 0);
      return `<tr>
        <td><span class="cons-name"><span class="dot" style="background:${c?.color || "#64748b"}"></span>${c?.name_cn || esc(r.constellation_id)}</span></td>
        <td class="num">${fmt(r.ours_launched)}</td>
        <td class="num">${fmt(r.gcat_launched)}</td>
        <td class="num">${fmtDelta(d1)}</td>
        <td class="num">${fmt(r.ours_in_orbit)}</td>
        <td class="num">${fmt(r.gcat_in_orbit)}</td>
        <td class="num">${fmtDelta(d2)}</td>
      </tr>`;
    })
    .join("");
  $("#recon-table").innerHTML =
    `<thead><tr><th>星座</th><th class="num">我方累计</th><th class="num">GCAT 累计</th><th class="num">差</th>` +
    `<th class="num">我方在轨</th><th class="num">GCAT 在轨</th><th class="num">差</th></tr></thead>` +
    `<tbody>${body}</tbody>`;
  $("#recon-panel").style.display = "";
}

function renderDecays() {
  const rows = state.decays || [];
  if (!rows.length) return;
  const consById = Object.fromEntries(state.summary.constellations.map((c) => [c.id, c]));
  const body = rows
    .slice(0, 60)
    .map((r) => {
      const c = consById[r.constellation_id];
      const days = r.window_days == null ? "—" : (r.window_days < 0 ? "即将" : r.window_days.toFixed(1));
      return `<tr>
        <td>${esc(r.name || "—")}</td>
        <td>${c ? `<span class="cons-name"><span class="dot" style="background:${c.color}"></span>${c.name_cn}</span>` : "其他"}</td>
        <td class="muted">${r.norad_id ?? "—"}</td>
        <td>${(r.decay_epoch || "").replace("T", " ").replace("Z", "")}</td>
        <td class="num">${days}</td>
      </tr>`;
    })
    .join("");
  $("#decay-table").innerHTML =
    `<thead><tr><th>卫星</th><th>星座</th><th>NORAD</th><th>预报再入（UTC）</th><th class="num">剩余天数</th></tr></thead>` +
    `<tbody>${body}</tbody>`;
  const dc = state.meta.decay_counts || {};
  $("#decay-hint").textContent = `未来 ${dc.window_days || 30} 天内 ${rows.length} 条 / 采集 ${dc.collected ?? rows.length} 条（Space-Track）`;
  $("#decay-panel").style.display = "";
}

function renderHeader() {
  const m = state.meta;
  $("#meta-line").textContent =
    `数据截至 ${m.snapshot_date} UTC · 编目最近发射 ${m.catalog_last_launch} · 生成于 ${m.generated_at.replace("T", " ").replace("Z", " UTC")}` +
    (m.source?.stale ? " · ⚠ 当前为降级缓存，未写入新快照" : "");
  const fs = $("#footer-source");
  if (fs) {
    const gp = (state.sources || []).find((s) => s.kind === "gp");
    fs.textContent = `${SOURCE_LABEL[m.source?.name] || m.source?.name || "CelesTrak"}${gp && gp.rows ? " + " + (SOURCE_LABEL[gp.source] || gp.source) : ""}`;
  }

  const q = m.quality;
  const badge = $("#quality-badge");
  badge.textContent = q.fail > 0 ? `数据质量 ${q.fail} 项异常` : q.warn > 0 ? `数据质量 ${q.warn} 项提示` : "数据质量 正常";
  badge.className = "badge" + (q.fail > 0 ? " bad" : q.warn > 0 ? " warn" : "");
  badge.title = state.quality.checks.map((c) => `${c.level.toUpperCase()} ${c.name}: ${c.message}`).join("\n");
}

/* ------------------------------------------------------------------ */
/* 总览                                                                */
/* ------------------------------------------------------------------ */

function renderOverview() {
  const cons = state.summary.constellations;
  const totals = cons.reduce(
    (a, c) => ({
      in_orbit: a.in_orbit + c.in_orbit,
      launched: a.launched + c.launched,
      decayed: a.decayed + c.decayed,
      net30: a.net30 + c.net_30d,
      operational: a.operational + (c.operational || 0),
      gcat: a.gcat + (c.gcat_count || 0),
    }),
    { in_orbit: 0, launched: 0, decayed: 0, net30: 0, operational: 0, gcat: 0 }
  );

  $("#ov-kpi").innerHTML = [
    kpi("追踪星座", cons.length, "已纳入统计"),
    kpi("在轨卫星", fmt(totals.in_orbit), `累计发射 ${fmt(totals.launched)}`),
    kpi("运营中", fmt(totals.operational),
      `GCAT 覆盖 ${fmtPct((totals.gcat / totals.in_orbit) * 100)}`),
    kpi("已再入", fmt(totals.decayed), `占累计 ${fmtPct((totals.decayed / totals.launched) * 100)}`),
    kpi("近 30 天净增", fmtDelta(totals.net30), "发射 − 再入", totals.net30 >= 0 ? "up" : "down"),
    kpi("全库载荷", fmt(state.meta.global.all_payloads), "当前来源的编目总数"),
  ].join("");

  $("#ov-cards").innerHTML = cons
    .map((c) => {
      const p = Math.min(c.progress || 0, 100);
      return `<div class="card" style="--c:${c.color}" data-cons="${c.id}">
        <div class="name"><span class="dot"></span>${c.name_cn}
          <span class="en">${c.name_en}</span></div>
        <div class="num">${fmt(c.in_orbit)}<small>在轨</small></div>
        <div class="meta"><span>累计 <b>${fmt(c.launched)}</b></span>
          <span>再入 <b>${fmt(c.decayed)}</b></span>
          <span>30天 <b>${fmtDelta(c.net_30d)}</b></span></div>
        <div class="bar"><i style="width:${p}%"></i></div>
        <div class="meta" style="margin-top:6px"><span>组网 ${fmtPct(c.progress)} · 目标 ${fmt(c.target)}</span></div>
      </div>`;
    })
    .join("");
  $$("#ov-cards .card").forEach((el) =>
    el.addEventListener("click", () => {
      state.consId = el.dataset.cons;
      activateTab("constellation");
    })
  );

  $("#ov-watch").innerHTML = state.summary.watchlist
    .map((w) => {
      if (!w.found) return `<div class="watch"><div class="w-label">${w.label}</div><div class="w-meta">未找到（NORAD ${w.norad}）</div></div>`;
      const tag = w.status === "decayed"
        ? `<span class="tag gone">已再入 ${w.decay_date}</span>`
        : `<span class="tag ok">在轨</span>`;
      return `<div class="watch">
        <div class="w-label">${w.label} ${tag}</div>
        <div class="w-name">${w.name}</div>
        <div class="w-meta">
          <span>发射 <b>${w.launch_date}</b></span>
          <span>高度 <b>${w.alt ?? "—"} km</b></span>
          <span>倾角 <b>${w.inc ?? "—"}°</b></span>
        </div>
        <div class="w-meta" style="margin-top:4px"><span>NORAD ${w.norad} · 在轨 ${fmt(w.age_days)} 天</span></div>
      </div>`;
    })
    .join("");

  // 在轨堆叠面积
  const dates = state.daily.dates;
  const series = state.summary.constellations.map((c) => ({
    name: c.name_cn,
    type: "line",
    stack: "total",
    showSymbol: false,
    sampling: "lttb",
    smooth: false,
    lineStyle: { width: 1, color: c.color },
    itemStyle: { color: c.color },
    areaStyle: { opacity: 0.22, color: c.color },
    data: state.daily.series[c.id].in_orbit,
  }));
  chart("chart-inorbit")?.setOption({ animation: false,
    color: state.summary.constellations.map((c) => c.color),
    grid: { left: 52, right: 20, top: 34, bottom: 34 },
    tooltip: { ...TOOLTIP, trigger: "axis", order: "valueDesc" },
    legend: { ...LEGEND, top: 0 },
    xAxis: {
      type: "category",
      data: dates,
      boundaryGap: false,
      ...AXIS,
      axisLabel: { ...AXIS.axisLabel, interval: Math.floor(dates.length / 8) },
    },
    yAxis: { type: "value", ...AXIS, splitLine: { ...AXIS.splitLine } },
    series,
  });

  // 份额环图
  const share = state.summary.constellations.map((c) => ({
    name: c.name_cn, value: c.in_orbit, itemStyle: { color: c.color },
  }));
  chart("chart-share")?.setOption({ animation: false,
    tooltip: { ...TOOLTIP, trigger: "item", formatter: (p) => `${p.name}<br/>${fmt(p.value)} 颗 · ${p.percent}%` },
    legend: { ...LEGEND, bottom: 0, top: "auto" },
    series: [
      {
        type: "pie",
        radius: ["48%", "70%"],
        center: ["50%", "45%"],
        avoidLabelOverlap: true,
        itemStyle: { borderColor: "#0e1626", borderWidth: 2 },
        label: { show: false },
        emphasis: { label: { show: true, color: "#e6edf7", fontSize: 13, formatter: "{b}\n{c}" } },
        data: share,
      },
    ],
  });
  $("#share-hint").textContent = `合计 ${fmt(totals.in_orbit)} 颗在轨`;

  // 月度发射/再入
  const months = state.monthly.months;
  const monthSeries = state.summary.constellations.map((c) => ({
    name: c.name_cn,
    type: "bar",
    stack: "launch",
    barMaxWidth: 18,
    itemStyle: { color: c.color },
    data: state.monthly.series[c.id].launched,
  }));
  const decayTotal = months.map((_, i) =>
    state.summary.constellations.reduce((s, c) => s + state.monthly.series[c.id].decayed[i], 0)
  );
  monthSeries.push({
    name: "再入",
    type: "line",
    showSymbol: false,
    lineStyle: { color: "#f87171", width: 1.5, type: "dashed" },
    itemStyle: { color: "#f87171" },
    data: decayTotal.map((v) => -v),
  });
  chart("chart-monthly")?.setOption({ animation: false,
    grid: { left: 52, right: 20, top: 30, bottom: 30 },
    tooltip: { ...TOOLTIP, trigger: "axis" },
    legend: { ...LEGEND, top: 0 },
    xAxis: {
      type: "category", data: months, ...AXIS,
      axisLabel: { ...AXIS.axisLabel, interval: Math.floor(months.length / 10) },
    },
    yAxis: { type: "value", ...AXIS, name: "颗/月", nameTextStyle: { color: "#8fa3bf" } },
    series: monthSeries,
  });
}

function kpi(label, value, sub, cls = "") {
  return `<div class="kpi"><div class="label">${label}</div>
    <div class="value">${value}</div>
    <div class="delta ${cls === "up" ? "up" : ""}">${sub || ""}</div></div>`;
}

/* ------------------------------------------------------------------ */
/* 对比                                                                */
/* ------------------------------------------------------------------ */

function renderCompare() {
  const cons = state.summary.constellations;
  $("#cmp-chips").innerHTML = cons
    .map(
      (c) => `<button class="chip ${state.cmp.has(c.id) ? "on" : ""}" style="--c:${c.color}" data-id="${c.id}">
        <span class="dot"></span>${c.name_cn} <span style="opacity:.6">${c.name_en.split(" ")[0]}</span></button>`
    )
    .join("");
  $$("#cmp-chips .chip").forEach((el) =>
    el.addEventListener("click", () => {
      const id = el.dataset.id;
      state.cmp.has(id) ? state.cmp.delete(id) : state.cmp.add(id);
      el.classList.toggle("on");
      drawCompareCharts();
      renderCompareTable();
    })
  );
  $("#cmp-all").onclick = () => {
    state.cmp = new Set(cons.map((c) => c.id));
    $$("#cmp-chips .chip").forEach((el) => el.classList.add("on"));
    drawCompareCharts();
    renderCompareTable();
  };
  $("#cmp-none").onclick = () => {
    state.cmp.clear();
    $$("#cmp-chips .chip").forEach((el) => el.classList.remove("on"));
    drawCompareCharts();
    renderCompareTable();
  };
  $("#cmp-log").onchange = drawCompareCharts;

  drawCompareCharts();
  renderCompareTable();
}

function selectedCons() {
  return state.summary.constellations.filter((c) => state.cmp.has(c.id));
}

function drawCompareCharts() {
  const sel = selectedCons();
  const dates = state.daily.dates;
  const log = $("#cmp-log").checked;

  const trend = sel.map((c) => ({
    name: c.name_cn, type: "line", showSymbol: false, sampling: "lttb",
    lineStyle: { width: 2, color: c.color }, itemStyle: { color: c.color },
    data: state.daily.series[c.id].in_orbit.map((v) => (log && v <= 0 ? null : v)),
  }));
  chart("chart-cmp-trend")?.setOption({ animation: false,
      grid: { left: 56, right: 20, top: 34, bottom: 34 },
      tooltip: { ...TOOLTIP, trigger: "axis" },
      legend: { ...LEGEND },
      xAxis: { type: "category", data: dates, boundaryGap: false, ...AXIS,
        axisLabel: { ...AXIS.axisLabel, interval: Math.floor(dates.length / 8) } },
      yAxis: log
        ? { type: "log", min: 1, ...AXIS, name: "在轨/颗（对数）", nameTextStyle: { color: "#8fa3bf" } }
        : { type: "value", ...AXIS, name: "在轨/颗", nameTextStyle: { color: "#8fa3bf" } },
      series: trend,
    },
    true
  );

  const months = state.monthly.months;
  const monthly = sel.map((c) => ({
    name: c.name_cn, type: "bar", stack: "l", barMaxWidth: 16,
    itemStyle: { color: c.color }, data: state.monthly.series[c.id].launched,
  }));
  chart("chart-cmp-monthly")?.setOption({ animation: false,
      grid: { left: 48, right: 16, top: 30, bottom: 30 },
      tooltip: { ...TOOLTIP, trigger: "axis" },
      legend: { ...LEGEND },
      xAxis: { type: "category", data: months, ...AXIS,
        axisLabel: { ...AXIS.axisLabel, interval: Math.floor(months.length / 6) } },
      yAxis: { type: "value", ...AXIS },
      series: monthly,
    },
    true
  );

  const cum = sel.map((c) => ({
    name: c.name_cn, type: "line", showSymbol: false, sampling: "lttb",
    lineStyle: { width: 2, color: c.color }, itemStyle: { color: c.color },
    data: state.daily.series[c.id].launched,
  }));
  chart("chart-cmp-cum")?.setOption({ animation: false,
      grid: { left: 56, right: 16, top: 30, bottom: 30 },
      tooltip: { ...TOOLTIP, trigger: "axis" },
      legend: { ...LEGEND },
      xAxis: { type: "category", data: dates, boundaryGap: false, ...AXIS,
        axisLabel: { ...AXIS.axisLabel, interval: Math.floor(dates.length / 6) } },
      yAxis: { type: "value", ...AXIS },
      series: cum,
    },
    true
  );
}

function renderCompareTable() {
  const sel = selectedCons();
  const head = ["星座", "累计发射", "在轨", "运营中（GCAT）", "已再入", "在壳层", "近30天净增", "中位在轨天数", "组网进度"];
  const rows = sel.map((c) => `<tr>
      <td><span class="cons-name"><span class="dot" style="background:${c.color}"></span>${c.name_cn}
        <span class="muted">${c.name_en}</span></span></td>
      <td class="num">${fmt(c.launched)}</td>
      <td class="num">${fmt(c.in_orbit)}</td>
      <td class="num">${fmt(c.operational)} <span class="muted">覆盖 ${fmtPct(c.gcat_pct)}</span></td>
      <td class="num">${fmt(c.decayed)}</td>
      <td class="num">${fmt(c.in_shell)} <span class="muted">${fmtPct(c.in_shell_pct)}</span></td>
      <td class="num">${fmtDelta(c.net_30d)}</td>
      <td class="num">${fmt(c.median_age_days)}</td>
      <td class="num">${fmtPct(c.progress)}</td>
    </tr>`);
  $("#cmp-table").innerHTML =
    `<thead><tr>${head.map((h, i) => `<th class="${i ? "num" : ""}">${h}</th>`).join("")}</tr></thead>` +
    `<tbody>${rows.join("") || `<tr><td colspan="9" class="muted">未选择星座</td></tr>`}</tbody>`;
}

/* ------------------------------------------------------------------ */
/* 单星座                                                              */
/* ------------------------------------------------------------------ */

function renderConstellation() {
  const cons = state.summary.constellations;
  $("#cons-select").innerHTML = cons
    .map(
      (c) => `<button class="chip ${state.consId === c.id ? "on" : ""}" style="--c:${c.color}" data-id="${c.id}">
        <span class="dot"></span>${c.name_cn}</button>`
    )
    .join("");
  $$("#cons-select .chip").forEach((el) =>
    el.addEventListener("click", () => {
      state.consId = el.dataset.id;
      $$("#cons-select .chip").forEach((x) => x.classList.toggle("on", x.dataset.id === state.consId));
      drawConstellation();
    })
  );
  drawConstellation();
}

function drawConstellation() {
  const c = state.summary.constellations.find((x) => x.id === state.consId);
  if (!c) return;

  $("#cons-kpi").innerHTML = [
    kpi("累计发射", fmt(c.launched),
      `首批 ${c.first_launch || "—"}${c.failed_launches ? " · 失败发射 " + c.failed_launches + " 次" : ""}`),
    kpi("在轨", fmt(c.in_orbit), `最近发射 ${c.last_launch || "—"}`),
    kpi("已再入", fmt(c.decayed), `占累计 ${fmtPct((c.decayed / c.launched) * 100)}`),
    kpi("在壳层", `${fmt(c.in_shell)}`, `占比 ${fmtPct(c.in_shell_pct)}`),
    kpi("运营中", fmt(c.operational), `GCAT 覆盖 ${fmtPct(c.gcat_pct)}`),
    kpi("近 30 天净增", fmtDelta(c.net_30d), `发射 ${fmt(c.launched_30d)} · 再入 ${fmt(c.decayed_30d)}`),
    kpi("中位在轨天数", fmt(c.median_age_days), "在轨卫星发射至今"),
    kpi("组网进度", fmtPct(c.progress), `目标 ${fmt(c.target)} 颗`),
  ].join("");

  // 壳层散点
  const pts = (state.shells[c.id]?.points || []).map((p) => [p[1], p[0]]); // [inc, alt]
  chart("chart-shell")?.setOption({ animation: false,
      grid: { left: 56, right: 24, top: 20, bottom: 42 },
      tooltip: {
        ...TOOLTIP, trigger: "item",
        formatter: (p) => `倾角 ${p.value[0]}°<br/>高度 ${p.value[1]} km`,
      },
      xAxis: { type: "value", ...AXIS, name: "倾角/°", nameLocation: "middle", nameGap: 26,
        nameTextStyle: { color: "#8fa3bf" }, min: 0, max: 120 },
      yAxis: { type: "value", ...AXIS, name: "高度/km", nameLocation: "middle", nameGap: 40,
        nameRotate: 90, nameTextStyle: { color: "#8fa3bf" }, min: 200 },
      series: [
        {
          name: "在轨卫星",
          type: "scatter",
          symbolSize: 3.2,
          progressive: 4000,
          itemStyle: { color: c.color, opacity: 0.55 },
          data: pts,
        },
      ],
    },
    true
  );

  $("#shell-list").innerHTML =
    (c.shells || [])
      .map(
        (s) =>
          `<span class="shell-pill"><b>${s.name}</b> ${fmt(s.count)} 颗 · ${
            c.in_orbit ? ((s.count / c.in_orbit) * 100).toFixed(1) : "0"
          }%</span>`
      )
      .join("") + `<span class="shell-pill muted">在壳层合计 ${fmt(c.in_shell)}（${fmtPct(c.in_shell_pct)}）</span>`;

  // 年龄分布
  const hist = c.age_hist || { labels: [], counts: [] };
  chart("chart-age")?.setOption({ animation: false,
      grid: { left: 48, right: 16, top: 20, bottom: 34 },
      tooltip: { ...TOOLTIP, trigger: "axis", axisPointer: { type: "shadow" } },
      xAxis: { type: "category", data: hist.labels, ...AXIS, axisLabel: { ...AXIS.axisLabel, interval: 0 } },
      yAxis: { type: "value", ...AXIS, minInterval: 1 },
      series: [{ type: "bar", data: hist.counts, barMaxWidth: 34, itemStyle: { color: c.color, opacity: 0.8, borderRadius: [3, 3, 0, 0] } }],
    },
    true
  );

  // 轨道面（RAAN）分布
  const raanHist = c.raan_hist && c.raan_hist.length ? c.raan_hist : new Array(72).fill(0);
  const raanLabels = raanHist.map((_, i) => `${i * 5}°`);
  chart("chart-raan")?.setOption({ animation: false,
      grid: { left: 48, right: 16, top: 24, bottom: 30 },
      tooltip: { ...TOOLTIP, trigger: "axis", axisPointer: { type: "shadow" },
        formatter: (ps) => `RAAN ${ps[0].name} 附近<br/>${fmt(ps[0].value)} 颗` },
      xAxis: { type: "category", data: raanLabels, ...AXIS,
        axisLabel: { ...AXIS.axisLabel, interval: 5 } },
      yAxis: { type: "value", ...AXIS, minInterval: 1 },
      series: [{ type: "bar", data: raanHist, barMaxWidth: 18,
        itemStyle: { color: c.color, opacity: 0.75, borderRadius: [2, 2, 0, 0] } }],
    },
    true
  );
  $("#raan-hint").textContent = c.raan_n
    ? `RAAN 分布 · ${fmt(c.raan_n)} 颗有 GP · 覆盖 ${fmtPct(c.gp_pct)}（72h 内历元 ${fmtPct(c.gp_fresh_pct)}）· ${c.raan_bin_deg}° 分箱（长期漂移会模糊轨道面，仅作分布参考）`
    : "无 GP 数据，暂时无法绘制 RAAN 分布";

  // 批次表
  const rows = (state.batches[c.id] || []).slice(0, 60).map(
    (b) => `<tr>
      <td>${b.launch_key}</td>
      <td>${b.launch_date}</td>
      <td class="muted">${b.site || b.launch_site || "—"}</td>
      <td class="num">${b.payload_count}</td>
      <td class="num">${b.in_orbit}</td>
      <td class="num">${b.decayed}</td>
    </tr>`
  );
  $("#batch-table").innerHTML =
    `<thead><tr><th>批次（COSPAR）</th><th>发射日期</th><th>发射场</th><th class="num">卫星数</th><th class="num">在轨</th><th class="num">已再入</th></tr></thead>` +
    `<tbody>${rows.join("")}</tbody>`;
  $("#batch-hint").textContent = `显示最近 ${Math.min(60, (state.batches[c.id] || []).length)} 个批次，共 ${(state.batches[c.id] || []).length} 个`;
}

/* ------------------------------------------------------------------ */
/* 卫星检索                                                            */
/* ------------------------------------------------------------------ */

async function ensureSats() {
  if (state.sats) return state.sats;
  state.sats = await getJSON("data/satellites.json");
  return state.sats;
}

async function renderSatellite() {
  await ensureSats();
  const sel = $("#sat-cons");
  sel.innerHTML =
    `<option value="">全部星座</option>` +
    state.summary.constellations.map((c) => `<option value="${c.id}">${c.name_cn}</option>`).join("");
  sel.onchange = drawSatTable;
  $("#sat-q").oninput = debounce(drawSatTable, 180);
  $("#sat-status").onchange = drawSatTable;
  drawSatTable();

  // 支持 ?sat=NORAD 或 ?sat=COSPAR 深链接到单星详情
  const deep = new URLSearchParams(location.search).get("sat");
  if (deep) {
    const hit = state.sats.find((r) => String(r[2]) === deep || r[0] === deep);
    if (hit) {
      state.satSelected = hit[0];
      $("#sat-q").value = deep;
      showSatDetail(hit[0]);
      drawSatTable();
    }
  }
}

function drawSatTable() {
  const q = $("#sat-q").value.trim().toUpperCase();
  const cons = $("#sat-cons").value;
  const st = $("#sat-status").value;

  let rows = state.sats.filter((r) => {
    if (cons && r[3] !== cons) return false;
    if (st === "in_orbit" && r[5]) return false;
    if (st === "decayed" && !r[5]) return false;
    if (!q) return true;
    return (
      (r[1] && r[1].toUpperCase().includes(q)) ||
      (r[0] && r[0].toUpperCase().includes(q)) ||
      (r[2] && String(r[2]).includes(q))
    );
  });
  rows.sort((a, b) => (a[4] < b[4] ? 1 : a[4] > b[4] ? -1 : 0));

  const total = rows.length;
  const shown = rows.slice(0, 200);
  const colorOf = Object.fromEntries(state.summary.constellations.map((c) => [c.id, c]));
  $("#sat-count").textContent = q || cons || st ? `命中 ${fmt(total)} 颗` : `共 ${fmt(total)} 颗（显示前 200）`;

  const body = shown
    .map((r) => {
      const c = colorOf[r[3]];
      const status = r[5] ? `<span class="tag gone">已再入</span>` : `<span class="tag ok">在轨</span>`;
      return `<tr data-id="${r[0]}" class="${state.satSelected === r[0] ? "selected" : ""}">
        <td>${esc(r[1])}</td>
        <td class="muted">${r[2] ?? "—"}</td>
        <td><span class="cons-name"><span class="dot" style="background:${c?.color || "#64748b"}"></span>${c?.name_cn || "—"}</span></td>
        <td>${r[4]}</td>
        <td>${status}</td>
        <td class="num">${r[6] ?? "—"}</td>
        <td class="num">${r[7] ?? "—"}</td>
      </tr>`;
    })
    .join("");
  $("#sat-table").innerHTML =
    `<thead><tr><th>名称</th><th>NORAD</th><th>星座</th><th>发射日期</th><th>状态</th><th class="num">高度/km</th><th class="num">倾角/°</th></tr></thead>` +
    `<tbody>${body}</tbody>`;
  $$("#sat-table tbody tr").forEach((tr) =>
    tr.addEventListener("click", () => {
      state.satSelected = tr.dataset.id;
      $$("#sat-table tbody tr").forEach((x) => x.classList.toggle("selected", x.dataset.id === state.satSelected));
      showSatDetail(state.satSelected);
    })
  );
}

function showSatDetail(satId) {
  const r = state.sats.find((x) => x[0] === satId);
  if (!r) return;
  const c = state.summary.constellations.find((x) => x.id === r[3]);
  const today = Date.parse(state.meta.snapshot_date + "T00:00:00Z");
  const launch = Date.parse(r[4] + "T00:00:00Z");
  const end = r[5] ? Date.parse(r[5] + "T00:00:00Z") : today;
  const days = Math.round((end - launch) / 86400000);
  const status = r[5]
    ? `<span class="tag gone">已再入 ${r[5]}</span>`
    : `<span class="tag ok">在轨</span>`;

  $("#sat-detail").innerHTML = `
    <h4>${r[1]}</h4>
    <div class="sid">${r[0]} · NORAD ${r[2] ?? "—"} · ${c ? c.name_cn : "未归类"} ${status}</div>
    <div class="kv">
      <span class="k">星座</span><span>${c ? c.name_cn + " / " + c.name_en : "—"}</span>
      <span class="k">发射日期</span><span>${r[4]}</span>
      <span class="k">再入日期</span><span>${r[5] || "—"}</span>
      <span class="k">在轨天数</span><span>${fmt(days)} 天</span>
      <span class="k">当前高度</span><span>${r[6] ?? "—"} km（GP 优先，缺失回退 SATCAT）</span>
      <span class="k">倾角</span><span>${r[7] ?? "—"}°</span>
      <span class="k">GP 历元</span><span>${r[9] || "—"}</span>
      <span class="k">壳层</span><span>${r[8] || "不在定义壳层内"}</span>
    </div>
    <div class="lifecycle">
      <div class="track">
        <i style="width:100%"></i>
        <span class="pt" style="left:0"></span>
        <span class="pt end" style="left:100%"></span>
      </div>
      <div class="labels"><span>发射 ${r[4]}</span><span>${r[5] ? "再入 " + r[5] : "今 " + state.meta.snapshot_date}</span></div>
    </div>`;
}

/* ------------------------------------------------------------------ */
/* 交互                                                                */
/* ------------------------------------------------------------------ */

function activateTab(name) {
  $$(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
  $$(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === "tab-" + name));

  if (!state.rendered[name]) {
    state.rendered[name] = true;
    if (name === "compare") renderCompare();
    else if (name === "constellation") renderConstellation();
    else if (name === "satellite") renderSatellite().then(resizeVisible).catch(showError);
  }
  resizeVisible();
}

function bindTabs() {
  $$(".tab").forEach((t) => t.addEventListener("click", () => activateTab(t.dataset.tab)));
}

function resizeVisible() {
  requestAnimationFrame(() => {
    Object.values(charts).forEach((c) => c && c.resize());
  });
}

function bindResize() {
  window.addEventListener("resize", debounce(() => Object.values(charts).forEach((c) => c && c.resize()), 120));
}

function debounce(fn, ms) {
  let t;
  return (...args) => {
    clearTimeout(t);
    t = setTimeout(() => fn(...args), ms);
  };
}

function showError(e) {
  console.error(e);
  const box = document.createElement("div");
  box.style.cssText = "padding:12px;color:#f87171;font-size:12px;white-space:pre-wrap";
  box.textContent = "渲染失败：" + (e && e.message ? e.message : e);
  document.body.appendChild(box);
}

boot().catch((e) => {
  console.error(e);
  $("#meta-line").textContent = "加载失败：" + e.message;
  document.body.insertAdjacentHTML(
    "beforeend",
    `<div style="padding:20px;color:#f87171">数据加载失败：${e.message}<br/>请先运行 <code>python -m sat_tracker run</code> 生成数据。
     <pre style="color:#8fa3bf;font-size:11px;white-space:pre-wrap">${e.stack || ""}</pre></div>`
  );
});
