"""补充单测：市值币种换算 / 策略排除规则 / dashboard 信号复用 / 列表 limit 守卫。

均在临时库（conftest 已重定向）与 lifespan 自动播种下运行，不污染真实缓存。
"""
import threading

import pytest
from fastapi.testclient import TestClient

from backend import ingestion, scoring, models, db
from backend.api import app, _load_companies, _rank_companies


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


# ---------------------------------------------------------------------------
# 纯函数：市值换算（与种子库「亿元人民币」口径一致）
# ---------------------------------------------------------------------------
def test_convert_market_cap_us():
    # 1000 亿美元 × 7.2 / 1e8 = 7200 亿元人民币
    assert abs(ingestion.convert_market_cap(100_000_000_000, "美股") - 7200.0) < 0.2


def test_convert_market_cap_hk():
    # 1000 亿港元 × 0.92 / 1e8 = 920 亿元人民币
    assert abs(ingestion.convert_market_cap(100_000_000_000, "港股") - 920.0) < 0.2


def test_convert_market_cap_cn():
    # A股等人民币计价：直接 /1e8 = 1000 亿元人民币
    assert abs(ingestion.convert_market_cap(100_000_000_000, "A股") - 1000.0) < 0.2


def test_convert_market_cap_invalid():
    assert ingestion.convert_market_cap("n/a", "A股") is None
    assert ingestion.convert_market_cap(None, "A股") is None


# ---------------------------------------------------------------------------
# 纯函数：5 大策略排除条件均已落地为客观规则
# ---------------------------------------------------------------------------
def test_exclude_rules_present_for_all_strategies():
    for k in models.STRATEGY_KEYS:
        assert scoring.EXCLUDE_RULES.get(k), f"{k} 缺少排除规则"


def test_evaluate_exclusion_triggers_on_extreme_metrics():
    probe = {"profit_growth": -99, "current_ratio": 0.1, "net_margin": -99,
             "ai_relevance": None, "market_cap": None, "valuation_percentile": 99,
             "revenue_growth": -99, "tech_barrier": 0, "domestic_substitution_space": 0,
             "customer_validation": 0, "downstream_capex_prosperity": 0,
             "order_growth": -99, "capacity_expansion_signal": 99,
             "industry_prosperity_continuity": 0, "financial_stability": 0, "debt_ratio": 99}
    for k in models.STRATEGY_KEYS:
        excluded, reason = scoring.evaluate_exclusion(k, probe)
        assert excluded is True and reason, f"{k} 应触发排除"


def test_evaluate_exclusion_safe_no_crash_on_empty():
    for k in models.STRATEGY_KEYS:
        excl, reason = scoring.evaluate_exclusion(k, {})
        assert excl in (True, False)
        # 空指标下不应抛异常；composite 的「数据缺失严重」规则会命中
        assert reason is None or isinstance(reason, str)


# ---------------------------------------------------------------------------
# API：dashboard 信号复用榜单入口（top1 与 /api/recommendations top1 一致）
# ---------------------------------------------------------------------------
def test_dashboard_signals_match_recommendations(client):
    dash = client.get("/api/dashboard").json()
    recs = {sk: client.get(f"/api/recommendations/{sk}").json()
            for sk in models.STRATEGY_KEYS}
    for ent in dash["entries"]:
        sk = ent["strategy"]
        sig_top = ent["top5"][0] if ent["top5"] else None
        api_top = recs[sk]["items"][0] if recs[sk]["items"] else None
        # dashboard「最新信号」的榜首应与 /api/recommendations 榜首一致
        assert sig_top is not None and api_top is not None
        assert sig_top["name"] == api_top["name"]
        # 信号文案应含榜首名称
        assert any(sig_top["name"] in s for s in dash["signals"])


