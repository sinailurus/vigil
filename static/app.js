/* ============================================================
 * Vigil 前端逻辑：无依赖、无构建。
 * 视图 = 总览 / 趋势 / 分区 / 设置；数据只来自 /api/*。
 * 选择器一律在容器内 querySelector，不用全局同名类选择（防跨组件污染）。
 * ============================================================ */
"use strict";

const $ = (s, r) => (r || document).querySelector(s);
const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));

const state = {
  view: "overview", ov: null, fails: 0, timer: null, viewTimer: null,
  tr: { range: "24h", mode: "w", stack: false, data: null },
  set: null, setSaveTimer: null,
};
const TITLES = { overview: "总览", trends: "趋势", partitions: "分区", procio: "写入来源", ptguide: "分区说明", settings: "设置" };
const ROLE_SUBS = { boot: "引导区", swap: "内存换出落点", logs: "系统/应用日志落点",
  system: "系统区 · 配置与容器数据落点", data: "用户数据" };
const PART_COLORS = ["#8fd3ff", "#cdeaff", "#a3b7cb", "#7f93a8", "#61748a", "#4a5b6e"];
const KIND_LABELS = { boot: "开机", firmware: "固件", tier: "档位", pre_eol: "预警", threshold: "阈值", sampler: "采样器" };

/* ---------- 格式化（契约：GB=1e9；<1 GB 显 MB；<20 GB 一位小数；<1000 GB 取整；其余 TB） ---------- */
function fmtGb(gb) {
  if (gb == null || isNaN(gb)) return "--";
  if (gb < 1) return Math.round(gb * 1000) + " MB";
  if (gb < 20) return gb.toFixed(1) + " GB";
  if (gb < 1000) return Math.round(gb) + " GB";
  return (gb / 1000).toFixed(1) + " TB";
}
const fmtBytes = b => fmtGb(b == null ? null : b / 1e9);
function fmtRateMbDay(v) {
  if (v == null || isNaN(v)) return "--";
  if (v < 1000) return Math.round(v) + " MB/天";
  return fmtGb(v / 1000).replace(" GB", " GB/天").replace(" TB", " TB/天");
}
function fmtDur(s) {
  if (s == null || isNaN(s)) return "--";
  const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
  if (d > 0) return d + " 天 " + h + " 小时";
  if (h > 0) return h + " 小时 " + m + " 分";
  return m + " 分";
}
const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const partName = dev => {
  if (!dev) return "--";
  if (dev.indexOf("boot") >= 0) return dev.replace("mmcblk0", "");
  return "p" + dev.slice(-1);
};
const fmtFw = v => {
  if (!v) return "--";
  const n = parseInt(v, 16);
  return isFinite(n) ? "rev " + n : v;
};

/* ---------- API ---------- */
async function api(path, opts) {
  const r = await fetch(path, Object.assign({ cache: "no-store" }, opts));
  let d = {};
  try { d = await r.json(); } catch (e) { /* 非 JSON 响应走错误分支 */ }
  if (!r.ok) throw new Error(d.error || ("HTTP " + r.status));
  return d;
}

/* ---------- toast / 弹窗 / 确认 ---------- */
function toast(msg) {
  const root = $("#toast-root");
  const t = document.createElement("div");
  t.className = "toast";
  t.textContent = msg;
  root.appendChild(t);
  setTimeout(() => t.remove(), 2400);
}

function closeModal() {
  const m = $(".c-mask");
  if (m) m.remove();
}

function openModal(title, bodyHTML, opts) {
  closeModal();
  const root = $("#modal-root");
  const mask = document.createElement("div");
  mask.className = "c-mask" + (opts && opts.confirm ? " c-confirm" : "");
  mask.innerHTML =
    '<div class="c-modal">' +
    '<div class="modal-head"><h3>' + esc(title) + '</h3><button type="button" class="modal-x" data-close aria-label="关闭">✕</button></div>' +
    '<div class="body">' + bodyHTML + "</div></div>";
  root.appendChild(mask);
  mask.addEventListener("click", e => { if (e.target === mask || e.target.closest("[data-close]")) closeModal(); });
  return mask;
}

function appConfirm(opt) {
  return new Promise(resolve => {
    const body = (opt.text ? "<p>" + esc(opt.text) + "</p>" : "") +
      (opt.requireText ? '<input class="inp" id="confirm-word" style="width:100%;text-align:left;margin-top:10px" placeholder="输入「' + esc(opt.requireText) + '」后可确认">' : "") +
      '<div class="c-btns"><button type="button" class="btn ghost" data-x="no">取消</button><button type="button" class="btn" data-x="ok"' +
      (opt.requireText ? " disabled" : "") + (opt.danger ? ' style="color:#ffb9b0;border-color:rgba(226,114,110,.4)"' : "") + ">" + esc(opt.okText || "确定") + "</button></div>";
    const mask = openModal(opt.title || "请确认", body, { confirm: true });
    const done = v => { mask.remove(); resolve(v); };
    mask.addEventListener("click", e => {
      const b = e.target.closest("[data-x]");
      if (b) done(b.dataset.x === "ok");
      else if (e.target === mask) done(false);
    });
    if (opt.requireText) {
      const w = $("#confirm-word", mask);
      w.addEventListener("input", () => { $("button[data-x=ok]", mask).disabled = w.value !== opt.requireText; });
      w.focus();
    }
  });
}

/* ---------- 迷你图表（内联 SVG 字符串） ---------- */
function chartLollipop(level) {
  let s = "";
  for (let i = 0; i < 11; i++) {
    const x = 10 + i * 28, on = i === level - 1;
    s += '<line x1="' + x + '" y1="40" x2="' + x + '" y2="' + (on ? 10 : 26) +
      '" stroke="' + (on ? "#8fd3ff" : "rgba(255,255,255,.16)") + '" stroke-width="' + (on ? 1.6 : 1.2) + '" stroke-linecap="round"/>';
    if (on) s += '<circle cx="' + x + '" cy="10" r="6" fill="rgba(143,211,255,.22)"/>';
    s += '<circle cx="' + x + '" cy="' + (on ? 10 : 26) + '" r="' + (on ? 3.4 : 2) +
      '" fill="' + (on ? "#8fd3ff" : "rgba(255,255,255,.30)") + '"/>';
  }
  s += '<line x1="4" y1="40.5" x2="296" y2="40.5" stroke="rgba(255,255,255,.09)"/>';
  return s;
}

function chartGauge(eol) {
  const cx = 150, cy = 44, r = 34;
  const arc = (a0, a1) => {
    const p = a => [cx + r * Math.cos(a), cy + r * Math.sin(a)];
    const u = p(a0), v = p(a1);
    return "M" + u[0].toFixed(1) + " " + u[1].toFixed(1) + " A" + r + " " + r + " 0 0 1 " + v[0].toFixed(1) + " " + v[1].toFixed(1);
  };
  const frac = eol === 1 ? 0.15 : eol === 2 ? 0.85 : eol === 3 ? 0.97 : 0;
  let s = '<path d="' + arc(Math.PI, 2 * Math.PI) + '" stroke="rgba(255,255,255,.11)" stroke-width="6" fill="none" stroke-linecap="round"/>';
  if (frac > 0) s += '<path d="' + arc(Math.PI, Math.PI + Math.PI * frac) + '" stroke="#8fd3ff" stroke-width="6" fill="none" stroke-linecap="round"/>';
  [["0%", 0], ["80%", .8], ["90%", 1]].forEach(t => {
    const a = Math.PI + Math.PI * t[1];
    const x = cx + (r + 12) * Math.cos(a), y = cy + (r + 12) * Math.sin(a) + 3;
    s += '<text x="' + x + '" y="' + y + '" fill="#8492a4" font-size="9" text-anchor="middle">' + t[0] + "</text>";
  });
  return s;
}

