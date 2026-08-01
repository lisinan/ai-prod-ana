/* AI 产业链投研系统 — 前端 SPA（原生 JS，无需构建，离网可加载） */
const STRATS = ["composite", "potential", "bottleneck", "capacity", "rebound"];
const STRAT_NAME = { composite: "综合评分", potential: "潜力挖掘", bottleneck: "卡脖子受益", capacity: "扩产利好", rebound: "超跌修复" };

const $ = (s, r = document) => r.querySelector(s);
const app = $("#app");

async function api(path, opts) {
  const res = await fetch(path, opts);
  if (!res.ok) {
    // 后端错误体优先解析为 JSON（{error, ...}），取其 error 字段作为可读文案；
    // 解析失败则回退到原始文本。这样 /api/compare 等接口的「未找到可对比的公司」
    // 之类结构化错误能直接、友好地展示给用户，而非一大段原始响应。
    let msg = await res.text();
    try { const j = JSON.parse(msg); if (j && j.error) msg = j.error; } catch (e) {}
    throw new Error(msg);
  }
  return res.json();
}
function chg(x) {
  if (x == null || isNaN(x)) return '<span class="muted">-</span>';
  return `<span class="${x >= 0 ? "up" : "down"}">${x >= 0 ? "+" : ""}${Number(x).toFixed(2)}%</span>`;
}
function cap(x) {
  if (x == null) return "-";
  return x >= 10000 ? (x / 10000).toFixed(2) + "万亿" : Math.round(x) + "亿";
}
function subcell(v) {
  v = Number(v);
  const c = v >= 75 ? "#15a85a" : v >= 60 ? "#3a9d6e" : v >= 45 ? "#e8a200" : v >= 30 ? "#d98b3a" : "#b9c2d0";
  return `<span class="subcell" style="background:${c}" title="${v}">${Math.round(v)}</span>`;
}
function lvlBadge(l) { return `<span class="lvl ${l}">${l}</span>`; }
// 等级配色：阈值来自 /api/meta 的 level_thresholds（与后端 level_from_score 同源），
// 不再硬编码 65/80，保证「总分高亮」与「等级徽章」口径一致。
let _THRESH = [["强关注", 80], ["关注", 65], ["观察", 50]];
function setThresholds(t) { if (Array.isArray(t) && t.length) _THRESH = t; }
function levelColor(total) {
  for (const [name, thr] of _THRESH) if (total >= thr) return "up";
  return "";
}
function levelName(total) {
  for (const [name, thr] of _THRESH) if (total >= thr) return name;
  return "谨慎";
}
function toast(msg) {
  let t = $(".toast");
  if (!t) { t = document.createElement("div"); t.className = "toast"; document.body.appendChild(t); }
  t.textContent = msg; t.classList.add("show");
  clearTimeout(t._t); t._t = setTimeout(() => t.classList.remove("show"), 2200);
}
function chart(domId) { const c = echarts.init($("#" + domId)); charts.push(c); return c; }
const charts = [];
function clearCharts() { while (charts.length) { try { charts.pop().dispose(); } catch (e) {} } }