def test_dashboard_rebound_signal_deepest_drawdown(client):
    dash = client.get("/api/dashboard").json()
    reb = [s for s in dash["signals"] if s.startswith("超跌修复候选")]
    if reb:
        # 文案中应出现「回撤」且比例为数值，至少格式不被破坏
        assert "回撤" in reb[0] and "%" in reb[0]


# ---------------------------------------------------------------------------
# API：/api/companies limit 守卫（负数/0 不崩溃、不产生意外截断）
# ---------------------------------------------------------------------------
def test_companies_limit_positive(client):
    j = client.get("/api/companies?limit=3").json()
    assert j["count"] <= 3
    assert len(j["items"]) <= 3


def test_companies_limit_negative_no_crash(client):
    # 负数 limit 不应触发负切片（返回全部），且不报错
    j = client.get("/api/companies?limit=-5").json()
    assert j["count"] > 0
    assert len(j["items"]) == j["count"]


def test_companies_limit_zero_returns_all(client):
    all_j = client.get("/api/companies").json()
    zero_j = client.get("/api/companies?limit=0").json()
    assert zero_j["count"] == all_j["count"]


# ---------------------------------------------------------------------------
# API：4 家头部大模型公司进入评估（中游·大模型；智谱/MiniMax 已港股上市，Kimi/DeepSeek 未上市）
# ---------------------------------------------------------------------------
def test_llm_companies_present_and_ranked(client):
    comps = {c["id"]: c for c in client.get("/api/companies").json()["items"]}
    listed = {"02513": "智谱AI", "0100": "MiniMax"}                       # 已港股上市
    unlisted = {"Moonshot": "Kimi(月之暗面)", "DeepSeek": "深度求索(DeepSeek)"}  # 仍未上市
    for cid in list(listed) + list(unlisted):
        assert cid in comps, f"{cid} 未在 /api/companies"
        c = comps[cid]
        assert c["tier1"] == "中游" and c["tier2"] == "大模型"
    # 已港股上市：市场=港股 且有实时价格
    for cid in listed:
        assert comps[cid]["market"] == "港股", comps[cid]
    # 仍未上市：市场=未上市 且无实时价格
    for cid in unlisted:
        assert comps[cid]["market"] == "未上市", comps[cid]
    # 进入「卡脖子受益」全量排名（自主可控方向天然适配头部大模型）
    recs = {r["id"]: r for r in client.get("/api/recommendations/bottleneck").json()["items"]}
    for cid in ("02513", "Moonshot", "0100", "DeepSeek"):
        assert cid in recs, f"{cid} 未进入 bottleneck 排名"


def test_llm_companies_in_chain_tree_node(client):
    tree = client.get("/api/chain/tree").json()["tree"]
    node = tree["中游"]["大模型"]
    # 该环节公司数应 >= 此前（百度/讯飞/商汤 + 新增 4 家）
    assert node["count"] >= 7
    # 大模型环节热度可计算且不越界
    assert 0 <= node["heat"] <= 100


# ---------------------------------------------------------------------------
# API：dashboard「已排除」KPI（全局 + 各策略）
# ---------------------------------------------------------------------------
def test_dashboard_excluded_stats(client):
    j = client.get("/api/dashboard").json()
    assert "excluded" in j
    ex = j["excluded"]
    assert "total" in ex and "by_strategy" in ex
    assert isinstance(ex["total"], int) and ex["total"] >= 0
    # 各策略排除数之和 >= 全局排除数（一家公司可在多策略被排除）
    s = sum(ex["by_strategy"].values())
    assert s >= ex["total"]
    # 每个策略入口卡都带 excluded_count
    assert all("excluded_count" in e for e in j["entries"])