function chartArea(values) {
  const W = 300, H = 54;
  if (!values || values.length < 2) return '<line x1="4" y1="' + (H - 6) + '" x2="' + (W - 4) + '" y2="' + (H - 6) + '" stroke="rgba(255,255,255,.09)"/>';
  const max = Math.max.apply(null, values) || 1e-9;
  const pts = values.map((v, i) => [i * (W / (values.length - 1)), H - 6 - (v / max) * (H - 16)]);
  const d = pts.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join(" ");
  const l = pts[pts.length - 1];
  return '<defs><linearGradient id="ga' + Date.now() % 1e6 + '" x1="0" y1="0" x2="0" y2="1">' +
    '<stop offset="0" stop-color="#8fd3ff" stop-opacity=".26"/><stop offset="1" stop-color="#8fd3ff" stop-opacity="0"/></linearGradient></defs>' +
    '<path d="' + d + " L" + W + " " + H + " L0 " + H + ' Z" fill="url(#ga' + Date.now() % 1e6 + ')"/>' +
    '<path d="' + d + '" stroke="#8fd3ff" stroke-width="1.6" fill="none" stroke-linejoin="round"/>' +
    '<circle cx="' + l[0] + '" cy="' + l[1] + '" r="3" fill="#fff"/>';
}

function chartLineDotted(values) {
  const W = 300, H = 54;
  let s = "";
  for (let i = 1; i < 4; i++) s += '<line x1="0" y1="' + i * 13.5 + '" x2="' + W + '" y2="' + i * 13.5 + '" stroke="rgba(255,255,255,.07)" stroke-dasharray="2 4"/>';
  if (!values || values.length < 2) return s;
  const max = Math.max.apply(null, values) || 1e-9;
  const pts = values.map((v, i) => [i * (W / (values.length - 1)), H - 4 - (v / max) * (H - 10)]);
  const d = pts.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join(" ");
  s += '<path d="' + d + '" stroke="#8fd3ff" stroke-width="1.6" fill="none" stroke-linejoin="round"/>';
  pts.forEach((p, i) => {
    if (i % 4 === 0) s += '<circle cx="' + p[0] + '" cy="' + p[1] + '" r="2" fill="#131e30" stroke="#8fd3ff" stroke-width="1.2"/>';
  });
  const l = pts[pts.length - 1];
  s += '<circle cx="' + l[0] + '" cy="' + l[1] + '" r="5" fill="rgba(143,211,255,.30)"/>';
  s += '<circle cx="' + l[0] + '" cy="' + l[1] + '" r="2.4" fill="#fff"/>';
  return s;
}

function chartRing(items) {
  const cx = 90, cy = 90, radii = [74, 56, 38];
  let s = "";
  radii.forEach((r, i) => {
    const it = items[i];
    const C = 2 * Math.PI * r;
    s += '<circle cx="' + cx + '" cy="' + cy + '" r="' + r + '" fill="none" stroke="rgba(255,255,255,.08)" stroke-width="13"/>';
    const frac = Math.min(1, Math.max(0, it ? it.pct / 100 : 0));
    if (frac > 0) s += '<circle cx="' + cx + '" cy="' + cy + '" r="' + r + '" fill="none" stroke="' + PART_COLORS[i] +
      '" stroke-width="13" stroke-linecap="round" stroke-dasharray="' + (C * frac).toFixed(1) + " " + C.toFixed(1) +
      '" transform="rotate(-90 ' + cx + " " + cy + ')"/>';
  });
  return s;
}

function chartBars(values) {
  const W = 420, base = 116, n = values.length;
  if (!n) return '<line x1="4" y1="' + (base + .5) + '" x2="' + (W - 4) + '" y2="' + (base + .5) + '" stroke="rgba(255,255,255,.10)"/>';
  const gap = (W - 16) / n, bw = Math.max(3, Math.min(9, gap * 0.5));
  const max = Math.max.apply(null, values) || 1e-9;
  let s = "";
  values.forEach((v, i) => {
    const h = Math.max(2, v / max * 100);
    const x = 8 + i * gap + (gap - bw) / 2, today = i === n - 1;
    s += '<rect class="cb" data-i="' + i + '" x="' + x.toFixed(1) + '" y="' + (base - h).toFixed(1) + '" width="' + bw + '" height="' + h.toFixed(1) +
      '" rx="3" fill="' + (today ? "#8fd3ff" : "rgba(143,211,255,.62)") + '"/>';
    if (today) s += '<circle cx="' + (x + bw / 2).toFixed(1) + '" cy="' + (base - h - 7).toFixed(1) + '" r="2.4" fill="#fff"/>';
  });
  s += '<line x1="4" y1="' + (base + .5) + '" x2="' + (W - 4) + '" y2="' + (base + .5) + '" stroke="rgba(255,255,255,.10)"/>';
  // 透明命中列：与趋势页同款点读交互
  values.forEach((v, i) => {
    const x = 8 + i * gap;
    s += '<rect class="cbhit" data-i="' + i + '" x="' + x.toFixed(1) + '" y="0" width="' + gap.toFixed(1) +
      '" height="124" fill="transparent"/>';
  });
  return s;
}

