"""FastAPI 应用：REST 接口 + 静态前端托管。

本地优先：所有接口都读本地 SQLite 缓存（离网可用）。/api/refresh 可在线刷新。
"""
import json
import asyncio
import threading
from collections import Counter
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles

from . import db, config, models, scoring, ingestion, seed_data, autoupdate


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动初始化（替代已废弃的 @app.on_event("startup")）。"""
    conn = _conn()
    try:
        db.init_db(conn)
        autoupdate.init_settings(conn)
        ingestion.init_if_empty(conn)
    finally:
        db.close_conn(conn)
    # 启动后台自动更新调度（激活后才按间隔刷新；默认关闭）
    global _scheduler_task
    _scheduler_task = asyncio.create_task(autoupdate.scheduler_loop())
    try:
        yield
    finally:
        # 优雅关闭后台调度任务，避免退出时出现 "task was destroyed" 警告
        if _scheduler_task is not None:
            _scheduler_task.cancel()
            try:
                await _scheduler_task
            except (asyncio.CancelledError, Exception):
                pass


_scheduler_task = None

app = FastAPI(title="AI 产业链投研系统", version=config.STRATEGY_VERSION, lifespan=lifespan)

# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def _conn():
    return db.get_conn()


def _row_to_company(r):
    return {
        "id": r["id"], "ticker": r["ticker"], "name": r["name"], "market": r["market"],
        "main_business": r["main_business"], "industry": r["industry"],
        "market_cap": r["market_cap"], "ai_relevance": r["ai_relevance"],
        "tier1": r["tier1"], "tier2": r["tier2"], "tier3": r["tier3"],
        "strategy_tags": json.loads(r["strategy_tags"]) if r["strategy_tags"] else [],
        "metrics": json.loads(r["metrics_json"]) if r["metrics_json"] else {},
        "scores": json.loads(r["scores_json"]) if r["scores_json"] else {},
        "data_source": r["data_source"], "strategy_version": r["strategy_version"],
        "updated_at": r["updated_at"],
    }


# 公司列表内存缓存：只读接口高频调用，但数据仅在刷新/重置时变化。
# 用 db.data_epoch() 做失效判断——任何写操作都会使 epoch 自增，
# 下次读请求即自动重载，无需手动清缓存，也不会出现脏读。
# 注：FastAPI 的同步路由处理器在 uvicorn 线程池中并发执行，后台自动更新调度
# 也会并发读写 SQLite；两处缓存的「检查 epoch → 计算 → 写回」并非原子操作，
# 故用一把锁保护写回，避免并发请求重复全量计算或读到半更新状态（读本身安全）。
_COMPANY_CACHE = {"epoch": -1, "companies": None}
# 公司 id → 公司对象 索引：与 _COMPANY_CACHE 同生命周期、在同一把锁内同步重建，
# 供 company_detail 直接定位（避免每次请求对全公司列表做 O(n) 线性扫描），
# 也便于后续 compare 等接口复用（见下面 _load_companies 重建处）。
_COMPANY_BY_ID = {}
_CACHE_LOCK = threading.Lock()


def _load_companies():
    epoch = db.data_epoch()
    cache = _COMPANY_CACHE
    with _CACHE_LOCK:
        if cache["companies"] is not None and cache["epoch"] == epoch:
            return cache["companies"]
    # 缓存未命中：在锁外计算（IO + 解析），避免阻塞其它请求
    conn = _conn()
    rows = db.load_all(conn)
    conn.close()
    companies = [_row_to_company(r) for r in rows]
    # 预计算列表派生字段（仅在此「加载 → 缓存」处算一次，命中缓存后零重复）：
    #  - _search_key：小写、覆盖可被检索的全部字段，供 /api/companies?q= 复用，
    #    避免每次请求重复拼接搜索串，并把可检索范围扩展到 tier1 / industry。
    #  - best_total / best_level：取 5 策略最高总分及对应推荐等级，列表过滤/排序复用，
    #    避免每次请求重复遍历 scores 调 level_from_score。
    # 注：这些字段挂在缓存公司对象上；company_detail 在返回前会剔除 _search_key，
    # 其余字段对前端无害（best_level 反而有用）。
    for c in companies:
        c["_search_key"] = " ".join(str(c[k]) for k in (
            "name", "ticker", "tier1", "tier2", "tier3", "industry", "main_business"
        )).lower()
        bt, bl = _best_level(c)
        c["best_total"] = round(bt, 1)
        c["best_level"] = bl
        # 多策略共识数：被多少策略纳入推荐池（策略标签数）。
        # 原仅在 _company_summary（列表/环节接口）中计算，company_detail 直接返回
        # 原始公司对象、未经过 _company_summary，导致详情页缺失 consensus 字段、
        # 前端渲染出 "undefined 策略共识"。在此「加载→缓存」处统一预计算一次，
        # 列表/详情/对比全部复用，单一事实来源、零重复。
        c["consensus"] = len(c.get("strategy_tags") or [])
        # 结构化风险主题：基于指标阈值派生（与 scoring.risk_themes 单一来源一致），
        # 在此「加载→缓存」处统一预计算一次，供 dashboard 风险高亮与前端复用，
        # 避免每次请求对全公司列表逐一重算（与 best_total/consensus 同源、零重复）。
        c["risk_themes"] = scoring.risk_themes(c["metrics"])
    with _CACHE_LOCK:
        # 二次检查：若并发请求已抢先填充，直接复用，避免重复写覆盖
        if cache["companies"] is not None and cache["epoch"] == epoch:
            return cache["companies"]
        cache["companies"] = companies
        cache["epoch"] = epoch
        # 同步重建 id 索引（与 companies 同一把锁、同一 epoch，永不与之失配）
        _COMPANY_BY_ID.clear()
        _COMPANY_BY_ID.update({c["id"]: c for c in companies})
    return companies


# 策略排名内存缓存：排名仅在数据变化（epoch 自增）时重算，
# 避免 dashboard / recommendations 对同一策略重复全量排序。键含过滤参数，互不污染。
# 增加 FIFO 容量上限：当前键空间（策略 × limit × 市场 × 环节）本就有限，
# 但若未来过滤维度增多导致键爆炸，超上限时按最旧键淘汰，避免常驻内存无界增长。
# 同样受 _CACHE_LOCK 保护（见上方说明），并发排名计算与写回安全。
_RANK_CACHE = {"epoch": -1, "data": {}, "order": []}
_RANK_CACHE_MAX = 256


def _rank_companies(strategy, limit=None, market=None, tier1=None, tier2=None, tier3=None,
                    sort_by=None, order="desc"):
    epoch = db.data_epoch()
    cache = _RANK_CACHE
    with _CACHE_LOCK:
        if cache["epoch"] != epoch:
            cache["epoch"] = epoch
            cache["data"] = {}
            cache["order"] = []
        # 缓存键需含排序参数：不同排序是不同的榜单，互不污染（tier3 亦纳入键）
        key = (strategy, limit, market, tier1, tier2, tier3, sort_by, order)
        if key in cache["data"]:
            return cache["data"][key]
    # 缓存未命中：在锁外完成排序计算，减少持锁时间
    result = scoring.rank_companies(
        _load_companies(), strategy, limit=limit, market=market, tier1=tier1, tier2=tier2,
        tier3=tier3, sort_by=sort_by, order=order,
    )
    with _CACHE_LOCK:
        # 计算期间若有写操作推进了 epoch（并发刷新/重置），本次排名基于过期
        # 公司数据：此时不再写入缓存，避免把旧数据挂到新 epoch 下、导致后续
        # 请求读到过期榜单；直接返回本次「尽力结果」，下一次请求会用新数据
        # 重算并正常缓存。用实时 db.data_epoch() 判定（而非进入函数时的快照），
        # 以捕获「计算期间」发生的并发写；epoch 未变 → 数据一致，正常写回缓存。
        if db.data_epoch() == epoch and key not in cache["data"]:
            cache["data"][key] = result
            cache["order"].append(key)
            if len(cache["order"]) > _RANK_CACHE_MAX:
                old = cache["order"].pop(0)
                cache["data"].pop(old, None)
    return result


def _node_heat(members):
    """环节热度：综合「平均涨跌」与「入选推荐的公司数」，归一化到 [0,100]。
    被 chain_tree 与 dashboard 共用，避免两处公式漂移。"""
    chg = [c["metrics"].get("change_pct") or 0 for c in members]
    avg_chg = round(sum(chg) / len(chg), 2) if chg else 0
    rec_cnt = sum(1 for c in members if c["strategy_tags"])
    heat = round(max(0, min(100, 50 + avg_chg * 2 + rec_cnt * 3)), 1)
    return heat, avg_chg, rec_cnt


def _members_by_tier2(companies):
    """按二级环节聚合公司，供 chain_tree / dashboard 热度共用。

    一次 O(n) 遍历建索引，避免在两处各自对全公司列表按 tier2 反复过滤
    （O(环节数 × 公司数)），规模扩大时优势更明显。
    """
    d = {}
    for c in companies:
        d.setdefault(c["tier2"], []).append(c)
    return d


def _company_summary(c):
    m = c["metrics"]
    return {
        "id": c["id"], "ticker": c["ticker"], "name": c["name"], "market": c["market"],
        "tier1": c["tier1"], "tier2": c["tier2"], "tier3": c["tier3"],
        "industry": c["industry"], "main_business": c["main_business"],
        "ai_relevance": c["ai_relevance"], "market_cap": c["market_cap"],
        "change_pct": m.get("change_pct"), "price": m.get("price"),
        "strategy_tags": c["strategy_tags"],
        # 共识度：被多少策略纳入推荐池（策略标签数），用于「多策略共识」排序/展示。
        # 复用「加载→缓存」阶段已预计算的 c["consensus"]（单一事实来源，避免重复计算）
        "consensus": c.get("consensus", len(c.get("strategy_tags") or [])),
        # 结构化风险主题（加载期预计算，与 dashboard 风险高亮同源），前端可据此
        # 在列表/详情渲染风险徽标，便于投研时快速识别组合层风险暴露。
        "risk_themes": c.get("risk_themes", []),
        "data_source": c["data_source"],
        "updated_at": c["updated_at"],
    }


def _score_total(c, k):
    """安全取某策略总分；缺失时返回 0，避免在线刷新/数据缺口导致接口崩溃。"""
    return (c.get("scores") or {}).get(k, {}).get("total", 0)


def _best_level(c):
    """取该公司在 5 策略中的最高总分及对应推荐等级，供列表 level 过滤/排序。"""
    best_t = 0.0
    for v in (c.get("scores") or {}).values():
        t = v.get("total", 0) or 0
        if t > best_t:
            best_t = t
    return best_t, models.level_from_score(best_t)


# ---------------------------------------------------------------------------
# 接口
# ---------------------------------------------------------------------------
@app.get("/api/health")
def health():
    conn = _conn()
    n = db.count_companies(conn)
    conn.close()
    return {
        "status": "ok", "companies": n, "version": config.STRATEGY_VERSION,
        # 数据源可用性（供运维/前端判断「在线刷新会走哪些来源」）：tushare 需 token，
        # akshare/yfinance 仅看是否已安装；不触发网络，保证健康检查始终轻快。
        "data_sources": ingestion.source_status(),
    }


@app.get("/api/meta")
def meta():
    companies = _load_companies()
    updated = [c["updated_at"] for c in companies if c["updated_at"]]
    sources = sorted({c["data_source"] for c in companies})
    # 共识度分布：被 N 个策略共同推荐的公司数（N=0..5）。
    # 例如 {5: 3} 表示有 3 家公司同时被全部 5 个策略推荐，是「多策略共识」最强的标的。
    dist = dict(Counter(len(c.get("strategy_tags") or []) for c in companies))
    # 最大共识度（被最多策略推荐的公司所覆盖的策略数），供前端/文档动态显示
    # 「多策略共识」信号的真实门槛（>=4 才有区分度，见 dashboard 实现），避免硬编码 2。
    consensus_max = max(dist) if dist else 0
    return {
        "version": config.STRATEGY_VERSION,
        "strategy_weights_hash": config.STRATEGY_WEIGHTS_HASH,
        "company_count": len(companies),
        "tier1": models.TIER1_LIST,
        "tier2": models.TIER2_LIST,
        "strategies": {k: models.STRATEGIES[k]["name"] for k in models.STRATEGY_KEYS},
        "data_sources": sources,
        "consensus_distribution": dist,
        "consensus_max": consensus_max,
        "levels": config.LEVELS,
        "level_thresholds": config.LEVEL_THRESHOLDS,
        "latest_updated_at": max(updated) if updated else None,
        "offline_cache": True,
    }



@app.get("/api/companies")
def list_companies(market: str = None, tier1: str = None, tier2: str = None, tier3: str = None,
                   q: str = None, limit: int = None, level: str = None, sort: str = None):
    # 入参健壮性：非法 level 显式返回 400 + 合法等级清单，与「未知策略 / 无效对比 id」
    # 的处理风格一致；避免无效等级静默返回空列表、让前端误以为无数据。
    if level and level not in models.LEVELS:
        return JSONResponse(status_code=400, content={
            "error": f"未知推荐等级：{level}", "valid_levels": models.LEVELS,
        })
    companies = _load_companies()
    out = []
    ql = q.lower() if q else None
    for c in companies:
        if market and c["market"] != market:
            continue
        if tier1 and c["tier1"] != tier1:
            continue
        if tier2 and c["tier2"] != tier2:
            continue
        # tier3（三级标签）过滤：与 tier1/tier2 同源（见 scoring.rank_companies）。
        if tier3 and c["tier3"] != tier3:
            continue
        # 复用加载期预计算的搜索关键字（含 tier1/industry，大小写不敏感）
        if ql and ql not in c.get("_search_key", ""):
            continue
        s = _company_summary(c)
        s["best_total"] = c.get("best_total", 0)
        s["best_level"] = c.get("best_level", "谨慎")
        # 推荐等级过滤（取 5 策略最高分对应等级）
        if level and s["best_level"] != level:
            continue
        out.append(s)
    # 显式排序（默认不排序，保持加载自然序）
    if sort:
        key = sort.lower()
        if key == "market_cap":
            out.sort(key=lambda x: -(x.get("market_cap") or 0))
        elif key == "name":
            out.sort(key=lambda x: x.get("name") or "")
        elif key == "market":
            out.sort(key=lambda x: x.get("market") or "")
        elif key == "level":
            out.sort(key=lambda x: -x.get("best_total", 0))
        elif key == "ai_relevance":
            out.sort(key=lambda x: -(x.get("ai_relevance") or 0))
        elif key == "consensus":
            # 共识度：被多少策略纳入推荐池（策略标签数），降序。
            # 复用「加载→缓存」阶段已预计算的 c["consensus"]（单一事实来源，
            # 与列表/详情/对比返回字段一致），避免在此重新遍历 strategy_tags 计数。
            out.sort(key=lambda x: -x.get("consensus", 0))
    if limit is not None and limit > 0:
        out = out[:limit]
    return {"count": len(out), "items": out}


@app.get("/api/companies/{cid}")
def company_detail(cid: str):
    # 加载全部公司（命中内存缓存则零 IO），用于定位目标与可比公司。
    # 目标公司优先用 id 索引 O(1) 定位（与缓存同生命周期、同把锁重建，不会失配）；
    # 索引未命中再回退到全量扫描，覆盖极端竞态（缓存恰在重建）。
    companies = _load_companies()
    c = _COMPANY_BY_ID.get(cid)
    if c is None:
        c = next((x for x in companies if x["id"] == cid), None)
    if not c:
        return JSONResponse(status_code=404, content={"error": "未找到该公司"})
    # 剔除内部缓存字段（搜索关键字），避免泄漏给前端
    c = {k: v for k, v in c.items() if k != "_search_key"}
    peers = [x for x in companies if x["tier2"] == c["tier2"] and x["id"] != cid]
    peers = [_company_summary(p) for p in peers[:8]]
    return {"company": c, "peers": peers}


@app.get("/api/chain/tree")
def chain_tree():
    companies = _load_companies()
    by_t2 = _members_by_tier2(companies)
    tree = {}
    for t1, t2map in models.CHAIN_TAXONOMY.items():
        tree[t1] = {}
        for t2, tags in t2map.items():
            members = by_t2.get(t2, [])
            heat, avg_chg, rec_cnt = _node_heat(members)
            tree[t1][t2] = {
                "tags": tags, "count": len(members), "avg_change_pct": avg_chg,
                "recommendation_count": rec_cnt, "heat": heat,
            }
    return {"tree": tree}


@app.get("/api/chain/nodes/{tier2}")
def chain_node(tier2: str, market: str = None):
    companies = _load_companies()
    out = [c for c in companies if c["tier2"] == tier2]
    if market:
        out = [c for c in out if c["market"] == market]
    return {"tier2": tier2, "count": len(out), "items": [_company_summary(c) for c in out]}


@app.get("/api/recommendations/{strategy}")
def recommendations(strategy: str, market: str = None, tier1: str = None, tier2: str = None,
                    tier3: str = None, limit: int = None, excluded: str = None,
                    sort_by: str = None, order: str = None, level: str = None):
    if strategy not in models.STRATEGY_KEYS:
        return JSONResponse(status_code=400, content={"error": "未知策略"})
    # 入参健壮性：非法 level 显式返回 400 + 合法等级清单，与「未知策略 / 无效对比 id」
    # 的处理风格一致；避免无效等级静默返回空列表、让前端误以为无数据。
    if level and level not in models.LEVELS:
        return JSONResponse(status_code=400, content={
            "error": f"未知推荐等级：{level}", "valid_levels": models.LEVELS,
        })
    # 「排除过滤」对称语义：
    #  - excluded=0/false/no  → 仅看未排除项（语义修正见下）；
    #  - excluded=1/true/yes  → 仅看被排除项（与被排除条件命中相关的标的，便于审计/复核）；
    #  - 省略                  → 完整榜单（含排除项，但排除项仍带「已排除」标记与原因）。
    # 二者均不改变 _rank_companies 的排序结果，仅在上游按标记裁剪后再连续编号/截断，
    # 保证 count 与用户预期一致；前端当前只用 excluded=0（「仅看未排除」复选框），
    # excluded=1 为新增的对称分支（向后兼容，不影响旧调用）。
    ex = str(excluded).lower() if excluded is not None else None
    only_unexcluded = ex in ("0", "false", "no")
    only_excluded = ex in ("1", "true", "yes")
    # 取「全量排名」用于后续裁剪：limit 一律不在 _rank_companies 内应用，而是等
    # 排除 + 等级 全部过滤完成后再统一截断——否则「先按 limit 截断再过滤」会让
    # 组合过滤（如 仅未排除 + 观察 + limit）结果失真（历史缺陷，已修复）。
    recs = _rank_companies(strategy, limit=None,
                           market=market, tier1=tier1, tier2=tier2, tier3=tier3,
                           sort_by=sort_by, order=order or "desc")

    def _renumber(items):
        out = []
        for i, r in enumerate(items, 1):
            r2 = dict(r)
            r2["rank"] = i
            out.append(r2)
        return out

    if only_unexcluded:
        recs = _renumber([r for r in recs if not r["excluded"]])
    elif only_excluded:
        recs = _renumber([r for r in recs if r["excluded"]])
    # 推荐等级过滤（与 /api/companies 的 level 同源：取该策略推荐等级）。
    # 作为服务端裁剪，把「等级 + 排除 + 排序」组合语义收敛到后端，便于前端复用；
    # 裁剪后重新连续编号，保证 rank 与 count 一致（与上方 excluded 分支同构）。
    if level:
        recs = _renumber([r for r in recs if r["level"] == level])
    # 所有过滤完成后再统一按 limit 截断，保证 rank 连续且组合语义正确。
    if limit:
        recs = recs[:limit]
    meta = models.STRATEGIES[strategy]
    return {
        "strategy": strategy, "strategy_name": meta["name"],
        "definition": meta["definition"], "scenario": meta["scenario"],
        "weights": meta["weights"], "dims": meta["dims"],
        "exclude": meta["exclude"], "risk": meta["risk"],
        "only_unexcluded": only_unexcluded,
        "level_filter": level,
        "sort_by": sort_by or "total", "order": (order or "desc").lower(),
        "count": len(recs), "items": recs,
    }


@app.get("/api/dashboard")
def dashboard():
    companies = _load_companies()
    total = len(companies)
    up = sum(1 for c in companies if (c["metrics"].get("change_pct") or 0) > 0)
    down = sum(1 for c in companies if (c["metrics"].get("change_pct") or 0) < 0)
    # 环节热度（统一索引，避免对全公司列表反复按环节过滤）
    by_t2 = _members_by_tier2(companies)
    heat = []
    for t2 in models.TIER2_LIST:
        members = by_t2.get(t2)
        if not members:
            continue
        h, avg_chg, rec_cnt = _node_heat(members)
        heat.append({"tier2": t2, "avg_change_pct": avg_chg, "count": len(members),
                     "recommendation_count": rec_cnt, "heat": h})
    heat.sort(key=lambda x: x["heat"], reverse=True)
    hot_nodes = sum(1 for h in heat if h["heat"] >= 60)
    # 策略入口（每策略取 top5，供前端展示）
    entries = []
    # 「已排除」统计复用上面已算出的每策略全量排名 full，不再对全公司列表
    # 额外扫描两遍（原实现分别按 sk 与「任一策略」遍历 companies，O(策略×公司) 重复两遍）；
    # 这里在生成 entries 的同时用 full 累积 excluded_by_strategy 与全局去重集合，
    # 语义不变（全局=至少在一个策略被排除的公司数；by_strategy=各策略排除数），
    # 但省去两次全量扫描，与「榜单/信号复用同一份排名」的设计意图一致（见 selftest #16）。
    excluded_by_strategy = {}
    all_excluded_ids = set()
    for sk in models.STRATEGY_KEYS:
        # 每策略仅做一次全量排名，复用为 top5 入口与「已排除」统计，
        # 避免原先分别请求 limit=5 与全量导致的两次排序；
        # 同时显式保证 top5[0] 即榜首（与 /api/recommendations 一致，见 selftest #16）。
        full = _rank_companies(sk)
        recs = full[:5]
        avg_chg = round(sum((r.get("change_pct") or 0) for r in recs) / len(recs), 2) if recs else 0
        excl_ids = {r["id"] for r in full if r["excluded"]}
        excluded_by_strategy[sk] = len(excl_ids)
        all_excluded_ids |= excl_ids
        entries.append({
            "strategy": sk, "name": models.STRATEGIES[sk]["name"],
            "definition": models.STRATEGIES[sk]["definition"],
            "top5": [{"name": r["name"], "ticker": r["ticker"], "total": r["total"],
                      "level": r["level"]} for r in recs],
            "avg_change_pct": avg_chg,
            "excluded_count": len(excl_ids),
        })
    # 全局排除数 = 至少在一个策略被排除的公司数（去重，避免多策略排除重复计数）
    excluded_total = len(all_excluded_ids)
    # 最新信号：直接复用上面已算出的 top5 榜首，避免对每个策略再做一次 limit=1 排序
    # （top1 ⊂ top5，结果完全一致，省去 5 次重复全量排序与 5 个缓存条目）。
    signals = []
    for ent in entries:
        if ent["top5"]:
            r = ent["top5"][0]
            signals.append(f"【{ent['name']}】榜首：{r['name']}（得分{r['total']}，{r['level']}）")
    top_heat = heat[0] if heat else None
    if top_heat:
        signals.append(f"热度最高环节：{top_heat['tier2']}（热度{top_heat['heat']}，均涨跌{top_heat['avg_change_pct']}%）")
    # 超跌修复候选：在「深跌且财务稳定」的标的中取回撤最深者（更聚焦、更可解释）
    rebound = [c for c in companies if c["metrics"].get("max_drawdown_12m", 0) > 30
               and c["metrics"].get("financial_stability", 0) > 60]
    if rebound:
        rebound.sort(key=lambda c: c["metrics"].get("max_drawdown_12m", 0), reverse=True)
        top = rebound[0]
        signals.append(f"超跌修复候选：{top['name']}（近12月回撤{top['metrics']['max_drawdown_12m']}%，财务稳定）")
    # 多策略共识：被最多策略共同推荐的公司（标签数最多），是跨策略一致性最强的标的。
    # 信号降噪（优化）：种子库中「被 >=3 个策略推荐」几乎覆盖全部公司（共识度分布
    # 为 {3:2, 4:23, 5:27}），原阈值 >=2 对所有 52 家恒成立、信号毫无区分度；
    # 且并列公司（如 27 家五策略共识）以 max() 取首序，结果随列表顺序任意。
    # 改为：仅当存在「被 >=4 个策略推荐」的公司时才给出信号（覆盖度收敛、去噪）；
    # 并列时以 best_total（5 策略最高分）做稳定二次排序，避免顺序依赖的任意性。
    # 防御：companies 为空（极端情况下 DB 被清空且尚未重建）时 max() 会抛 ValueError，
    # 这里先判空，保证 dashboard 永远可返回而非 500。
    if companies:
        cons = max(
            companies,
            key=lambda c: (len(c.get("strategy_tags") or []), c.get("best_total", 0)),
        )
    else:
        cons = None
    cons_n = len(cons.get("strategy_tags") or []) if cons else 0
    if cons and cons_n >= 4:
        signals.append(f"多策略共识：{cons['name']}（{cons_n}个策略共同推荐）")
    # 风险高亮（鲁棒：基于指标阈值统计组合层风险主题，而非脆弱的字符串子串匹配）。
    # 直接复用「加载→缓存」阶段已预计算的 c["risk_themes"]（单一事实来源，零重复重算）。
    risk_counter = {}
    for c in companies:
        for th in c.get("risk_themes", []):
            risk_counter[th] = risk_counter.get(th, 0) + 1
    risks = sorted(risk_counter.items(), key=lambda x: x[1], reverse=True)[:5]
    updated = [c["updated_at"] for c in companies if c["updated_at"]]
    return {
        "total": total, "up": up, "down": down, "hot_nodes": hot_nodes,
        "latest_updated_at": max(updated) if updated else None,
        "excluded": {"total": excluded_total, "by_strategy": excluded_by_strategy},
        "heat": heat, "entries": entries, "signals": signals,
        "risks": [{"risk": k, "count": v} for k, v in risks],
    }


# ---------------------------------------------------------------------------
# 个股价格序列（K线/走势图）与评分历史（趋势线）
# ---------------------------------------------------------------------------
@app.get("/api/companies/{cid}/prices")
def company_prices(cid: str):
    """个股收盘价序列（K线/走势图）。未上市公司返回空（与 price=null 一致）。"""
    conn = _conn()
    try:
        if not db.get_by_id(conn, cid):
            return JSONResponse(status_code=404, content={"error": "未找到该公司"})
        items = db.get_price_history(conn, cid)
    finally:
        db.close_conn(conn)
    return {"company_id": cid, "count": len(items), "items": items}


@app.get("/api/companies/{cid}/score-history")
def company_score_history(cid: str):
    """个股 5 策略评分历史快照（趋势线）。每次刷新/种子构建各一条时点。"""
    conn = _conn()
    try:
        if not db.get_by_id(conn, cid):
            return JSONResponse(status_code=404, content={"error": "未找到该公司"})
        items = db.get_score_history(conn, cid)
    finally:
        db.close_conn(conn)
    return {"company_id": cid, "count": len(items), "items": items}


# ---------------------------------------------------------------------------
# 自选股（用户关注列表，跨刷新/重启持久化；reset 不清空）
# ---------------------------------------------------------------------------
@app.get("/api/watchlist")
def watchlist():
    companies = _load_companies()
    conn = _conn()
    try:
        rows = db.list_watchlist(conn)
    finally:
        db.close_conn(conn)
    # 复用 id 索引定位关注公司，拼出 summary（含添加时间）；已不在库的公司跳过
    out = []
    for w in rows:
        c = _COMPANY_BY_ID.get(w["company_id"])
        if not c:
            continue
        s = _company_summary(c)
        s["best_total"] = c.get("best_total", 0)
        s["best_level"] = c.get("best_level", "谨慎")
        s["added_at"] = w["added_at"]
        s["note"] = w["note"]
        out.append(s)
    return {"count": len(out), "items": out}


@app.post("/api/watchlist/{cid}")
def watchlist_add(cid: str, payload: dict = None):
    companies = _load_companies()
    if cid not in _COMPANY_BY_ID:
        return JSONResponse(status_code=404, content={"error": "未找到该公司", "valid_hint": "可用 /api/companies 查询有效 id"})
    note = (payload or {}).get("note", "")
    conn = _conn()
    try:
        added = db.add_watchlist(conn, cid, note=note)
    finally:
        db.close_conn(conn)
    return {"ok": True, "added": added, "company_id": cid}


@app.delete("/api/watchlist/{cid}")
def watchlist_remove(cid: str):
    conn = _conn()
    try:
        removed = db.remove_watchlist(conn, cid)
    finally:
        db.close_conn(conn)
    return {"ok": True, "removed": removed, "company_id": cid}


# ---------------------------------------------------------------------------
# 策略实验室：用自定义权重对现有 subscores 重新加权排序（不入主库，仅交互推演）
# ---------------------------------------------------------------------------
@app.post("/api/score-lab")
async def score_lab(payload: dict = None):
    """用自定义权重重排某策略榜单。

    body: {strategy: "composite", weights: {dim: w, ...}, ids?: [...], limit?: N}
    - strategy 默认 composite；weights 为该策略维度的自定义权重（不必合计 100，
      按实际和归一，与 scoring.compute_total 一致）；
    - ids 省略则对全部公司排序；limit 截断前 N；
    - 只对已存的 subscores 重新加权，不重算 dims（dims 不随权重变化），不入库、
      不改 strategy_tags，仅返回推演结果，保证可追溯（主榜单不受污染）。
    """
    payload = payload or {}
    sk = payload.get("strategy", "composite")
    if sk not in models.STRATEGY_KEYS:
        return JSONResponse(status_code=400, content={"error": f"未知策略：{sk}", "valid": models.STRATEGY_KEYS})
    weights = payload.get("weights") or {}
    valid_dims = models.STRATEGIES[sk]["weights"]
    # 只接受该策略已有维度；未提供的维度默认权重 0（即该维度不参与本次推演）
    custom = {d: float(weights.get(d, 0) or 0) for d in valid_dims}
    wsum = sum(custom.values())
    companies = _load_companies()
    ids = payload.get("ids") or None
    limit = payload.get("limit")
    recs = []
    for c in companies:
        if ids and c["id"] not in set(ids):
            continue
        s = (c.get("scores") or {}).get(sk)
        if not s:
            continue
        subs = s.get("subscores", {})
        # 按自定义权重加权（wsum 为 0 时回落中性 50，避免除零）
        total = round(sum(subs.get(d, 50.0) * custom[d] for d in custom) / (wsum or 1), 1) if wsum else 50.0
        recs.append({
            "id": c["id"], "ticker": c.get("ticker"), "name": c.get("name"),
            "market": c.get("market"), "tier1": c.get("tier1"), "tier2": c.get("tier2"),
            "total": total, "level": models.level_from_score(total),
            "subscores": subs, "original_total": s.get("total"),
        })
    recs.sort(key=lambda r: (-r["total"], r.get("name") or r.get("ticker") or ""))
    for i, r in enumerate(recs, 1):
        r["rank"] = i
    if limit:
        recs = recs[:int(limit)]
    return {
        "strategy": sk, "weights": custom, "weights_sum": round(wsum, 1),
        "normalized": {d: round(custom[d] / wsum * 100, 1) for d in custom} if wsum else {},
        "count": len(recs), "items": recs,
    }


# ---------------------------------------------------------------------------
# 卡脖子传导：上游受限 → 中/下游受益/受影响环节链路（供图谱页「传导模式」）
# ---------------------------------------------------------------------------
@app.get("/api/chain/propagation")
def chain_propagation(tier2: str = None):
    """给定一个环节，按产业链层级（上游→中游→下游）推导其下游传导链。

    - 选中上游环节 → 下游 = 全部中游 + 下游环节；选中中游 → 下游 = 全部下游环节；
    - 每个「受影响下游环节」给出代表公司数与平均 bottleneck 策略总分（卡脖子受益强度），
      以及该环节的入选公司（bottleneck top3）；
    - 供前端图谱页「传导模式」高亮链路与排序，体现「上游卡脖子→下游国产替代受益」逻辑。
    """
    companies = _load_companies()
    by_t2 = _members_by_tier2(companies)
    if tier2 and tier2 not in models.TIER2_LIST:
        return JSONResponse(status_code=400, content={"error": f"未知环节：{tier2}", "valid": models.TIER2_LIST})
    # 环节在产业链中的层级序号（上游 0 / 中游 1 / 下游 2）
    tier1_of = {t2: t1 for t1, t2map in models.CHAIN_TAXONOMY.items() for t2 in t2map}
    level_of = {"上游": 0, "中游": 1, "下游": 2}
    sel_level = level_of.get(tier1_of.get(tier2), -1) if tier2 else -1
    targets = []
    for t2 in models.TIER2_LIST:
        if not tier2 or t2 == tier2:
            continue
        t1 = tier1_of.get(t2)
        if level_of.get(t1, 9) <= sel_level:
            continue  # 仅传导到「更下游」环节
        members = by_t2.get(t2, [])
        if not members:
            continue
        b_scores = [((m.get("scores") or {}).get("bottleneck") or {}).get("total", 0) for m in members]
        avg_b = round(sum(b_scores) / len(b_scores), 1) if b_scores else 0
        top = sorted(members, key=lambda m: -(((m.get("scores") or {}).get("bottleneck") or {}).get("total", 0)))[:3]
        targets.append({
            "tier2": t2, "tier1": t1, "count": len(members),
            "avg_bottleneck": avg_b,
            "companies": [{"id": m["id"], "name": m["name"], "ticker": m.get("ticker"),
                           "bottleneck": ((m.get("scores") or {}).get("bottleneck") or {}).get("total", 0)}
                          for m in top],
        })
    targets.sort(key=lambda x: x["avg_bottleneck"], reverse=True)
    return {
        "source": tier2, "source_tier1": tier1_of.get(tier2) if tier2 else None,
        "source_level": sel_level,
        "count": len(targets), "targets": targets,
    }


@app.get("/api/compare")
def compare(ids: str = None):
    id_list = [i.strip() for i in (ids or "").split(",") if i.strip()][:5]
    # 入参健壮性：空 ids（如直接打开 #/compare 或手抖清空）或全为无效 id 时，
    # 原实现会返回空 radar/bar/table，前端 ECharts 渲染空白、无提示，体验差。
    # 此处显式返回 400 + 未知 id 清单，前端 api() 会把 error 文案直接吐给用户。
    if not id_list:
        return JSONResponse(status_code=400,
                            content={"error": "请提供对比公司 id，例如 ?ids=NVDA,MSFT",
                                     "hint": "可用 /api/companies 查询有效 id"})
    companies = _load_companies()
    # 复用加载期已构建的 id 索引（与 _COMPANY_CACHE 同生命周期、同一把锁重建，
    # 永不与之失配），避免每次对比请求对全公司列表做 O(n) 线性建字典。
    by_id = _COMPANY_BY_ID
    chosen = [by_id[i] for i in id_list if i in by_id]
    unknown = [i for i in id_list if i not in by_id]
    if not chosen:
        return JSONResponse(status_code=400,
                            content={"error": "未找到可对比的公司", "unknown_ids": unknown,
                                     "hint": "可用 /api/companies 查询有效 id"})
    strategy_names = [models.STRATEGIES[k]["name"] for k in models.STRATEGY_KEYS]
    radar = {
        "indicators": strategy_names,
        "series": [{"name": c["name"], "values": [round(_score_total(c, k), 1)
                   for k in models.STRATEGY_KEYS]} for c in chosen],
    }
    # 维度对比（取综合评分的细分维度）
    comp_dims = ["growth", "profitability", "safety", "valuation", "position", "momentum"]
    comp_labels = [models.STRATEGIES["composite"]["dims"][d] for d in comp_dims]
    bar = {
        "dims": comp_labels,
        "series": [{"name": c["name"],
                    "values": [(c.get("scores") or {}).get("composite", {}).get("subscores", {}).get(d, 0)
                               for d in comp_dims]}
                   for c in chosen],
    }
    table = []
    for c in chosen:
        m = c["metrics"]
        table.append({
            "id": c["id"], "name": c["name"], "ticker": c["ticker"], "market": c["market"],
            "tier1": c["tier1"], "tier2": c["tier2"], "market_cap": c["market_cap"],
            "ai_relevance": c["ai_relevance"], "change_pct": m.get("change_pct"),
            "pe": m.get("pe"), "pb": m.get("pb"), "ps": m.get("ps"),
            "revenue_growth": m.get("revenue_growth"), "profit_growth": m.get("profit_growth"),
            "gross_margin": m.get("gross_margin"), "net_margin": m.get("net_margin"),
            "roe": m.get("roe"), "debt_ratio": m.get("debt_ratio"),
            "rnd_ratio": m.get("rnd_ratio"),
            "scores": {k: _score_total(c, k) for k in models.STRATEGY_KEYS},
            "strategy_tags": c["strategy_tags"],
        })
    return {"companies": table, "radar": radar, "bar": bar}


@app.get("/api/strategies")
def strategies():
    return {"strategy_weights_hash": config.STRATEGY_WEIGHTS_HASH, "items": [
        {"key": k, "name": models.STRATEGIES[k]["name"],
         "definition": models.STRATEGIES[k]["definition"],
         "scenario": models.STRATEGIES[k]["scenario"],
         "weights": models.STRATEGIES[k]["weights"],
         "dims": models.STRATEGIES[k]["dims"],
         "exclude": models.STRATEGIES[k]["exclude"],
         "risk": models.STRATEGIES[k]["risk"]}
        for k in models.STRATEGY_KEYS
    ]}


@app.post("/api/refresh")
async def refresh(limit: int = None):
    summary = await autoupdate.trigger_now(limit)
    return {"ok": True, **summary}


@app.get("/api/update/status")
def update_status():
    """自动更新激活状态（含倒计时），供前端轮询。"""
    conn = _conn()
    try:
        st = autoupdate.get_status(conn)
    finally:
        conn.close()
    return st


@app.post("/api/update/activate")
async def update_activate(payload: dict = None):
    """激活 / 暂停自动更新。body: {enabled, interval_hours?, limit?}。"""
    payload = payload or {}
    enabled = bool(payload.get("enabled", False))
    ih = payload.get("interval_hours")
    limit = payload.get("limit")
    conn = _conn()
    try:
        st = autoupdate.activate(conn, enabled, interval_hours=ih, limit=limit)
    finally:
        db.close_conn(conn)
    return {"ok": True, **st}


@app.post("/api/update/now")
async def update_now(limit: int = None):
    """手动立即触发一次在线刷新（与自动更新共用刷新逻辑/状态）。"""
    summary = await autoupdate.trigger_now(limit)
    return {"ok": True, **summary}


@app.post("/api/reset")
def reset():
    conn = _conn()
    try:
        n = ingestion.reset_to_seed(conn)
    finally:
        db.close_conn(conn)
    return {"ok": True, "companies": n}


# ---------------------------------------------------------------------------
# 静态前端（SPA，hash 路由，离网可加载）
# ---------------------------------------------------------------------------
app.mount("/", StaticFiles(directory=config.STATIC_DIR, html=True), name="static")