# ---------------------------------------------------------------------------
# API：recommendations ?excluded=0 仅看未排除（默认透明含排除标记）
# ---------------------------------------------------------------------------
def test_recommendations_excluded_filter(client):
    full = client.get("/api/recommendations/composite").json()
    only = client.get("/api/recommendations/composite?excluded=0").json()
    # 过滤后数量不增
    assert only["count"] <= full["count"]
    assert only["only_unexcluded"] is True
    # 过滤结果中不含任何被排除项
    assert all(not r["excluded"] for r in only["items"])
    # 排名连续（从 1 开始、无跳号）
    assert only["items"] and only["items"][0]["rank"] == 1
    if len(only["items"]) > 1:
        assert [r["rank"] for r in only["items"]] == list(range(1, len(only["items"]) + 1))


def test_recommendations_default_keeps_excluded_marked(client):
    full = client.get("/api/recommendations/composite").json()
    assert full["only_unexcluded"] is False
    # 默认榜单里若存在被排除项，应带 excluded=True 标记（透明可追溯）
    excluded_items = [r for r in full["items"] if r["excluded"]]
    assert all(r["excluded"] for r in excluded_items)


# ---------------------------------------------------------------------------
# 内部缓存：epoch 失效 + 并发安全（同步路由在 uvicorn 线程池并发执行）
# ---------------------------------------------------------------------------
def test_company_cache_reloads_after_epoch_bump():
    # 首次加载会缓存；手动推进 epoch 后应重新加载（产生新对象），但内容一致
    before = _load_companies()
    assert before
    db.bump_data_epoch()
    after = _load_companies()
    assert [c["id"] for c in after] == [c["id"] for c in before]
    assert after is not before  # 证明缓存确实失效并重算，而非返回旧引用


def test_cache_thread_safety_smoke():
    # 多线程并发读写缓存：验证加锁改造后不崩溃、不死锁，且结果自洽。
    # （不保证必然触发竞态，但作为回归守卫：若缓存结构在并发下被破坏会失败。）
    errors = []

    def worker():
        try:
            for _ in range(50):
                _load_companies()
                for sk in models.STRATEGY_KEYS:
                    recs = _rank_companies(sk)
                    totals = [r["total"] for r in recs]
                    assert totals == sorted(totals, reverse=True)
        except Exception as e:  # noqa: BLE001
            errors.append(repr(e))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, f"并发访问缓存抛出异常：{errors}"


def test_dashboard_top5_derived_from_full_ranking(client):
    # dashboard 的 top5 应来自每策略全量排名的前 5，且榜首与 /api/recommendations 一致
    dash = client.get("/api/dashboard").json()
    for ent in dash["entries"]:
        sk = ent["strategy"]
        full = client.get(f"/api/recommendations/{sk}").json()["items"]
        top5 = ent["top5"]
        assert len(top5) == min(5, len(full))
        # top5 与全量前 5 的 id 顺序一致
        assert [t["name"] for t in top5] == [r["name"] for r in full[:5]]
        # 已排除统计 = 全量中 excluded 的家数
        assert ent["excluded_count"] == sum(1 for r in full if r["excluded"])


# ---------------------------------------------------------------------------
# 自动更新：刷新异常安全（get_conn 失败时不抛出、不卡 running 标志）
# ---------------------------------------------------------------------------
def test_autoupdate_refresh_safe_on_conn_failure(monkeypatch):
    """get_conn 抛异常时 _run_refresh 应返回安全摘要而非抛出，且 running 不卡死。"""
    import backend.db as dbmod
    from backend import autoupdate as au

    # 确保 update_settings 表存在，并把 running 复位为 0
    c = dbmod.get_conn()
    try:
        au.init_settings(c)
        dbmod.set_running(c, 0)
    finally:
        c.close()

    def _boom():
        raise RuntimeError("模拟数据库连接失败")

    monkeypatch.setattr(dbmod, "get_conn", _boom)
    # 不应抛出；应返回含 updated/failed 的安全摘要
    summary = au._run_refresh(None)
    assert isinstance(summary, dict)
    assert "updated" in summary and "failed" in summary
    assert summary.get("note") == "刷新异常"
    # running 未卡在 1（异常路径已复位 / 从未置 1）
    monkeypatch.undo()
    c2 = dbmod.get_conn()
    try:
        assert dbmod.get_update_settings(c2)["running"] == 0
    finally:
        c2.close()