function drawTrendChart(el, d, opts) {
  const W = 600, H = 180, padL = 6, padR = 6, base = H - 12;
  const pts = d.points || [];
  if (!pts.length) { el.innerHTML = ""; trendCtx = null; return; }
  let grid = "";
  for (let i = 1; i < 4; i++) grid += '<line x1="0" y1="' + (i * H / 4).toFixed(1) + '" x2="' + W + '" y2="' + (i * H / 4).toFixed(1) + '" stroke="rgba(255,255,255,.06)" stroke-dasharray="2 5"/>';
  grid += '<line x1="0" y1="' + (base + .5) + '" x2="' + W + '" y2="' + (base + .5) + '" stroke="rgba(255,255,255,.10)"/>';
  let body = "";
  if (d.range === "10m") {
    trendCtx = null;
    const vals = pts.map(p => opts.mode === "w" ? p.gb_w : p.gb_r);
    const max = Math.max.apply(null, vals) || 1e-9;
    const pp = vals.map((v, i) => [i * (W / Math.max(vals.length - 1, 1)), base - (v / max) * (H - 24)]);
    const dd = pp.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join(" ");
    body = '<path d="' + dd + '" stroke="#8fd3ff" stroke-width="1.6" fill="none"/><circle cx="' + pp[pp.length - 1][0] + '" cy="' + pp[pp.length - 1][1] + '" r="2.6" fill="#fff"/>';
  } else {
    const stackOn = opts.stack && pts.some(p => p.parts && Object.keys(p.parts).length);
    let devs = [];
    if (stackOn) {
      const totals = {};
      pts.forEach(p => { Object.keys(p.parts).forEach(k => { totals[k] = (totals[k] || 0) + p.parts[k]; }); });
      devs = Object.keys(totals).sort((a, b) => totals[b] - totals[a]);
    }
    const totals = pts.map(p => stackOn ? devs.reduce((s, k) => s + (p.parts[k] || 0), 0)
      : (opts.mode === "w" ? p.gb_w : p.gb_r));
    const max = Math.max.apply(null, totals) || 1e-9;
    const n = pts.length, step = (W - padL - padR) / n;
    const bw = Math.max(1.5, Math.min(10, step * 0.62));
    pts.forEach((p, i) => {
      const x = padL + i * step + (step - bw) / 2;
      if (stackOn) {
        let y = base;
        devs.forEach((k, di) => {
          const v = p.parts[k] || 0;
          const hh = v / max * (H - 24);
          y -= hh;
          body += '<rect class="tb" data-i="' + i + '" x="' + x.toFixed(1) + '" y="' + y.toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + Math.max(hh, 0).toFixed(1) +
            '" fill="' + PART_COLORS[di % PART_COLORS.length] + '" opacity="' + (di === 0 ? 1 : .8) + '"/>';
        });
      } else {
        const hh = Math.max(1.5, totals[i] / max * (H - 24));
        body += '<rect class="tb" data-i="' + i + '" x="' + x.toFixed(1) + '" y="' + (base - hh).toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + hh.toFixed(1) +
          '" rx="' + (bw > 4 ? 2 : 0) + '" fill="rgba(143,211,255,.68)"/>';
      }
    });
    // 透明命中列：占满整列宽×全图高（HIG 44pt 目标），视觉柱不动
    pts.forEach((p, i) => {
      const t = dtLabel(p.t);
      body += '<rect class="thit" data-i="' + i + '" x="' + (padL + i * step).toFixed(1) + '" y="0" width="' + step.toFixed(1) +
        '" height="' + H + '" role="button" aria-label="' + esc((d.range === "24h" ? t : t.split(" ")[0]) + " " + fmtGb(totals[i])) + '"/>';
    });
    // A 案：读数进 .xl 固定行，图上只留虚线参考线，柱子零遮挡
    body += '<line id="tr-guide" class="tguide" x1="0" y1="0" x2="0" y2="' + (base + 4) + '" visibility="hidden"/>';
    trendCtx = { el, pts, totals, devs, stackOn, mode: opts.mode, range: d.range, max, sel: -1,
      n, step, bw, padL, base, capDefault: null };
  }
  el.innerHTML = grid + body;
}

let trendCtx = null;

function trendReadout(ctx, i) {
  const p = ctx.pts[i];
  const t = dtLabel(p.t);
  const date = ctx.range === "24h" ? t : t.split(" ")[0];
  let left = '<span class="rdate">' + esc(date) + '</span><span class="rval num">' + fmtGb(ctx.totals[i]) + '</span>';
  let right;
  if (ctx.stackOn && ctx.devs.length) {
    right = '<span>' + ctx.devs.map((k, di) =>
      '<i class="dot" style="background:' + PART_COLORS[di % PART_COLORS.length] + '"></i>' + esc(k) + " " +
      (p.parts[k] || 0).toFixed(2)).join("") + "</span>";
  } else {
    right = '<span>' + (ctx.mode === "w" ? "写入" : "读取") + "</span>";
  }
  return left + right;
}

function trendGuide(ctx, i) {
  const g = ctx.el.querySelector("#tr-guide");
  if (!g) return;
  const x = ctx.padL + i * ctx.step + (ctx.step - ctx.bw) / 2 + ctx.bw / 2;
  const top = ctx.base - Math.max(1.5, ctx.totals[i] / ctx.max * (ctx.base - 12)) - 6;
  g.setAttribute("x1", x.toFixed(1)); g.setAttribute("x2", x.toFixed(1));
  g.setAttribute("y1", Math.max(0, top).toFixed(1));
  g.setAttribute("visibility", "visible");
}

function trendClear() {
  const ctx = trendCtx; if (!ctx || ctx.sel === -1) return;
  ctx.sel = -1;
  ctx.el.querySelectorAll(".tb").forEach(b => b.classList.remove("dim", "sel"));
  const g = ctx.el.querySelector("#tr-guide");
  if (g) g.setAttribute("visibility", "hidden");
  $("#tr-cap").textContent = ctx.capDefault || "";
}

function trendSelect(i) {
  const ctx = trendCtx; if (!ctx) return;
  const cap = $("#tr-cap");
  if (!ctx.capDefault) ctx.capDefault = cap.textContent;
  if (ctx.sel === i) { trendClear(); return; }
  ctx.sel = i;
  ctx.el.querySelectorAll(".tb").forEach(b => {
    const mine = b.dataset.i == i;
    b.classList.toggle("dim", !mine);
    b.classList.toggle("sel", mine);
  });
  trendGuide(ctx, i);
  cap.innerHTML = trendReadout(ctx, i);
}

(function wireTrendTap() {
  const el = $("#tr-chart");
  el.addEventListener("click", e => {
    const t = e.target.closest(".thit");
    if (!t) { trendClear(); return; }
    trendSelect(+t.dataset.i);
  });
  el.addEventListener("mouseover", e => {
    const t = e.target.closest(".thit");
    if (!t || !trendCtx || trendCtx.sel !== -1) return;
    const ctx = trendCtx;
    if (!ctx.capDefault) ctx.capDefault = $("#tr-cap").textContent;
    trendGuide(ctx, +t.dataset.i);
    $("#tr-cap").innerHTML = trendReadout(ctx, +t.dataset.i);
  });
  el.addEventListener("mouseout", e => {
    if (!e.target.closest(".thit") || !trendCtx || trendCtx.sel !== -1) return;
    $("#tr-cap").textContent = trendCtx.capDefault || "";
    const g = trendCtx.el.querySelector("#tr-guide");
    if (g) g.setAttribute("visibility", "hidden");
  });
  document.addEventListener("click", e => {
    if (!e.target.closest("#tr-chart")) trendClear();
  });
})();

function drawCum(el, points) {
  const W = 300, H = 90;
  if (!points || points.length < 2) {
    el.innerHTML = '<line x1="4" y1="' + (H - 6) + '" x2="' + (W - 4) + '" y2="' + (H - 6) + '" stroke="rgba(255,255,255,.09)"/>';
    return;
  }
  const vals = points.map(p => p.gb);
  const max = Math.max.apply(null, vals) || 1e-9;
  const pts = vals.map((v, i) => [i * (W / (vals.length - 1)), H - 6 - (v / max) * (H - 16)]);
  const d = pts.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + " " + p[1].toFixed(1)).join(" ");
  const l = pts[pts.length - 1];
  el.innerHTML = '<defs><linearGradient id="gc" x1="0" y1="0" x2="0" y2="1">' +
    '<stop offset="0" stop-color="#8fd3ff" stop-opacity=".24"/><stop offset="1" stop-color="#8fd3ff" stop-opacity="0"/></linearGradient></defs>' +
    '<path d="' + d + " L" + W + " " + H + " L0 " + H + ' Z" fill="url(#gc)"/>' +
    '<path d="' + d + '" stroke="#8fd3ff" stroke-width="1.6" fill="none"/>' +
    '<circle cx="' + l[0] + '" cy="' + l[1] + '" r="3" fill="#fff"/>';
}