/* ---------------- 路由 ---------------- */
let _pollTimer = null;
function stopPoll() { if (_pollTimer) { clearInterval(_pollTimer); _pollTimer = null; } }
function navigate() {
  stopPoll();
  clearCharts();
  const hash = location.hash.slice(1) || "/dashboard";
  const [path, qs] = hash.split("?");
  const params = Object.fromEntries(new URLSearchParams(qs || ""));
  const route = path.replace(/^\//, "").split("/")[0] || "dashboard";
  document.querySelectorAll("nav#nav a").forEach(a => a.classList.toggle("active", a.dataset.route === route));
  const map = { dashboard: renderDashboard, chain: renderChain, recommendations: renderRecommendations,
    compare: renderCompare, strategy: renderStrategy, data: renderData, stock: renderStock };
  (map[route] || renderDashboard)(params);
}
window.addEventListener("hashchange", navigate);

/* ---------------- 首页 Dashboard ---------------- */
async function renderDashboard() {
  let d, ust;
  try { [d, ust] = await Promise.all([api("/api/dashboard"), api("/api/update/status")]); }
  catch (e) { app.innerHTML = `<div class="empty">加载失败：${e.message}</div>`; return; }
  const updState = ust.enabled ? "已激活" : "未激活";
  const updSub = ust.enabled
    ? (ust.running ? "正在更新…" : `下次 ${ust.next_run_at}（约 ${ust.countdown_min ?? "?"} 分钟）`)
    : `缓存 ${d.latest_updated_at || "-"}`;
  app.innerHTML = `
    <div class="page-head"><h1>首页工作台</h1><p>一眼看清 AI 产业链热度、策略榜单与最新信号。</p></div>
    <div class="grid cols-6">
      ${kpi("AI产业链公司", d.total, "覆盖上中下游")}
      ${kpi("今日上涨", d.up, "家", "up")}
      ${kpi("今日下跌", d.down, "家", "down")}
      ${kpi("高热环节", d.hot_nodes, "个", "warn")}
      ${kpi("已排除(策略标注)", d.excluded.total, "全策略合计", "muted")}
      ${kpi("自动更新", updState, updSub, ust.enabled ? "ok" : "")}
    </div>
    <div class="section-title">产业链热度分布</div>
    <div class="card card-pad"><div id="heatChart" class="chart"></div></div>
    <div class="section-title">策略榜单入口</div>
    <div class="grid cols-5" id="entries"></div>
    <div class="grid cols-2" style="margin-top:16px">
      <div class="card card-pad"><div class="section-title" style="margin-top:0">最新信号</div><ul id="signals" class="evidence"></ul></div>
      <div class="card card-pad"><div class="section-title" style="margin-top:0">风险高亮（高频风险标签）</div><ul id="risks" class="risks"></ul></div>
    </div>`;
  // 热度图
  const c = chart("heatChart");
  c.setOption({
    tooltip: { trigger: "axis", axisPointer: { type: "shadow" } },
    grid: { left: 90, right: 30, top: 20, bottom: 20 },
    xAxis: { type: "value", name: "热度" },
    yAxis: { type: "category", data: d.heat.map(h => h.tier2).reverse() },
    series: [{
      type: "bar", data: d.heat.map(h => ({ value: h.heat, itemStyle: { color: heatColor(h.heat) } })).reverse(),
      label: { show: true, position: "right", formatter: p => p.value, fontSize: 11 },
      barWidth: "60%"
    }]
  });
  $("#entries").innerHTML = d.entries.map(e => `
    <div class="card strat-card" onclick="location.hash='#/recommendations?strategy=${e.strategy}'">
      <h3>${e.name}</h3>
      <div class="def">${e.definition}</div>
      <ol>${e.top5.map(t => `<li>${t.name} <b>${t.total}</b> ${lvlBadge(t.level)}</li>`).join("")}</ol>
      <div class="foot"><span>均涨跌 ${chg(e.avg_change_pct)} · 已排除 ${e.excluded_count} 家</span><span class="link">查看榜单 →</span></div>
    </div>`).join("");
  $("#signals").innerHTML = d.signals.map(s => `<li>${s}</li>`).join("");
  $("#risks").innerHTML = d.risks.length ? d.risks.map(r => `<li>${r.risk}（${r.count} 家）</li>`).join("") : '<li class="muted">暂无高频风险</li>';
}
function kpi(label, value, sub, cls) {
  return `<div class="card kpi"><div class="label">${label}</div><div class="value ${cls || ""}">${value}</div><div class="sub">${sub}</div></div>`;
}
function heatColor(h) { return h >= 70 ? "#e23a3a" : h >= 55 ? "#e8a200" : h >= 45 ? "#2f9b6e" : "#9aa7bd"; }

/* ---------------- 产业链图谱 ---------------- */
async function renderChain(params) {
  let tree, comps;
  try { [tree, comps] = await Promise.all([api("/api/chain/tree"), api("/api/companies")]); }
  catch (e) { app.innerHTML = `<div class="empty">加载失败：${e.message}</div>`; return; }
  const t = tree.tree;
  const treeHtml = Object.entries(t).map(([t1, t2map]) => `
    <div class="t1">${t1}</div>
    ${Object.keys(t2map).map(t2 => `<div class="t2" data-t2="${t2}">${t2} <span class="muted">(${t2map[t2].count})</span></div>`).join("")}
  `).join("");
  app.innerHTML = `
    <div class="page-head"><h1>AI 产业链图谱</h1><p>按产业环节理解结构，点击环节查看代表公司。</p></div>
    <div class="chain-layout">
      <div class="card tree" id="tree">${treeHtml}</div>
      <div>
        <div class="card card-pad"><div id="graphChart" class="chart tall"></div></div>
        <div class="card card-pad" id="nodePanel" style="margin-top:16px"><div class="muted">点击左侧环节或图中节点查看代表公司。</div></div>
      </div>
    </div>`;
  // 图
  const nodes = [], edges = [], cats = Object.keys(t);
  Object.entries(t).forEach(([t1, t2map], i) => {
    nodes.push({ name: t1, category: i, symbolSize: 46, t1: true, itemStyle: { color: "#2f6bff" }, label: { fontWeight: 700 } });
    Object.entries(t2map).forEach(([t2, info]) => {
      nodes.push({ name: t2, category: i, symbolSize: 14 + info.count * 3, tier2: t2, value: info.heat,
        itemStyle: { color: heatColor(info.heat) } });
      edges.push({ source: t1, target: t2 });
    });
  });
  const g = chart("graphChart");
  g.setOption({
    tooltip: { formatter: p => p.data.tier2 ? `${p.data.tier2}（热度 ${p.data.value}）` : p.name },
    legend: { data: cats, top: 0 },
    series: [{
      type: "graph", layout: "force", roam: true, draggable: true,
      categories: cats.map(c => ({ name: c })),
      data: nodes, links: edges,
      label: { show: true, fontSize: 11 },
      lineStyle: { color: "#c9d4e6", curveness: 0.05 },
      force: { repulsion: 220, edgeLength: [40, 110] }
    }]
  });
  g.on("click", p => { if (p.data && p.data.tier2) selectNode(p.data.tier2, comps); });
  document.querySelectorAll("#tree .t2").forEach(el => el.onclick = () => selectNode(el.dataset.t2, comps));
  if (params.node) selectNode(params.node, comps);
}
async function selectNode(t2, comps) {
  document.querySelectorAll("#tree .t2").forEach(el => el.classList.toggle("active", el.dataset.t2 === t2));
  let data;
  try { data = await api("/api/chain/nodes/" + encodeURIComponent(t2)); } catch (e) { return; }
  const panel = $("#nodePanel");
  panel.innerHTML = `
    <div class="section-title" style="margin-top:0">${t2} · ${data.count} 家公司</div>
    <div class="scroll-x"><table class="tbl">
      <thead><tr><th>名称</th><th>代码</th><th>市场</th><th>AI相关度</th><th>涨跌</th><th>策略标签</th><th>对比</th></tr></thead>
      <tbody>${data.items.map(c => `
        <tr><td><span class="link" onclick="location.hash='#/stock/${c.id}'">${c.name}</span></td>
        <td>${c.ticker}</td><td>${c.market}</td><td>${(c.ai_relevance * 100).toFixed(0)}%</td>
        <td>${chg(c.change_pct)}</td><td>${c.strategy_tags.map(t => `<span class="tag">${STRAT_NAME[t]}</span>`).join("")}</td><td><span class="tag cmp-add" onclick="cmpAdd('${c.id}')">+对比</span></td></tr>
      `).join("")}</tbody>
    </table></div>
    <div style="margin-top:10px"><span class="tag cmp-add" style="cursor:pointer" onclick="location.hash='#/recommendations?strategy=composite&tier2=${encodeURIComponent(t2)}'">查看「${t2}」环节推荐 →</span></div>`;
}

/* ---------------- 推荐榜单 ---------------- */
async function renderRecommendations(params) {
  const strat = params.strategy || "composite";
  let meta;
  try { meta = await api("/api/meta"); setThresholds(meta.level_thresholds); }
  catch (e) { app.innerHTML = `<div class="empty">加载失败：${e.message}</div>`; return; }
  let d;
  async function loadRecs() {
    const only = $("#fExcluded") && $("#fExcluded").checked;
    const params = new URLSearchParams();
    const fm = $("#fMarket").value, ft = $("#fTier1").value, ft2 = $("#fTier2").value;
    const fl = $("#fLevel").value;
    const sb = $("#fSortBy").value, od = $("#fOrder").value;
    if (fm) params.set("market", fm);
    if (ft) params.set("tier1", ft);
    if (ft2) params.set("tier2", ft2);
    // 等级过滤：复用后端 /api/recommendations 已支持的 level 参数（与服务端同源、
    // 排名重连续编号），不再依赖 draw() 的客户端二次过滤——payload 更小、语义一致。
    if (fl) params.set("level", fl);
    if (only) params.set("excluded", "0");
    // 分项维度排序：仅当非默认（总分/降序）时才下发，保持 URL 与默认值简洁
    if (sb && sb !== "total") params.set("sort_by", sb);
    if (od && od !== "desc") params.set("order", od);
    const qs = params.toString();
    try { d = await api("/api/recommendations/" + strat + (qs ? "?" + qs : "")); }
    catch (e) { app.innerHTML = `<div class="empty">加载失败：${e.message}</div>`; return; }
    // 排序维度下拉：选项来自后端返回的策略维度（d.dims），首次加载填充一次
    if (!$("#fSortBy").dataset.filled) {
      $("#fSortBy").innerHTML = '<option value="total">按总分</option>' +
        Object.entries(d.dims).map(([k, name]) => `<option value="${k}">按${name}</option>`).join("");
      $("#fSortBy").dataset.filled = "1";
    }
    draw();
  }
  const markets = ["", "A股", "美股", "港股", "未上市"];
  const tier1s = ["", ...meta.tier1];
  const tier2s = ["", ...meta.tier2];
  app.innerHTML = `
    <div class="page-head"><h1>分类推荐中心 · ${strat ? "" : ""}</h1><p id="recDef"></p></div>
    <div class="tabs">${STRATS.map(s => `<div class="tab ${s === strat ? "active" : ""}" onclick="location.hash='#/recommendations?strategy=${s}'">${STRAT_NAME[s]}</div>`).join("")}</div>
    <div class="filters">
      <select class="input" id="fMarket">${markets.map(m => `<option value="${m}">${m || "全部市场"}</option>`).join("")}</select>
      <select class="input" id="fTier1">${tier1s.map(t => `<option value="${t}">${t || "全部一级环节"}</option>`).join("")}</select>
      <select class="input" id="fTier2">${tier2s.map(t => `<option value="${t}">${t || "全部二级环节"}</option>`).join("")}</select>
      <select class="input" id="fLevel">
        <option value="">全部等级</option>${meta.levels.map(l => `<option value="${l}">${l}</option>`).join("")}
      </select>
      <select class="input" id="fSortBy"><option value="total">按总分</option></select>
      <select class="input" id="fOrder"><option value="desc">降序</option><option value="asc">升序</option></select>
      <label style="display:inline-flex;align-items:center;gap:6px;font-size:13px;color:var(--ink-2);cursor:pointer"><input type="checkbox" id="fExcluded"> 仅看未排除</label>
      <span class="muted">共 <b id="cnt">-</b> 条 · 数据来源：${meta.data_sources.join("、")}</span>
    </div>
    <div class="legend" id="lvlLegend"></div>
    <div class="card card-pad scroll-x">
      <table class="tbl">
        <thead id="rhead"></thead>
        <tbody id="rows"></tbody>
      </table>
    </div>`;
  function draw() {
    if (!d) return;
    const dims = Object.keys(d.weights);
    $(".page-head h1").textContent = "分类推荐中心 · " + d.strategy_name;
    $("#recDef").textContent = d.definition + "　适用：" + d.scenario;
    // 等级图例：动态来自 meta.level_thresholds（与后端同源），避免文案/阈值硬编码漂移
    $("#lvlLegend").innerHTML = "等级口径：" + meta.level_thresholds.map(([n, t]) => `${n} ≥${t}`).join(" · ") + " · 谨慎 <50";
    $("#rhead").innerHTML = `<tr><th>排名</th><th>名称</th><th>代码</th><th>环节</th><th>总分</th>${
      dims.map(dd => `<th title="${d.dims[dd]}">${d.dims[dd]}</th>`).join("")
    }<th>等级</th><th>推荐理由</th><th>风险提示</th><th>对比</th></tr>`;
    const fm = $("#fMarket").value, ft = $("#fTier1").value, ft2 = $("#fTier2").value, fl = $("#fLevel").value;
    const rows = d.items.filter(r => (!fm || r.market === fm) && (!ft || r.tier1 === ft) && (!ft2 || r.tier2 === ft2) && (!fl || r.level === fl));
    $("#cnt").textContent = rows.length;
    $("#rows").innerHTML = rows.map(r => `
      <tr class="${r.excluded ? "excluded" : ""}">
        <td><b>${r.rank}</b></td>
        <td><span class="link" onclick="location.hash='#/stock/${r.id}'">${r.name}</span></td>
        <td>${r.ticker}</td><td>${r.tier2}</td>
        <td><b class="${levelColor(r.total)}">${r.total}</b></td>
        ${dims.map(dd => `<td>${subcell(r.subscores[dd])}</td>`).join("")}
        <td>${lvlBadge(r.level)}${r.excluded ? `<span class="tag warn" title="排除原因：${r.exclude_reason || ""}" style="margin-left:4px">已排除</span>` : ""}</td>
        <td style="white-space:normal;min-width:240px">${r.reason}<div class="muted" style="font-size:11px">证据：${r.evidence.join("，")}</div></td>
        <td style="white-space:normal;min-width:200px">${r.risks.slice(0, 2).map(x => `<div class="tag warn">${x}</div>`).join("")}</td>
        <td><span class="tag cmp-add" onclick="cmpAdd('${r.id}')">+对比</span></td>
      </tr>`).join("");
  }
  $("#fMarket").onchange = draw; $("#fTier1").onchange = draw; $("#fTier2").onchange = draw;
  // 等级过滤改为下发服务端 level（与 market/tier1/tier2 一致由后端裁剪），而非客户端二次过滤
  $("#fLevel").onchange = loadRecs;
  $("#fExcluded").onchange = loadRecs;
  // 排序维度/方向变化需重新拉取（后端排序），故触发 loadRecs 而非本地 draw
  $("#fSortBy").onchange = loadRecs; $("#fOrder").onchange = loadRecs;
  // 从 URL 参数回填筛选（支持产业链环节页「查看该环节推荐」等带参跳转）
  if (params.market) $("#fMarket").value = params.market;
  if (params.tier1) $("#fTier1").value = params.tier1;
  if (params.tier2) $("#fTier2").value = params.tier2;
  if (params.level) $("#fLevel").value = params.level;  // 等级回填上移：首屏即下发服务端 level 过滤
  await loadRecs();
  // 排序参数回填需在选项填充之后（loadRecs 内已完成填充）
  if (params.sort_by) $("#fSortBy").value = params.sort_by;
  if (params.order) $("#fOrder").value = params.order;
}

/* ---------------- 个股详情 ---------------- */
async function renderStock(params) {
  let d;
  try { d = await api("/api/companies/" + params.id); } catch (e) { app.innerHTML = `<div class="empty">未找到：${e.message}</div>`; return; }
  const c = d.company, m = c.metrics;
  let top = null; for (const k of STRATS) { const s = c.scores && c.scores[k]; if (s && (!top || s.total > top.total)) top = s; }
  if (!top) top = { strategy: STRATS[0], strategy_name: STRAT_NAME[STRATS[0]], total: "-", level: "谨慎", reason: "暂无评分数据", risks: [], subscores: {} };
  const stratBlocks = STRATS.map(k => {
    const s = c.scores[k];
    return `<div class="card card-pad" style="margin-bottom:12px">
      <div style="display:flex;justify-content:space-between;align-items:center">
        <b>${s.strategy_name}</b> <span>总分 <b class="${s.total >= 65 ? "up" : ""}">${s.total}</b> ${lvlBadge(s.level)}${s.excluded ? ` <span class="tag warn" title="排除原因：${s.exclude_reason || ""}">已排除</span>` : ""}</span></div>
      <div style="margin:8px 0">${Object.values(s.subscores).map(v => subcell(v)).join("")}
        <span class="muted" style="font-size:11px">（分项得分）</span></div>
      <div class="muted" style="font-size:12.5px"><b>理由：</b>${s.reason}</div>
      <div style="font-size:12px;margin-top:4px">证据：${s.evidence.join("，")}</div>
      <div style="font-size:12px;margin-top:4px;color:#b9452b">风险：${s.risks.join("；")}</div>
    </div>`;
  }).join("");
  app.innerHTML = `
    <div class="card detail-head">
      <div>
        <div class="name">${c.name} <span class="code">${c.ticker} · ${c.market} · ${c.industry}</span></div>
        <div class="pill-row" style="margin-top:6px">
          <span class="tag">${c.tier1}</span><span class="tag">${c.tier2}</span><span class="tag grey">${c.tier3}</span>
          <span class="tag grey">AI相关度 ${(c.ai_relevance * 100).toFixed(0)}%</span>
          <span class="tag grey">${c.consensus ?? 0} 策略共识</span>
          ${c.strategy_tags.map(t => `<span class="tag">${STRAT_NAME[t]}</span>`).join("")}
        </div>
      </div>
      <div style="text-align:right">
        <div class="price-big ${m.price != null ? (m.change_pct >= 0 ? "up" : "down") : ""}">${m.price != null ? m.price : "-"}</div>
        <div>${chg(m.change_pct)}　市值 ${cap(c.market_cap)}</div>
      </div>
    </div>
    <div class="grid cols-2" style="margin-top:16px">
      <div class="card card-pad">
        <div class="conclusion">
          <div><b>一句话结论</b>：${STRAT_NAME[top.strategy]}领先（${top.total}分，${top.level}）。</div>
          <div style="margin-top:6px">${top.reason}</div>
          <div style="margin-top:6px;color:#b9452b;font-size:12.5px"><b>主要风险：</b>${top.risks.slice(0, 2).join("；")}</div>
        </div>
        <div class="section-title">产业链位置</div>
        <div class="kv">
          <div class="k">一级环节</div><div>${c.tier1}</div>
          <div class="k">二级环节</div><div>${c.tier2}</div>
          <div class="k">三级标签</div><div>${c.tier3}</div>
          <div class="k">主营业务</div><div>${c.main_business}</div>
          <div class="k">可比公司</div><div>${d.peers.map(p => `<span class="link" onclick="location.hash='#/stock/${p.id}'">${p.name}</span>`).join("、") || "无"}</div>
        </div>
      </div>
      <div class="card card-pad">
        <div class="section-title" style="margin-top:0">行情 / 估值</div>
        <div class="kv">
          <div class="k">PE / PB / PS</div><div>${m.pe} / ${m.pb} / ${m.ps}</div>
          <div class="k">估值历史分位</div><div>${m.valuation_percentile}%</div>
          <div class="k">近3月涨跌</div><div>${chg(m.momentum_3m)}</div>
          <div class="k">近12月最大回撤</div><div>${m.max_drawdown_12m}%</div>
          <div class="k">YTD</div><div>${chg(m.ytd_return)}</div>
        </div>
        <div class="section-title">财务</div>
        <div class="kv">
          <div class="k">营收 / 增速</div><div>${cap(m.revenue)} / ${chg(m.revenue_growth)}</div>
          <div class="k">利润增速</div><div>${chg(m.profit_growth)}</div>
          <div class="k">毛利率 / 净利率</div><div>${m.gross_margin}% / ${m.net_margin}%</div>
          <div class="k">ROE / 负债率</div><div>${m.roe}% / ${m.debt_ratio}%</div>
          <div class="k">研发强度</div><div>${m.rnd_ratio}%</div>
        </div>
      </div>
    </div>
    <div class="section-title">策略评分明细（可解释 · 可追溯）</div>
    <div class="grid cols-2">${stratBlocks}</div>
    <div class="card card-pad" style="margin-top:12px">
      <div class="section-title" style="margin-top:0">数据来源与更新</div>
      <div class="kv"><div class="k">数据来源</div><div>${c.data_source}</div>
      <div class="k">策略版本</div><div>${c.strategy_version}</div>
      <div class="k">更新时间</div><div>${c.updated_at}</div></div>
    </div>`;
}

/* ---------------- 对比分析 ---------------- */
let ALL_COMPANIES = null;
let CMP = [];  // 跨页面「对比购物车」：存放待对比公司 id（最多 5 个），从推荐榜/产业链页一键加入
window.cmpAdd = function (id) {
  if (CMP.includes(id)) { toast("已在对比列表"); return; }
  if (CMP.length >= 5) { toast("最多对比 5 家"); return; }
  CMP.push(id);
  toast("已加入对比（" + CMP.length + "/5）");
};
async function renderCompare(params) {
  app.innerHTML = `
    <div class="page-head"><h1>多股对比</h1><p>搜索并选择 2~5 家同环节或同策略公司横向对比。</p></div>
    <div class="card card-pad">
      <div class="filters">
        <div class="picker-wrap">
          <input class="input" id="picker" autocomplete="off" placeholder="搜索公司名 / 代码（点击或回车添加）" style="min-width:300px" />
          <div class="picker-dropdown" id="pickerDrop"></div>
        </div>
        <button class="btn primary" id="go">生成对比</button>
        <span class="muted" id="cntHint"></span>
        <span id="chips" class="pill-row"></span>
      </div>
      <div id="cmpOut"></div>
    </div>`;

  const picker = $("#picker");
  const drop = $("#pickerDrop");
  const chosen = [];

  async function ensureCompanies() {
    if (!ALL_COMPANIES) {
      try { ALL_COMPANIES = (await api("/api/companies")).items; } catch (e) { ALL_COMPANIES = []; }
    }
    return ALL_COMPANIES;
  }

  function sync() {
    $("#chips").innerHTML = chosen.map((c, i) =>
      `<span class="tag" onclick="window.__rm(${i})">${c.name} ✕</span>`).join("");
    $("#cntHint").textContent = chosen.length ? `已选 ${chosen.length}/5 家` : "";
    CMP = chosen.map(c => c.id);  // 回写对比购物车，保持跨页面一致
    renderDrop();
  }
  window.__rm = i => { chosen.splice(i, 1); sync(); };

  function addCompany(id) {
    const hit = ALL_COMPANIES.find(c => c.id === id);
    if (!hit) return;
    if (chosen.find(x => x.id === hit.id)) { toast("已添加：" + hit.name); return; }
    if (chosen.length >= 5) { toast("最多对比 5 家"); return; }
    chosen.push(hit);
    picker.value = "";
    sync();
    picker.focus();
  }

  // 搜索下拉：支持名称/代码/环节包含匹配，点击即添加（解决旧版 datalist 选不了/加不上的问题）
  function renderDrop() {
    const q = picker.value.trim().toLowerCase();
    if (!q) { drop.style.display = "none"; return; }
    const matches = (ALL_COMPANIES || []).filter(c =>
      (c.name.toLowerCase().includes(q) || c.ticker.toLowerCase().includes(q) || c.tier2.includes(q))
      && !chosen.find(x => x.id === c.id)
    ).slice(0, 12);
    if (!matches.length) { drop.style.display = "none"; return; }
    drop.innerHTML = matches.map(c =>
      `<div class="pick-item" data-id="${c.id}">${c.name}<span class="muted"> ${c.ticker} · ${c.tier1}/${c.tier2}</span></div>`).join("");
    drop.style.display = "block";
    drop.querySelectorAll(".pick-item").forEach(el => el.onclick = () => addCompany(el.dataset.id));
  }

  picker.addEventListener("input", renderDrop);
  picker.addEventListener("keydown", e => {
    if (e.key === "Enter") {
      const v = picker.value.trim();
      if (!v) return;
      const q = v.toLowerCase();
      let hit = ALL_COMPANIES.find(c => c.name === v || c.ticker === v);
      if (!hit) hit = ALL_COMPANIES.find(c =>
        c.name.toLowerCase().includes(q) || c.ticker.toLowerCase().includes(q) || c.tier2.includes(q));
      if (hit) addCompany(hit.id);
      else toast("未找到匹配公司");
    } else if (e.key === "Escape") {
      drop.style.display = "none";
    }
  });
  // 点击外部 / 失焦关闭下拉（延迟以让选项的 click 先执行）
  picker.addEventListener("blur", () => setTimeout(() => { drop.style.display = "none"; }, 150));

  $("#go").onclick = () => {
    if (chosen.length >= 2) location.hash = "#/compare?ids=" + chosen.map(c => c.id).join(",");
    else toast("至少选择 2 家公司");
  };

  // 预填（来自链接 / 分享 / 跨页面对比购物车 CMP）
  (async () => {
    await ensureCompanies();
    const ids = (params.ids || "").split(",").filter(Boolean);
    const seedIds = [...new Set([...ids, ...CMP])].slice(0, 5);
    chosen.push(...seedIds.map(id => ALL_COMPANIES.find(c => c.id === id)).filter(Boolean));
    sync();
    if (chosen.length >= 2) drawCompare(chosen.map(c => c.id).join(","));
  })();
}
async function drawCompare(ids) {
  let d;
  try { d = await api("/api/compare?ids=" + encodeURIComponent(ids)); } catch (e) { $("#cmpOut").innerHTML = `<div class="empty">${e.message}</div>`; return; }
  const cols = [
    ["market_cap", "市值", cap], ["ai_relevance", "AI相关度", v => (v * 100).toFixed(0) + "%"],
    ["change_pct", "涨跌", chg], ["pe", "PE", v => v], ["pb", "PB", v => v], ["ps", "PS", v => v],
    ["revenue_growth", "营收增速", chg], ["profit_growth", "利润增速", chg], ["gross_margin", "毛利率", v => v + "%"],
    ["net_margin", "净利率", v => v + "%"], ["roe", "ROE", v => v + "%"], ["debt_ratio", "负债率", v => v + "%"],
    ["rnd_ratio", "研发强度", v => v + "%"]
  ];
  $("#cmpOut").innerHTML = `
    <div class="card card-pad scroll-x" style="margin-bottom:14px"><table class="tbl">
      <thead><tr><th>指标</th>${d.companies.map(c => `<th>${c.name}<br/><span class="muted">${c.ticker}</span></th>`).join("")}</tr></thead>
      <tbody>${cols.map(([k, label, fn]) => `<tr><td class="muted">${label}</td>${d.companies.map(c => `<td class="num">${fn(c[k])}</td>`).join("")}</tr>`).join("")}
      ${STRATS.map(s => `<tr><td class="muted">${STRAT_NAME[s]}</td>${d.companies.map(c => `<td class="num"><b class="${levelColor(c.scores[s])}">${c.scores[s]}</b></td>`).join("")}</tr>`).join("")}
      </tbody>
    </table></div>
    <div class="grid cols-2">
      <div class="card card-pad"><div id="radar" class="chart"></div></div>
      <div class="card card-pad"><div id="bar" class="chart"></div></div>
    </div>`;
  const r = chart("radar");
  r.setOption({
    tooltip: {}, legend: { data: d.radar.series.map(s => s.name), bottom: 0 },
    radar: { indicator: d.radar.indicators.map(n => ({ name: n, max: 100 })) },
    series: [{ type: "radar", data: d.radar.series.map(s => ({ name: s.name, value: s.values })) }]
  });
  const b = chart("bar");
  b.setOption({
    tooltip: { trigger: "axis" }, legend: { data: d.bar.series.map(s => s.name), bottom: 0 },
    grid: { left: 50, right: 20, top: 20, bottom: 50 },
    xAxis: { type: "category", data: d.bar.dims }, yAxis: { type: "value", max: 100 },
    series: d.bar.series.map(s => ({ name: s.name, type: "bar", data: s.values }))
  });
}

/* ---------------- 策略说明 ---------------- */
async function renderStrategy() {
  let d;
  try { d = await api("/api/strategies"); } catch (e) { app.innerHTML = `<div class="empty">${e.message}</div>`; return; }
  app.innerHTML = `<div class="page-head"><h1>策略说明</h1><p>所有推荐可解释、可追溯；权重严格来自产品方案。</p></div>
    <div class="grid cols-2">${d.items.map(s => `
      <div class="card card-pad">
        <h3 style="margin-top:0">${s.name}</h3>
        <div class="muted" style="font-size:13px">${s.definition}</div>
        <div style="font-size:12.5px;margin:6px 0"><b>适用场景：</b>${s.scenario}</div>
        <div class="section-title" style="margin:10px 0 6px;font-size:13px">指标权重</div>
        ${Object.entries(s.weights).map(([k, w]) => `
          <div style="display:flex;align-items:center;gap:8px;margin:3px 0;font-size:12.5px">
            <span style="width:96px">${s.dims[k]}</span>
            <div style="flex:1;height:10px;background:#eef1f6;border-radius:6px;overflow:hidden"><div style="width:${w}%;height:100%;background:var(--brand)"></div></div>
            <span style="width:34px;text-align:right">${w}%</span>
          </div>`).join("")}
        <div style="font-size:12px;margin-top:8px"><b>排除条件：</b>${s.exclude.join("、")}</div>
        <div style="font-size:12px;color:#b9452b;margin-top:4px"><b>风险提示：</b>${s.risk}</div>
      </div>`).join("")}</div>`;
}

/* ---------------- 数据中心 ---------------- */
async function renderData() {
  let meta, comps, st;
  try { [meta, comps, st] = await Promise.all([api("/api/meta"), api("/api/companies?limit=1000"), api("/api/update/status")]); setThresholds(meta.level_thresholds); }
  catch (e) { app.innerHTML = `<div class="empty">${e.message}</div>`; return; }
  app.innerHTML = `
    <div class="page-head"><h1>数据中心</h1><p>数据来源、更新时间、策略版本全记录；离网读本地缓存。</p></div>
    <div class="grid cols-4">
      ${kpi("策略版本", meta.version, "评分规则版本")}
      ${kpi("公司总数", meta.company_count, "覆盖上中下游")}
      ${kpi("数据来源", meta.data_sources.length, meta.data_sources.join("、"))}
      ${kpi("最近更新", meta.latest_updated_at || "-", "缓存时间")}
    </div>

    <div class="card card-pad" style="margin-top:16px">
      <div class="section-title" style="margin-top:0">自动更新（激活）</div>
      <div class="auto-row">
        <div class="switch-wrap">
          <span>自动更新</span>
          <label class="switch">
            <input type="checkbox" id="autoToggle" ${st.enabled ? "checked" : ""}>
            <span class="slider"></span>
          </label>
          <span id="autoState"></span>
        </div>
        <div class="auto-opts">
          <label>刷新间隔
            <select class="input" id="autoInterval">
              <option value="1">1 小时</option>
              <option value="3">3 小时</option>
              <option value="6">6 小时</option>
              <option value="12">12 小时</option>
              <option value="24">24 小时</option>
            </select>
          </label>
        </div>
      </div>
      <div class="status-grid" id="autoStatus"></div>
    </div>

    <div class="filters" style="margin-top:16px">
      <button class="btn primary" id="refresh">立即更新（手动）</button>
      <button class="btn" id="reset">重置为种子库</button>
      <span class="muted">离线时刷新会优雅失败并保留缓存；仅激活后才会按间隔自动刷新。</span>
    </div>
    <div class="card card-pad scroll-x" style="margin-top:8px">
      <table class="tbl">
        <thead><tr><th>名称</th><th>代码</th><th>环节</th><th>数据来源</th><th>更新时间</th></tr></thead>
        <tbody>${comps.items.map(c => `<tr><td>${c.name}</td><td>${c.ticker}</td><td>${c.tier2}</td><td>${c.data_source}</td><td>${c.updated_at}</td></tr>`).join("")}</tbody>
      </table>
    </div>`;

  $("#autoInterval").value = String(st.interval_hours || 24);

  function paintStatus(s) {
    const dot = s.running ? "run" : (s.enabled ? "on" : "off");
    const stateText = s.running ? "更新中…" : (s.enabled ? "已激活" : "未激活");
    $("#autoState").innerHTML = `<span class="dot ${dot}"></span>${stateText}`;
    const summary = s.last_summary || {};
    const sumText = s.last_summary
      ? `更新 ${summary.updated ?? "-"} / 失败 ${summary.failed ?? "-"}`
      : "暂无记录";
    const cd = (s.enabled && !s.running && s.countdown_min != null)
      ? `约 ${s.countdown_min} 分钟（${s.next_run_at}）` : (s.enabled ? "即将执行" : "—");
    $("#autoStatus").innerHTML = `
      <div class="status-item"><div class="k">激活状态</div><div class="v ${s.enabled ? "on" : ""}">${stateText}</div></div>
      <div class="status-item"><div class="k">刷新间隔</div><div class="v">${s.interval_hours} 小时</div></div>
      <div class="status-item"><div class="k">下次更新</div><div class="v">${cd}</div></div>
      <div class="status-item"><div class="k">上次运行</div><div class="v">${s.last_run_at || "—"}</div></div>
      <div class="status-item"><div class="k">上次结果</div><div class="v">${sumText}</div></div>
      <div class="status-item"><div class="k">数据范围</div><div class="v">${s.limit ? "前 " + s.limit + " 家" : "全部"}</div></div>`;
  }
  paintStatus(st);

  $("#autoToggle").onchange = async (e) => {
    const enabled = e.target.checked;
    $("#autoToggle").disabled = true;
    try {
      const r = await api("/api/update/activate", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled, interval_hours: Number($("#autoInterval").value) }) });
      paintStatus(r);
      toast(enabled ? "已激活自动更新" : "已暂停自动更新");
    } catch (err) { toast("设置失败"); }
    finally { $("#autoToggle").disabled = false; }
  };
  $("#autoInterval").onchange = async () => {
    if ($("#autoToggle").checked) {
      try {
        const r = await api("/api/update/activate", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled: true, interval_hours: Number($("#autoInterval").value) }) });
        paintStatus(r);
      } catch (err) {}
    }
  };

  // 实时轮询状态（倒计时 / 运行中）
  stopPoll();
  _pollTimer = setInterval(async () => {
    if (location.hash.indexOf("#/data") !== 0) { stopPoll(); return; }
    try { const s = await api("/api/update/status"); paintStatus(s); } catch (e) {}
  }, 5000);

  $("#refresh").onclick = async () => {
    $("#refresh").disabled = true; toast("正在尝试在线刷新…");
    try { const r = await api("/api/update/now", { method: "POST" }); ALL_COMPANIES = null;
      const hint = (r.failed > 0 && r.errors && r.errors.length) ? `；首个错误：${String(r.errors[0]).slice(0, 60)}` : "";
      toast(`刷新完成：更新 ${r.updated} 家（含基本面 ${r.fund_updated ?? "-"} 家），失败 ${r.failed} 家${hint}`); }
    catch (e) { toast("刷新失败（可能离线），已保留缓存"); }
    finally { $("#refresh").disabled = false; try { const s = await api("/api/update/status"); paintStatus(s); } catch (e2) {} }
  };
  $("#reset").onclick = async () => {
    await api("/api/reset", { method: "POST" });
    ALL_COMPANIES = null; // 数据已变更，下次进入对比页重新拉取
    toast("已重置为种子库"); renderData();
  };
}

/* ---------------- 启动 ---------------- */
(async function init() {
  try {
    const m = await api("/api/meta");
    setThresholds(m.level_thresholds);
    $("#meta-pill").textContent = `v${m.version} · ${m.company_count}家 · 离线缓存✓`;
    $("#ver").textContent = `v${m.version}`;
  } catch (e) { $("#meta-pill").textContent = "接口未连接"; }
  navigate();
})();