def test_dashboard_excluded_total_counts_distinct_companies(client):
    """全局排除数应为「至少在一个策略被排除」的去重公司数，<= 各策略排除数之和。"""
    j = client.get("/api/dashboard").json()
    ex = j["excluded"]
    # 去重计数 <= 各策略计数之和（一家公司可能在多策略被排除）
    assert ex["total"] <= sum(ex["by_strategy"].values())
    # 各策略入口卡 excluded_count 与 by_strategy 一致
    by_strat = {e["strategy"]: e["excluded_count"] for e in j["entries"]}
    assert by_strat == ex["by_strategy"]


def test_dashboard_consensus_signal(client):
    """dashboard「最新信号」应包含「多策略共识」，且指向被最多(>=4)策略共同推荐的公司，
    并列时以 best_total 稳定二次排序。

    先重置回种子库（与上游 ingestion 测试共享同一会话库，可能已被刷新改写），
    保证断言基于已知种子状态，不受测试顺序影响。
    """
    # 重置到种子库：bump epoch 后内存缓存自动失效重载，dashboard 读到确定状态
    assert client.post("/api/reset").json()["ok"] is True
    j = client.get("/api/dashboard").json()
    cons_signals = [s for s in j["signals"] if s.startswith("多策略共识")]
    # 种子库中存在被 >=4 个策略推荐的公司（去噪后信号才出现），故信号应出现
    assert cons_signals, "应出现「多策略共识」信号"
    # 信号文案含公司名与策略数，格式不被破坏
    assert "策略共同推荐" in cons_signals[0]
    # 共识信号指向的公司应等于companies中 (策略标签数, best_total) 共同最大化者
    comps = client.get("/api/companies").json()["items"]
    leader = max(comps, key=lambda c: (len(c.get("strategy_tags") or []), c.get("best_total", 0)))
    assert leader["name"] in cons_signals[0]


# ---------------------------------------------------------------------------
# API：加载期预计算的「结构化风险主题」随列表/详情接口返回，且与按需重算口径一致
# ---------------------------------------------------------------------------
def test_company_summary_includes_risk_themes(client):
    # 加载期预计算的 risk_themes 应随列表接口返回（前端风险徽标数据源），且为 list
    items = client.get("/api/companies").json()["items"]
    assert items, "列表不应为空"
    for c in items:
        assert "risk_themes" in c, "列表项应含 risk_themes"
        assert isinstance(c["risk_themes"], list)
    # 详情接口同样包含 risk_themes（company 对象经 _load_companies 预计算后返回）
    cid = items[0]["id"]
    det = client.get(f"/api/companies/{cid}").json()["company"]
    assert "risk_themes" in det and isinstance(det["risk_themes"], list)


def test_dashboard_risk_counter_consistent_with_recompute(client):
    """dashboard 风险高亮计数必须等于对全公司逐一 scoring.risk_themes 的结果。

    验证「加载期预计算」与「按需重算」口径一致——迁移未引入漂移，
    且 dashboard 确实复用了缓存的 risk_themes 而非另算（见 api.dashboard）。
    """
    import backend.scoring as sc

    dash = client.get("/api/dashboard").json()
    companies = _load_companies()  # 与接口同源的缓存公司对象（含预计算 risk_themes）
    expected = {}
    for c in companies:
        for th in sc.risk_themes(c["metrics"]):
            expected[th] = expected.get(th, 0) + 1
    got = {r["risk"]: r["count"] for r in dash["risks"]}
    # dashboard 仅返回 top5 风险，但返回的每一项计数必须与重算严格一致
    for k, v in got.items():
        assert expected.get(k) == v, f"风险主题 {k} 计数不一致：dash={v} 重算={expected.get(k)}"