const dtLabel = ts => {
  const d = new Date(ts * 1000);
  const p = n => String(n).padStart(2, "0");
  return (d.getMonth() + 1) + "-" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes());
};

/* ---------- 总览 ---------- */
function scenarioTable(sc) {
  if (!sc || !sc.cells) return "";
  let h = '<table class="sc-table num"><tr><th>P/E \\ 写放大</th>';
  sc.waf.forEach(w => { h += "<th>" + w + "</th>"; });
  h += "</tr>";
  sc.pe.forEach(pe => {
    h += "<tr><th>" + pe + "</th>";
    sc.waf.forEach(w => {
      const c = sc.cells.find(x => x.pe === pe && x.waf === w) || {};
      const cur = sc.current && sc.current.pe === pe && sc.current.waf === w;
      h += '<td class="' + (cur ? "cur" : "") + '"><b>' + (c.years != null ? c.years + " 年" : "--") +
        '</b><span>' + (c.budget_tb != null ? c.budget_tb + " TB 预算" : "") + "</span></td>";
    });
    h += "</tr>";
  });
  h += '</table><div class="sc-note">仅作情景参考：档位是主控估算，主机写入不等于芯片实际擦写。</div>';
  return h;
}

function renderOverview(d) {
  state.ov = d;
  if (d.share_mode && !state.shareCleaned) {
    // 分享模式：写入来源页是宿主进程情报面，入口直接移除
    state.shareCleaned = true;
    $$('.sbtn[data-view="procio"],.tbtn[data-view="procio"]').forEach(b => b.remove());
  }
  $("#side-ver").textContent = d.version;
  $("#chip-device").textContent = (d.device.model || "未知机型") + " · 开机 " + fmtDur(d.device.uptime_s);

  const em = d.emmc;
  if (!em.present) {
    $("#ov-banner").hidden = false;
    $("#ov-banner").textContent = "未检测到直通的 eMMC 设备，本机可能是桥接或 SD 方案，暂不支持寿命读取；写入统计仍会记录块设备数据。";
    $(".kpis", $("#card-health")).style.display = "none";
  } else {
    $("#ov-banner").hidden = true;
    $(".kpis", $("#card-health")).style.display = "";
  }

  // KPI 1 磨损档位
  $("#ov-life").textContent = em.life_label || "--";
  const pill = $("#ov-life-pill");
  pill.className = "pill" + (em.status === "warn" ? " warn" : "");
  pill.innerHTML = "<i></i>" + (em.status === "normal" ? "正常" : em.status === "watch" ? "关注" : em.status === "warn" ? "警告" : "--");
  $("#ov-life-ab").textContent = em.life_a != null ? "A 0x0" + em.life_a + " · B 0x0" + em.life_b : "";
  $("#c-tier").innerHTML = chartLollipop(em.life_a);
  $("#ov-health-cap").textContent = "档位为开机读数 · 速率 " + (d.live.interval_s || 10) + " 秒刷新";

  // KPI 2 备用块
  $("#ov-eol").textContent = em.pre_eol_label || "--";
  $("#ov-eol-cap").textContent = em.pre_eol != null ?
    "pre_eol 0x0" + em.pre_eol + " · " + (em.pre_eol === 1 ? "消耗 < 80%" : em.pre_eol === 2 ? "已用 80%+" : "已用 90%+") : "";
  $("#c-gauge").innerHTML = chartGauge(em.pre_eol);

  // KPI 3 本次开机写入
  $("#ov-boot-w").textContent = fmtGb(d.boot.gb_w);
  $("#ov-boot-rate").textContent = d.boot.gb_per_day != null ? "折合 " + d.boot.gb_per_day.toFixed(1) + " GB/天" : "采样中";
  const mins = (d.recent_min || []).map(p => p.gb_w);
  $("#c-area").innerHTML = chartArea(mins.length ? mins : d.daily.days.map(x => x.gb).slice(-12));

  // KPI 4 实时写入速率
  const lp = d.live.points;
  $("#ov-rate").innerHTML = lp.length ? fmtRateMbDay(lp[lp.length - 1].mb_day_w).replace(/(MB|GB|TB)\/天/, '<small>$1/天</small>') : "--";
  $("#c-line").innerHTML = chartLineDotted(lp.map(p => p.mb_day_w));

  // 芯片档案
  $("#ov-life2").textContent = em.life_label || "--";
  $("#ov-name").textContent = em.name || "--";
  $("#ov-capacity").textContent = fmtBytes(em.capacity_bytes);
  $("#ov-date").textContent = em.date || "--";
  $("#ov-fw").textContent = fmtFw(em.fwrev);
  $("#ov-serial").textContent = em.serial_masked || "--";
  $("#ov-cum").textContent = fmtGb(d.cumulative.gb);
  $("#ov-rewrite").textContent = d.cumulative.sys_rewrite != null ? d.cumulative.sys_rewrite : "--";
  $("#ov-boots").textContent = d.device.boot_count;

  // 占比
  const parts = d.partitions || [];
  const active = parts.filter(p => p.gb_w > 0);
  $("#ov-part-cap").textContent = "本次开机 · 面板在线期间 · " + active.length + " 个分区有写入";
  $("#ov-total").innerHTML = fmtGb(d.boot.gb_w).replace(/(GB|MB|TB)/, "<small>$1</small>");
  const top = parts.slice(0, 3);
  $("#c-arc").innerHTML = chartRing(top);
  $("#ov-legend").innerHTML = top.map((p, i) =>
    '<li><i style="background:' + PART_COLORS[i] + '"></i><div><span class="n">' +
    esc(partName(p.dev)) + " · " + esc(p.role_label) +
    '</span><span class="s num">' + fmtGb(p.gb_w) + "</span></div><b class=\"num\">" + p.pct + "%</b></li>").join("") ||
    '<li><i style="background:rgba(255,255,255,.28)"></i><div><span class="n">暂无写入</span></div><b class="num">--</b></li>';
  $("#ov-hbars").innerHTML = top.map((p, i) =>
    '<div class="r"><span class="t">' + esc(partName(p.dev)) + " · " + esc(p.role_label) +
    '</span><span class="bar"><i style="width:' + Math.min(100, p.pct) + "%;background:" + PART_COLORS[i] +
    '"></i></span><span class="v num"><b>' + fmtGb(p.gb_w) + "</b>" + p.pct + "%</span></div>").join("");

  // 每日写入
  const days = d.daily.days || [];
  $("#ov-daily-cap").textContent = "近 " + d.daily.period_days + " 天 · 均 " +
    (d.daily.avg_gb != null ? d.daily.avg_gb.toFixed(1) : "--") + " GB/天";
  $("#c-bars").innerHTML = chartBars(days.map(x => x.gb));
  $("#c-bars")._days = days;
  if (!$("#c-bars")._bound) {
    $("#c-bars")._bound = true;
    $("#c-bars").addEventListener("click", e => {
      const barsEl = $("#c-bars");
      const daysRef = barsEl._days || [];
      const cap = $("#ov-daily-cap");
      const hit = e.target.closest(".cbhit");
      if (!hit || !daysRef.length) {
        barsEl.querySelectorAll(".cb").forEach(b => b.classList.remove("sel"));
        if (cap.dataset.def) cap.textContent = cap.dataset.def;
        return;
      }
      const i = +hit.dataset.i;
      if (!cap.dataset.def) cap.dataset.def = cap.textContent;
      const bars = barsEl.querySelectorAll(".cb");
      if (cap.dataset.sel !== "" && cap.dataset.sel == i) {
        cap.dataset.sel = "";
        bars.forEach(b => b.classList.remove("sel"));
        cap.textContent = cap.dataset.def;
        return;
      }
      cap.dataset.sel = i;
      bars.forEach((b, bi) => b.classList.toggle("sel", bi === i));
      cap.innerHTML = '<span class="rdate">' + esc(daysRef[i].date) + '</span><span class="rval num">' +
        fmtGb(daysRef[i].gb) + "</span>";
    });
  }
  $("#ov-xl").innerHTML = days.length ?
    [0, 0.25, 0.5, 0.75, 1].map(k => "<span>" + days[Math.round(k * (days.length - 1))].date.slice(5) + "</span>").join("") : "";
}

function showScenario() {
  const d = state.ov;
  if (!d || !d.scenarios) return;
  const isMobile = window.matchMedia("(max-width:760px)").matches;
  const html = scenarioTable(d.scenarios);
  if (isMobile) {
    openModal("情景估算", html);
  } else {
    const w = $("#ov-scenario");
    if (w.hidden) { w.innerHTML = html; w.hidden = false; $("#ov-detail-btn").textContent = "收起估算 ‹"; }
    else { w.hidden = true; $("#ov-detail-btn").textContent = "估算详情 ›"; }
  }
}

/* ---------- 写入来源 ---------- */
async function loadProcio() {
  const d = await api("/api/procio");
  const banner = $("#pi-banner");
  if (!d.cap_sys_ptrace) {
    banner.hidden = false;
    banner.innerHTML = "容器缺少 SYS_PTRACE 能力，读不到宿主进程写入明细（页面其余功能不受影响）。"
      + "compose 服务段加 <b>cap_add: [SYS_PTRACE]</b> 后重新部署（重建容器）；部署器吞掉配置就换 <b>privileged: true</b>。";
  } else {
    banner.hidden = true;
  }
  const nowRows = (d.latest && d.latest.rows) || [];
  const readerAge = d.proc_reader_ts ? Math.max(0, d.now - d.proc_reader_ts) : null;
  const rounds = d.proc_rounds || 0;
  const heart = readerAge != null
    ? (readerAge <= 300 ? "正常" : "停滞 " + readerAge + " 秒")
    : "未启动";
  $("#pi-now-cap").textContent = d.latest
    ? "最新采样窗 · " + Math.max(0, d.now - d.latest.ts) + " 秒前 · 合计 " + fmtGb((d.latest.total_mb || 0) / 1000) +
      " · 采样心跳 " + heart + "（第 " + rounds + " 轮）"
    : (readerAge != null
        ? "等待首轮差分 · 采样心跳 " + heart + "（第 " + rounds + " 轮）"
        : "等待首轮采样");
  renderProcioRows($("#pi-now"), nowRows);
  $("#pi-now-empty").hidden = !!d.latest && nowRows.length > 0;
  renderProcioRows($("#pi-24h"), d.top_24h || []);
  $("#pi-24h-cap").textContent = "合计 " + fmtGb((d.total_mb_24h || 0) / 1000) + " · 明细保留 2 天";
  $("#pi-24h-empty").hidden = (d.top_24h || []).length > 0;
}

function renderProcioRows(el, rows) {
  const max = Math.max.apply(null, rows.map(r => r.mb)) || 1e-9;
  el.innerHTML = rows.map(r =>
    '<div class="r"><span class="t">' + esc(r.comm) + '</span><span class="bar"><i style="width:' +
    Math.max(3, r.mb / max * 100).toFixed(1) + '%"></i></span><span class="v num">' +
    fmtGb(r.mb / 1000) + "</span></div>").join("");
}

/* ---------- 趋势 ---------- */
async function loadTrends() {
  const t = state.tr;
  const [tr, cal, ev, cum30] = await Promise.all([
    api("/api/trends?range=" + t.range),
    api("/api/calendar?days=90"),
    api("/api/events?limit=200"),
    // 累计曲线固定 30 天口径：短范围下累计线近似水平，没有信息量
    t.range === "30d" ? Promise.resolve(tr) : api("/api/trends?range=30d"),
  ]);
  drawTrendChart($("#tr-chart"), tr, { mode: t.mode, stack: t.stack });
  const modeName = t.mode === "w" ? "写入" : "读取";
  const rangeName = { "10m": "近 10 分钟", "24h": "近 24 小时", "30d": "近 30 天", "365d": "近 365 天" }[t.range];
  let cap = rangeName + " · 合计 " + fmtGb(tr.total_gb);
  if (tr.peak) cap += " · 峰值 " + esc(tr.peak.label) + " · " + fmtGb(tr.peak.gb);
  if (tr.avg_per_day != null) cap += " · 均 " + tr.avg_per_day.toFixed(1) + " GB/天";
  $("#tr-cap").textContent = cap;

  const cumNow = state.ov ? state.ov.cumulative : null;
  $("#tr-cum-big").textContent = cumNow ? fmtGb(cumNow.gb) : "--";
  $("#tr-cum-sub").textContent = cumNow ? "自 " + cumNow.since + " 部署起 · " + (state.ov.device.boot_count) + " 次开机" : "";
  drawCum($("#tr-cum"), cum30.cumulative);

  const days = cal.days || [];
  const max = Math.max.apply(null, days.map(x => x.gb)) || 1e-9;
  $("#tr-cal").innerHTML = days.map((x, i) => {
    const a = x.gb > 0 ? 0.15 + 0.85 * (x.gb / max) : 0;
    return '<div class="cc" role="button" tabindex="0" data-i="' + i + '" aria-label="' + esc(x.date) + '" style="' +
      (x.gb > 0 ? "background:rgba(143,211,255," + a.toFixed(2) + ")" : "") +
      '" title="' + x.date + " · " + x.gb.toFixed(1) + " GB · " + x.tier_label + '"></div>';
  }).join("");
  if (!$("#tr-cal")._bound) {
    $("#tr-cal")._bound = true;
    $("#tr-cal").addEventListener("click", e => {
      const c = e.target.closest(".cc");
      if (!c) return;
      calSelect(+c.dataset.i);
    });
  }
  function calSelect(i) {
    const blocks = $$("#tr-cal .cc");
    const cap = $("#tr-cal-cap");
    if (!cap.dataset.def) cap.dataset.def = cap.textContent;
    if (cap.dataset.sel !== "" && cap.dataset.sel == i) {
      cap.dataset.sel = "";
      blocks.forEach(b => b.classList.remove("sel"));
      cap.textContent = cap.dataset.def;
      return;
    }
    cap.dataset.sel = i;
    const x = days[i];
    blocks.forEach((b, bi) => b.classList.toggle("sel", bi === i));
    cap.innerHTML = '<span class="rdate">' + esc(x.date) + '</span><span class="rval num">' + x.gb.toFixed(1) +
      ' GB</span><span class="rdate">' + esc(x.tier_label) + "</span>";
  }
  $("#tr-cal-from").textContent = days.length ? days[0].date.slice(5) : "";
  $("#tr-cal-to").textContent = days.length ? days[days.length - 1].date.slice(5) : "";

  renderEvents(ev.events || []);
}

function renderEvents(events) {
  /* A 案（2026-12-17 拍板）：按天分组，今天展开、历史折叠；长详情点击展开（恒橙箭头）。 */
  const root = $("#tr-events");
  root.className = "ev-groups";
  if (!events.length) {
    root.innerHTML = '<div class="eg-empty cap">暂无事件</div>';
    return;
  }
  const dayKey = ts => {
    const d = new Date(ts * 1000), now = new Date();
    const same = d.toDateString() === now.toDateString();
    const yest = new Date(now); yest.setDate(now.getDate() - 1);
    if (same) return "今天";
    if (d.toDateString() === yest.toDateString()) return "昨天";
    return (d.getMonth() + 1) + "-" + d.getDate();
  };
  const groups = [];
  events.forEach(e => {
    const k = dayKey(e.ts);
    const g = groups[groups.length - 1];
    if (g && g.key === k) g.items.push(e);
    else groups.push({key: k, items: [e]});
  });
  root.innerHTML = groups.map((g, gi) => {
    const open = gi === 0 ? " open" : "";
    const items = g.items.map(e => {
      const hasD = e.detail ? " has-d" : "";
      const detail = e.detail
        ? '<div class="eg-detail">' + esc(e.detail) + "</div>" : "";
      const more = e.detail ? '<div class="eg-more">详情</div>' : "";
      return '<div class="eg-it' + hasD + '" data-has="' + (e.detail ? 1 : 0) + '">' +
        '<span class="pill">' + (KIND_LABELS[e.kind] || e.kind) + "</span>" +
        '<div><div class="x">' + esc(e.text) + "</div>" + more + detail + "</div>" +
        '<span class="t num">' + dtLabel(e.ts).split(" ")[1] + "</span></div>";
    }).join("");
    return '<div class="eg' + open + '"><div class="eg-h" role="button" tabindex="0">' +
      '<svg class="eg-chev" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M3 5l3 3 3-3"/></svg>' +
      "<b>" + g.key + '</b><span class="cnt">' + g.items.length + " 条</span><span class=\"line\"></span></div>" +
      '<div class="eg-items">' + items + "</div></div>";
  }).join("");
  root.querySelectorAll(".eg-h").forEach(h => {
    const flip = () => h.closest(".eg").classList.toggle("open");
    h.addEventListener("click", flip);
    h.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); flip(); } });
  });
  root.querySelectorAll(".eg-it.has-d").forEach(it => {
    it.addEventListener("click", () => it.classList.toggle("open"));
  });
}

/* ---------- 分区 ---------- */
function renderPartitions(d, ov) {
  const diskSize = d.disk.size_bytes || 1;
  const parts = d.rows.filter(r => r.kind === "part");
  $("#pt-map").innerHTML = parts.map(p => {
    const wpc = Math.max(0, Math.min(100, p.size_bytes / diskSize * 100));
    const heat = p.gb_w_boot > 0 ? Math.max(8, p.pct) : 0;
    return '<div class="pt-seg" style="width:' + wpc + '%" title="' + esc(p.dev) + " · " + fmtBytes(p.size_bytes) +
      '"><div class="fill"></div><div class="heat" style="width:' + heat + '%"></div></div>';
  }).join("");
  $("#pt-map-labels").innerHTML = parts.map(p =>
    '<span style="width:' + Math.max(0, Math.min(100, p.size_bytes / diskSize * 100)) + '%">' +
    esc(partName(p.dev)) + "</span>").join("");
  $("#pt-map-cap").textContent = "整盘 " + fmtBytes(d.disk.size_bytes) + " · 本次开机写入 " + fmtGb(d.disk.gb_w);

  $("#pt-cap").textContent = d.mounts_readable ? "" : "挂载表不可读，角色按内置表推断，可手动修正";
  $("#pt-table").innerHTML = '<table class="pt-tbl"><thead><tr>' +
    ["分区", "大小", "挂载", "角色", "本次开机写入", "近 30 天", "占比"].map(h => "<th>" + h + "</th>").join("") +
    "</tr></thead><tbody>" + d.rows.map(r => {
      const readOnly = ov && ov.share_mode;
      const roleBtn = r.kind === "boot" ? esc(r.role_label) :
        readOnly ? '<span class="role-txt' + (r.role === "unknown" ? " mut" : "") + '">' +
          esc(r.role === "unknown" ? "未标注" : r.role_label) + "</span>" :
        '<button type="button" class="role-btn' + (r.role_source === "override" ? " set" :
          r.role === "unknown" ? " unk" : "") + '" data-dev="' + esc(r.dev) + '">' +
          esc(r.role === "unknown" ? "未标注" : r.role_label) + "</button>";
      return "<tr>" +
        '<td class="num">' + esc(partName(r.dev)) + (r.kind === "boot" || ROLE_SUBS[r.role] ?
          '<span class="sub">' + esc(r.kind === "boot" ? "引导区" : ROLE_SUBS[r.role]) + "</span>" : "") + "</td>" +
        '<td class="num">' + fmtBytes(r.size_bytes) + "</td>" +
        '<td>' + esc(r.mount || "-") + '<span class="sub">' + esc(r.fs || "") + "</span></td>" +
        "<td>" + roleBtn + "</td>" +
        '<td class="num">' + fmtGb(r.gb_w_boot) + "</td>" +
        '<td class="num">' + fmtGb(r.gb_w_30d) + "</td>" +
        '<td><div class="pt-bar"><i style="width:' + Math.min(100, r.pct) + '%"></i></div><span class="sub num">' + r.pct + "%</span></td>" +
        "</tr>";
    }).join("") + "</tbody></table>";

  const sw = ov.swap;
  const pill = $("#pt-swap-pill");
  pill.className = "pill" + (sw.emmc_enabled ? " warn" : "");
  pill.innerHTML = "<i></i>" + (sw.emmc_enabled ? "建议关闭" : "eMMC 未承载 swap");
  ring($("#pt-ring-emmc"), $("#pt-ring-emmc-pct"), $("#pt-ring-emmc-sub"),
    sw.emmc_enabled ? sw.used_mb : 0, sw.emmc_enabled ? sw.total_mb : 0);
  ring($("#pt-ring-zram"), $("#pt-ring-zram-pct"), $("#pt-ring-zram-sub"),
    sw.zram_used_mb, sw.zram_total_mb);
  $("#pt-pswp").innerHTML = '<span class="nb">' + sw.pswpout_mb + " MB</span>";
  $("#pt-swap-cap").textContent = sw.emmc_enabled ? "swap 分区 " + esc(sw.dev) + " 落在 eMMC 上，会放大系统盘写入。" :
    "当前 swap 由 ZRAM 承担（内存压缩），不写 eMMC。";

  const info = ov.device;
  $("#pt-temp").textContent = info.temp_c != null ? info.temp_c + " °C" : "";
  const dirty = sw;
  $("#pt-host").innerHTML = [
    ["机型", info.model || "--"],
    ["系统", info.os || "系统版本未识别"],
    ["内核", info.kernel || "--"],
    ["开机次数", String(info.boot_count)],
    ["刷盘节奏", dirty.dirty_writeback_cs != null ? Math.round(dirty.dirty_writeback_cs / 100) + " 秒 / " + Math.round(dirty.dirty_expire_cs / 100) + " 秒" : "--"],
    ["脏页比例", dirty.dirty_ratio != null ? dirty.dirty_ratio + "% / " + dirty.dirty_background_ratio + "%" : "--"],
  ].map(r => "<li><span>" + r[0] + "</span><b>" + esc(r[1]) + "</b></li>").join("");
}

/* swap 双环：环心=占比，下弧小字=已用/总量（GB=1e9 契约外的 MB 直传） */
function ring(arc, pctEl, subEl, used, total) {
  const c = 2 * Math.PI * 41;
  const pct = total > 0 ? Math.min(100, Math.max(0, used / total * 100)) : 0;
  arc.setAttribute("stroke-dasharray", (pct / 100 * c).toFixed(1) + " " + c.toFixed(1));
  pctEl.textContent = total > 0 ? Math.round(pct) + "%" : "--";
  subEl.textContent = total > 0 ? used + " / " + total + " MB" : "";
}

async function loadPartitions() {
  const [d, ov] = await Promise.all([api("/api/partitions"), api("/api/overview")]);
  state.ov = ov;
  state.ptd = d;
  renderPartitions(d, ov);
}

/* 分区说明二级页：按角色组织，本机对应分区号从实测挂载数据回填 */
async function renderPtGuide() {
  if (!state.ptd) {
    try { state.ptd = await api("/api/partitions"); } catch (e) { /* 无数据时按无对应渲染 */ }
  }
  const rows = (state.ptd && state.ptd.rows) || [];
  const byRole = {};
  rows.forEach(r => { (byRole[r.role] = byRole[r.role] || []).push(partName(r.dev)); });
  ["boot", "system", "logs", "swap", "data"].forEach(role => {
    const sec = $("#pg-" + role);
    if (!sec) return;
    const devs = (byRole[role] || []).join(" / ");
    sec.hidden = !devs;
    const who = $("#pg-" + role + "-dev");
    if (who) who.textContent = devs ? "本机对应 " + devs : "";
  });
}

function openRoleModal(dev, current) {
  const opts = [["", "自动（按挂载推断）"], ["system", "系统区"], ["logs", "日志区"], ["swap", "交换分区"],
    ["boot", "启动区"], ["data", "数据区"], ["unknown", "未知"]];
  const html = '<div class="sel-list" style="display:block;position:static">' + opts.map(o =>
    '<div class="sel-item" data-v="' + o[0] + '">' + o[1] + "</div>").join("") + "</div>";
  const mask = openModal("分区角色 · " + partName(dev), html);
  mask.addEventListener("click", async e => {
    const it = e.target.closest(".sel-item");
    if (!it) return;
    try {
      await api("/api/partitions/roles", {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ [dev]: it.dataset.v }),
      });
      toast("角色已更新");
      closeModal();
      loadPartitions().catch(() => {});
    } catch (err) { toast(err.message); }
  });
}

/* ---------- 设置 ---------- */
function buildSelect(container, opts) {
  const cur = opts.items.find(x => String(x[0]) === String(opts.value));
  container.innerHTML = '<button type="button" class="sel-btn"><span>' + esc(cur ? cur[1] : "--") +
    '</span><span class="ar">▼</span></button><div class="sel-list">' +
    opts.items.map(i => '<div class="sel-item" data-v="' + esc(i[0]) + '" aria-selected="' +
      (String(i[0]) === String(opts.value)) + '">' + esc(i[1]) + "</div>").join("") + "</div>";
  container.classList.add("sel");
  container.setAttribute("data-value", opts.value);
  const btn = $(".sel-btn", container), list = $(".sel-list", container);
  btn.addEventListener("click", e => {
    e.stopPropagation();
    $$(".sel.open").forEach(x => { if (x !== container) x.classList.remove("open"); });
    container.classList.toggle("open");
  });
  list.addEventListener("click", e => {
    const it = e.target.closest(".sel-item");
    if (!it) return;
    container.classList.remove("open");
    container.setAttribute("data-value", it.dataset.v);
    $(".sel-btn span", container).textContent = it.textContent;
    $$(".sel-item", container).forEach(x => x.setAttribute("aria-selected", String(x === it)));
    opts.onChange(it.dataset.v);
  });
}
document.addEventListener("click", () => $$(".sel.open").forEach(x => x.classList.remove("open")));

function parseNumList(text, min, max, maxLen) {
  const arr = String(text).split(/[,，\s]+/).filter(Boolean).map(Number);
  if (!arr.length || arr.some(v => !isFinite(v) || v < min || v > max) || arr.length > maxLen) return null;
  return arr;
}

function scheduleSettingsSave() {
  clearTimeout(state.setSaveTimer);
  state.setSaveTimer = setTimeout(saveSettings, 400);
}

async function saveSettings() {
  const s = JSON.parse(JSON.stringify(state.set));
  s.scenario_pe = parseNumList($("#set-pe").value, 100, 100000, 5);
  s.scenario_waf = parseNumList($("#set-waf").value, 1, 50, 5);
  if (!s.scenario_pe || !s.scenario_waf) return;  // 输入未完成时不保存
  if (!s.scenario_pe.includes(Number($("#set-cur-pe").dataset.value)) ||
      !s.scenario_waf.includes(Number($("#set-cur-waf").dataset.value))) return;
  s.scenario_current = { pe: Number($("#set-cur-pe").dataset.value), waf: Number($("#set-cur-waf").dataset.value) };
  s.daily_gb_warn = Number($("#set-daily").value);
  s.hour_gb_warn = Number($("#set-hourly").value);
  try {
    const back = await api("/api/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(s) });
    state.set = back;
    toast("已保存");
  } catch (err) {
    toast(err.message);
    renderSettingsForm(state.set);
  }
}

function renderSettingsForm(s) {
  buildSelect($("#set-live"), { value: s.live_interval_s, items: [[5, "5 秒"], [10, "10 秒"], [15, "15 秒"], [30, "30 秒"], [60, "60 秒"]], onChange: v => { state.set.live_interval_s = Number(v); scheduleSettingsSave(); } });
  buildSelect($("#set-persist"), { value: s.persist_interval_s, items: [[30, "30 秒"], [60, "60 秒"], [120, "2 分钟"], [300, "5 分钟"]], onChange: v => { state.set.persist_interval_s = Number(v); scheduleSettingsSave(); } });
  buildSelect($("#set-idle"), { value: s.idle_interval_s, items: [[30, "30 秒"], [60, "60 秒"], [120, "2 分钟"], [300, "5 分钟"]], onChange: v => { state.set.idle_interval_s = Number(v); scheduleSettingsSave(); } });
  buildSelect($("#set-retain"), { value: s.retention_1m_days, items: [[0, "永久"], [1, "1 天"], [3, "3 天"], [7, "7 天"], [14, "14 天"], [30, "30 天"]], onChange: v => { state.set.retention_1m_days = Number(v); scheduleSettingsSave(); } });
  $("#set-pe").value = s.scenario_pe.join(", ");
  $("#set-waf").value = s.scenario_waf.join(", ");
  buildSelect($("#set-cur-pe"), { value: s.scenario_current.pe, items: s.scenario_pe.map(v => [v, "P/E " + v]), onChange: () => scheduleSettingsSave() });
  buildSelect($("#set-cur-waf"), { value: s.scenario_current.waf, items: s.scenario_waf.map(v => [v, "写放大 " + v]), onChange: () => scheduleSettingsSave() });
  $("#set-daily").value = s.daily_gb_warn;
  $("#set-hourly").value = s.hour_gb_warn;
}

async function loadSettingsView() {
  const s = await api("/api/settings");
  state.set = s;
  renderSettingsForm(s);
  if (state.ov && state.ov.share_mode) {
    $$("#view-settings .set-group").forEach(g => { g.hidden = true; });
    $("#set-share-note").hidden = false;
    return;
  }
  if (!$("#set-pe")._bound) {
    $("#set-pe")._bound = $("#set-waf")._bound = true;
    ["set-pe", "set-waf", "set-daily", "set-hourly"].forEach(id =>
      $("#" + id).addEventListener("change", scheduleSettingsSave));
    $("#set-wall-up").addEventListener("click", () => $("#set-wall-file").click());
    $("#set-wall-file").addEventListener("change", async e => {
      const f = e.target.files[0];
      if (!f) return;
      const fd = new FormData();
      fd.append("file", f);
      try {
        await api("/api/wallpaper", { method: "POST", body: fd });
        applyWallpaper();
        toast("壁纸已更新");
      } catch (err) { toast(err.message); }
      e.target.value = "";
    });
    $("#set-wall-reset").addEventListener("click", async () => {
      try { await api("/api/wallpaper", { method: "DELETE" }); applyWallpaper(); toast("已恢复内置壁纸"); }
      catch (err) { toast(err.message); }
    });
    $("#set-clear").addEventListener("click", async () => {
      const ok = await appConfirm({ title: "清空历史数据", danger: true, okText: "清空", requireText: "清空",
        text: "将删除全部写入历史、日汇总与健康事件，设置保留。此操作不可恢复。" });
      if (!ok) return;
      try { await api("/api/history", { method: "DELETE" }); toast("历史已清空"); }
      catch (err) { toast(err.message); }
    });
    if (state.ov && state.ov.share_mode) {
      const row = $("#set-clear").closest(".set-row");
      if (row) row.hidden = true;
    }
  }
  const ov = state.ov || await api("/api/overview").catch(() => null);
  if (ov) {
    state.ov = ov;
    $("#about-id").textContent = "Vigil " + ov.version;
    $("#about-foot").innerHTML =
      "Copyright (c) 2026 sinailurus。以 MIT 许可发布，源码可自由使用与分发。<br>寄存器读数为主控估算，不作为保修凭证；面板离线期间的写入不计入累计。";
  }
}

function applyWallpaper() {
  fetch("/api/settings", { cache: "no-store" }).then(r => r.json()).then(s => {
    document.querySelector(".bg").style.backgroundImage =
      s.wallpaper === "user" ? 'url(/bg/user.jpg?t=' + Date.now() + ")" : "";
  }).catch(() => {});
}

/* ---------- 路由与轮询 ---------- */
function setView(v) {
  if (v === "procio" && state.ov && state.ov.share_mode) v = "overview";  // 分享模式无此页
  state.view = v;
  $$(".view").forEach(el => { el.hidden = el.id !== "view-" + v; });
  $$("[data-view]").forEach(b => b.classList.toggle("on", b.dataset.view === v));
  $("#page-title").textContent = TITLES[v] || v;
  clearTimeout(state.viewTimer);
  const load = { overview: null, trends: loadTrends, partitions: loadPartitions, procio: loadProcio, ptguide: renderPtGuide, settings: loadSettingsView }[v];
  if (load) load().catch(e => toast(e.message));
  if (v !== "overview") state.viewTimer = setTimeout(() => { if (state.view === v && load) load().catch(() => {}); }, 60000);
}

async function loop() {
  try {
    const d = await api("/api/overview");
    state.fails = 0;
    const live = $("#live");
    live.classList.remove("off");
    $("#live-text").textContent = (d.live.interval_s || 10) + " 秒刷新";
    renderOverview(d);
    state.timer = setTimeout(loop, 10000);
  } catch (e) {
    state.fails++;
    $("#live").classList.add("off");
    $("#live-text").textContent = state.fails >= 3 ? "连接中断 · 60 秒后重试" : "重试中";
    state.timer = setTimeout(loop, state.fails >= 3 ? 60000 : 10000);
  }
}

function route() {
  const v = (location.hash || "#overview").replace("#", "");
  setView(TITLES[v] ? v : "overview");
}

function init() {
  $$("[data-view]").forEach(b => b.addEventListener("click", () => { location.hash = b.dataset.view; }));
  window.addEventListener("hashchange", route);
  $("#ov-detail-btn").addEventListener("click", showScenario);
  $("#ov-life2").addEventListener("click", showScenario);
  $("#ov-life").addEventListener("click", () => {
    if (window.matchMedia("(max-width:760px)").matches) showScenario();
  });
  $("#pt-table").addEventListener("click", e => {
    const b = e.target.closest(".role-btn");
    if (b) openRoleModal(b.dataset.dev, b.textContent.trim());
  });
  $("#pt-guide-btn").addEventListener("click", () => { location.hash = "ptguide"; });
  $("#ptg-back").addEventListener("click", () => { location.hash = "partitions"; });
  $$("#tr-range button").forEach(b => b.addEventListener("click", () => {
    state.tr.range = b.dataset.v;
    $$("#tr-range button").forEach(x => x.classList.toggle("on", x === b));
    loadTrends().catch(err => toast(err.message));
  }));
  $$("#tr-mode button").forEach(b => b.addEventListener("click", () => {
    state.tr.mode = b.dataset.v;
    $$("#tr-mode button").forEach(x => x.classList.toggle("on", x === b));
    loadTrends().catch(err => toast(err.message));
  }));
  $("#tr-stack").addEventListener("click", () => {
    state.tr.stack = !state.tr.stack;
    $("#tr-stack").classList.toggle("on", state.tr.stack);
    loadTrends().catch(err => toast(err.message));
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) { clearTimeout(state.timer); loop(); }
  });
  applyWallpaper();
  route();
  loop();
}

init();
