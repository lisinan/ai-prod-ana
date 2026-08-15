"""数据接入层测试：港股市值 HKD→CNY 换算 / 离线刷新守卫 / 在线刷新换算落地。"""
import json
from backend import db, autoupdate, ingestion, seed_data, config


class _FakeClose:
    def dropna(self):
        return self

    def tolist(self):
        return [100.0, 110.0]


class _FakeHist:
    empty = False

    def __getitem__(self, key):
        return _FakeClose()


class _FakeFastInfo:
    def __init__(self, mc):
        self.market_cap = mc


class _FakeTicker:
    def __init__(self, sym, mc):
        self.sym = sym
        self._mc = mc

    def history(self, period=None, timeout=None):
        return _FakeHist()

    @property
    def fast_info(self):
        return _FakeFastInfo(self._mc)


class _FakeYF:
    def __init__(self, mc):
        self._mc = mc

    def Ticker(self, sym):
        return _FakeTicker(sym, self._mc)


def _fake_yf(market_cap):
    """构造一个最小化 yfinance 桩：history 返回可派生动量/分位的序列，
    fast_info.market_cap 返回固定市值（原生币种）。"""
    return _FakeYF(market_cap)


def test_convert_market_cap():
    # 1e11 原生币种元 -> /1e8 得「亿」，美股再 ×7.2，港股 ×0.92，A股不动
    assert ingestion.convert_market_cap(1e11, "美股") == 7200.0
    assert ingestion.convert_market_cap(1e11, "港股") == 920.0
    assert ingestion.convert_market_cap(1e11, "A股") == 1000.0
    assert ingestion.convert_market_cap(None, "美股") is None
    assert ingestion.convert_market_cap("bad", "美股") is None


def test_rebuild_from_seed_clears_stale_rows(tmp_path):
    """重置（重建种子库）必须先清空再插入，否则种子库调整 id/移除条目会留下孤儿旧行。"""
    import sqlite3
    from backend import db, ingestion, seed_data
    conn = sqlite3.connect(str(tmp_path / "reset_test.db"))
    conn.row_factory = sqlite3.Row
    db.init_db(conn)
    # 首次重建：数量等于种子规模
    ingestion.rebuild_from_seed(conn)
    seed_n = len(seed_data.build_seed())
    assert db.count_companies(conn) == seed_n
    # 注入一条「旧 id」孤儿行（模拟种子库曾用过的旧 ticker）
    conn.execute(
        "INSERT OR REPLACE INTO companies "
        "(id,ticker,name,market,main_business,industry,market_cap,ai_relevance,"
        "tier1,tier2,tier3,strategy_tags,metrics_json,scores_json,data_source,"
        "strategy_version,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("Zhipu_OLD", "Zhipu", "智谱AI(旧)", "未上市", "x", "x", 600, 0.9, "中游",
         "大模型", "基础大模型", "[]", "{}", "{}", "seed", "v1", "2026-01-01 00:00"),
    )
    conn.commit()
    assert db.count_companies(conn) == seed_n + 1  # 注入成功
    # 再次重建：旧行应被清除，数量回到种子规模，且无旧 id
    ingestion.rebuild_from_seed(conn)
    assert db.count_companies(conn) == seed_n
    assert db.get_by_id(conn, "Zhipu_OLD") is None
    conn.close()


def _count_unlisted():
    """样本库中的未上市公司数（刷新时应计入 skipped，而非 failed）。"""
    return sum(1 for c in seed_data.build_seed() if c["market"] == "未上市")


def test_refresh_offline_fallback_preserves_cache():
    conn = db.get_conn()
    try:
        db.init_db(conn)
        autoupdate.init_settings(conn)
        db.init_update_settings(conn)
        ingestion.rebuild_from_seed(conn)
        n0 = db.count_companies(conn)
        num_unlisted = _count_unlisted()
        summary = ingestion.refresh_live(conn, yf=None)  # 强制离线分支
        # 离线分支：全部「可交易」标的逐条优雅失败（failed）；未上市标的计入 skipped，不记失败。
        assert summary["updated"] == 0
        assert summary["failed"] == n0 - num_unlisted
        assert summary["skipped"] == num_unlisted
        assert "updated" in summary and "errors" in summary
        assert db.count_companies(conn) == n0
        ok = all(0 <= db.get_by_id(conn, c["id"])["market_cap"] or 0 for c in seed_data.build_seed())
        assert ok
    finally:
        conn.close()


def test_refresh_hk_market_cap_converted_to_cny():
    conn = db.get_conn()
    try:
        db.init_db(conn)
        autoupdate.init_settings(conn)
        db.init_update_settings(conn)
        ingestion.rebuild_from_seed(conn)
        # 用桩 yf 给所有标的赋值 1e11 原生市值；港股应换算为 920 亿元
        ingestion.refresh_live(conn, yf=_fake_yf(1e11))
        hk = db.get_by_id(conn, "00020")  # 商汤（港股）
        assert hk is not None
        assert abs(hk["market_cap"] - 920.0) < 0.5
    finally:
        conn.close()


def test_refresh_explicit_none_forces_offline_no_network():
    """回归：显式传入 yf=None 必须强制离线分支，即使 yfinance 可导入也不联网。

    复现场景：环境已安装 yfinance 时，旧实现对「省略 yf」与「显式 yf=None」不加区分，
    均被当作惰性导入，导致离线守卫测试误触发真实网络 I/O（慢且脆弱）。
    锁死契约：monkeypatch importlib.import_module 让它一旦被调用即抛异常；
    若 yf=None 仍尝试惰性导入，本测试会随之失败。
    """
    import importlib
    from backend import ingestion as ing

    conn = db.get_conn()
    try:
        db.init_db(conn)
        autoupdate.init_settings(conn)
        db.init_update_settings(conn)
        ingestion.rebuild_from_seed(conn)
        n0 = db.count_companies(conn)

        real_import = importlib.import_module

        def _boom(name, *a, **k):
            if name == "yfinance":
                raise ImportError("yfinance 不应被重新导入（yf=None 须强制离线）")
            return real_import(name, *a, **k)

        # 直接替换 importlib.import_module：若 yf=None 仍尝试惰性导入 yfinance，本测试随之失败
        saved = importlib.import_module
        importlib.import_module = _boom
        try:
            summary = ingestion.refresh_live(conn, yf=None)
        finally:
            importlib.import_module = saved
        # 离线分支：所有「可交易」项逐条优雅失败（failed 涵盖除未上市外的全部）；
        # 未上市标的计入 skipped，不记失败、不联网
        assert summary["updated"] == 0, f"updated={summary['updated']}"
        assert summary["failed"] == n0 - _count_unlisted(), f"failed={summary['failed']} n={n0}"
        assert summary["skipped"] == _count_unlisted()
        assert db.count_companies(conn) == n0  # 缓存保留
    finally:
        conn.close()


def test_refresh_skips_unlisted_companies():
    """回归：未上市公司（无实时行情）在刷新时直接跳过（计入 skipped），
    不浪费网络 I/O、不记为失败、不污染 data_source。"""
    conn = db.get_conn()
    try:
        db.init_db(conn)
        autoupdate.init_settings(conn)
        db.init_update_settings(conn)
        ingestion.rebuild_from_seed(conn)
        num_unlisted = _count_unlisted()
        assert num_unlisted >= 1, "样本应含未上市公司"
        unlisted = [c for c in seed_data.build_seed() if c["market"] == "未上市"]
        before_src = {c["id"]: db.get_by_id(conn, c["id"])["data_source"] for c in unlisted}
        # 离线桩刷新：可交易标的全失败，未上市标的全 skipped
        summary = ingestion.refresh_live(conn, yf=None)
        assert summary["skipped"] == num_unlisted
        assert summary["updated"] == 0
        assert summary["failed"] == db.count_companies(conn) - num_unlisted
        # 未上市公司的 data_source 仍为其原种子来源（未被篡改为 yfinance）
        for cid, src in before_src.items():
            assert db.get_by_id(conn, cid)["data_source"] == src
    finally:
        conn.close()


def test_refresh_preserves_seed_market_cap_when_live_rounds_to_zero():
    """回归：极小市值换算为 0.0 亿元时，refresh 不得用 0 覆盖种子有效市值。"""
    conn = db.get_conn()
    try:
        db.init_db(conn)
        autoupdate.init_settings(conn)
        db.init_update_settings(conn)
        ingestion.rebuild_from_seed(conn)
        # 5e5 原生元 → 美股换算为 0.0 亿元（round(5e5*7.2/1e8,1)=0.0）；
        # 1e6 会得 0.1，不触发零值守卫，故用 5e5 复现零值场景。
        assert ingestion.convert_market_cap(500_000, "美股") == 0.0
        # 用极小市值桩 yf 刷新
        ingestion.refresh_live(conn, yf=_fake_yf(500_000))
        for c in seed_data.build_seed():
            row = db.get_by_id(conn, c["id"])
            assert row is not None
            # 市值应完整保留种子值（>0），不被 0.0 销毁
            assert row["market_cap"] == c["market_cap"] and c["market_cap"] > 0
    finally:
        conn.close()


class _EmptyHist:
    """模拟 yfinance 无历史数据（empty=True）且无法取值的 DataFrame。"""
    empty = True

    def __getitem__(self, key):
        # 数据为空时不应被访问；若被访问则直接抛错，暴露逻辑缺陷
        raise AssertionError("空历史不应被读取")


class _EmptyTicker:
    def __init__(self, sym, mc):
        self.sym = sym
        self._mc = mc

    def history(self, period=None, timeout=None):
        return _EmptyHist()

    @property
    def fast_info(self):
        # mc=None 模拟 fast_info 无有效市值（如停牌/退市标的）
        return _FakeFastInfo(self._mc)


class _EmptyDataYF:
    """history 返回空、fast_info 无有效市值的桩 yfinance（模拟「未获取到有效行情」）。"""

    def __init__(self, mc=None):
        self._mc = mc

    def Ticker(self, sym):
        return _EmptyTicker(sym, self._mc)


def test_refresh_empty_history_keeps_original_cache_and_source():
    """回归：历史为空且无有效市值的标的，不得被错误标记为「来自 yfinance 并已更新」。

    复现场景：旧实现在 hist.empty 且 fast_info 无市值时，仍会设置
    new_source=yfinance(sym)、updated+=1 并回写相同 metrics，导致 data_source
    被篡改、updated_at 被刷新，破坏「失败保留原缓存」与 data_source 可追溯性。
    """
    conn = db.get_conn()
    try:
        db.init_db(conn)
        autoupdate.init_settings(conn)
        db.init_update_settings(conn)
        ingestion.rebuild_from_seed(conn)
        n0 = db.count_companies(conn)
        seed = {c["id"]: c for c in seed_data.build_seed()}
        # 记录刷新前的 data_source 与 market_cap
        before = {c["id"]: (db.get_by_id(conn, c["id"])["data_source"],
                             db.get_by_id(conn, c["id"])["market_cap"])
                  for c in seed.values()}
        summary = ingestion.refresh_live(conn, yf=_EmptyDataYF(mc=None))
        # 全部视为未刷新成功：updated=0、failed=除未上市外的全部
        assert summary["updated"] == 0, f"updated={summary['updated']}"
        assert summary["failed"] == n0 - _count_unlisted(), f"failed={summary['failed']} n={n0}"
        assert summary["skipped"] == _count_unlisted()
        # 缓存与可追溯字段完整保留（不污染 data_source / market_cap）
        for cid in seed:
            row = db.get_by_id(conn, cid)
            assert row["data_source"] == before[cid][0], f"{cid} data_source 被篡改"
            assert row["market_cap"] == before[cid][1], f"{cid} market_cap 被破坏"
            assert row["data_source"] != config.SOURCE_YFINANCE
    finally:
        conn.close()


class _RecorderYF:
    """记录 refresh_live 实际请求了哪些标的的桩 yfinance（用于验证 limit 优先级）。"""
    def __init__(self, market_cap):
        self._mc = market_cap
        self.calls = []

    def Ticker(self, sym):
        self.calls.append(sym)
        return _FakeTicker(sym, self._mc)


def test_refresh_limit_refreshes_top_n_by_composite():
    """回归：limit=N 应刷新综合评分最高的前 N 家，而非按 ticker 字母序的任意公司（R6）。"""
    conn = db.get_conn()
    try:
        db.init_db(conn)
        autoupdate.init_settings(conn)
        db.init_update_settings(conn)
        ingestion.rebuild_from_seed(conn)
        # 期望：按 composite 总分降序取前 5 的 yfinance 代码集合
        seed = seed_data.build_seed()
        top5 = sorted(seed, key=lambda c: c["scores"]["composite"]["total"], reverse=True)[:5]
        expected = {ingestion._yf_symbol(c["ticker"], c["market"]) for c in top5}
        rec = _RecorderYF(1e11)
        summary = ingestion.refresh_live(conn, yf=rec, limit=5)
        assert summary["updated"] == 5, f"updated={summary['updated']}"
        assert set(rec.calls) == expected, f"called={set(rec.calls)} expected={expected}"
    finally:
        conn.close()


def test_recompute_derived_reflects_updated_market_cap():
    """刷新后行业地位应随市值变化（评分口径一致，而非保留种子值）。"""
    base = {"market_cap": 1000, "debt_ratio": 40, "roe": 15, "max_drawdown_12m": 40}
    low = seed_data._recompute_derived(dict(base), "NVDA")
    high = seed_data._recompute_derived(dict(base, market_cap=2000), "NVDA")
    assert high["industry_position"] > low["industry_position"]
    assert 0 <= high["industry_position"] <= 100
    assert high["max_drawdown_3m"] == round(40 * 0.55, 1)


def test_recompute_derived_in_range_and_derived_relation():
    """对种子原始值输入，重算结果必须落在合法区间且派生关系正确。"""
    m = {"market_cap": 230000, "debt_ratio": 35, "roe": 95, "max_drawdown_12m": 50}
    out = seed_data._recompute_derived(dict(m), "NVDA")
    assert out["max_drawdown_3m"] == round(50 * 0.55, 1)
    assert 0 <= out["industry_position"] <= 100
    assert 0 <= out["financial_stability"] <= 100


def test_refresh_recomputes_derived_after_market_cap_change():
    """回归：在线刷新更新市值后，行业地位等衍生维度应随之重算（而非保留种子值）。"""
    conn = db.get_conn()
    try:
        db.init_db(conn)
        autoupdate.init_settings(conn)
        db.init_update_settings(conn)
        ingestion.rebuild_from_seed(conn)
        seed = seed_data.build_seed()
        target = min(seed, key=lambda c: c["market_cap"])  # 小市值，便于观察行业地位变化
        old_pos = target["metrics"]["industry_position"]
        rec = _RecorderYF(9_000_000_000_000)  # 9e12 元 → 远超市值，触发 industry_position 重算
        ingestion.refresh_live(conn, yf=rec)  # 桩网络，全部刷新
        row = next(r for r in db.load_all(conn) if r["ticker"] == target["ticker"])
        new_metrics = json.loads(row["metrics_json"])
        # 市值剧增后行业地位应提高（证明刷新路径确实重算了衍生维度）
        assert new_metrics["industry_position"] > old_pos
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 基本面在线刷新：tushare（A股）/ yfinance info（美股/港股）
# ---------------------------------------------------------------------------
def test_put_guards_dirty_values():
    """_put 数值守卫：非数值 / NaN / inf / 越界一律不覆盖，合法值才写入。"""
    m = {"pe": 50.0}
    assert ingestion._put(m, "pe", "bad") is False and m["pe"] == 50.0
    assert ingestion._put(m, "pe", None) is False and m["pe"] == 50.0
    assert ingestion._put(m, "pe", float("nan")) is False and m["pe"] == 50.0
    assert ingestion._put(m, "pe", float("inf")) is False and m["pe"] == 50.0
    assert ingestion._put(m, "pe", -5, lo=0.5) is False and m["pe"] == 50.0  # 负 PE 拒绝
    assert ingestion._put(m, "pe", 5000, hi=2000) is False and m["pe"] == 50.0
    assert ingestion._put(m, "pe", 33.33, lo=0.5, hi=2000) is True and m["pe"] == 33.3


class _FakeCol:
    def __init__(self, vals):
        self._v = vals

    def tolist(self):
        return list(self._v)


class _FakeILoc:
    def __init__(self, rows):
        self._rows = rows

    def __getitem__(self, i):
        return self._rows[i]


class _FakeDF:
    """最小化 pandas DataFrame 桩：支持 empty / sort_values / iloc / [col].tolist()。"""

    def __init__(self, rows):
        self._rows = list(rows)
        self.empty = not self._rows

    def sort_values(self, col, ascending=True):
        return _FakeDF(sorted(self._rows, key=lambda r: r[col], reverse=not ascending))

    @property
    def iloc(self):
        return _FakeILoc(self._rows)

    def __getitem__(self, key):
        return _FakeCol([r[key] for r in self._rows])


class _FakeTsPro:
    """最小化 tushare pro 桩：daily 返回乱序日线（验证升序排序），
    daily_basic / fina_indicator 返回固定估值与基本面。"""

    def daily(self, ts_code=None, start_date=None, end_date=None):
        return _FakeDF([
            {"trade_date": "20260731", "close": 110.0},
            {"trade_date": "20260730", "close": 100.0},
        ])

    def daily_basic(self, ts_code=None, limit=None, fields=None):
        return _FakeDF([{"trade_date": "20260731", "pe_ttm": 30.0, "pb": 3.0,
                         "ps_ttm": 5.0, "total_mv": 2e7}])  # 2e7 万元 → 2000 亿元

    def fina_indicator(self, ts_code=None, limit=None, fields=None):
        return _FakeDF([{"end_date": "20260630", "roe": 20.0, "grossprofit_margin": 45.0,
                         "netprofit_margin": 18.0, "debt_to_assets": 35.0,
                         "current_ratio": 2.5, "or_yoy": 28.0, "netprofit_yoy": 33.0}])


def _count_by_market(market):
    return sum(1 for c in seed_data.build_seed() if c["market"] == market)


def test_refresh_a_share_via_tushare_updates_fundamentals():
    """A股走 tushare 路径：行情（升序收盘→涨跌）+ 估值/市值（万元→亿元）+ 基本面全覆盖。"""
    conn = db.get_conn()
    old_sleep = ingestion._TS_SLEEP
    ingestion._TS_SLEEP = 0  # 桩无网络，关闭限速以加速测试
    try:
        db.init_db(conn)
        autoupdate.init_settings(conn)
        db.init_update_settings(conn)
        ingestion.rebuild_from_seed(conn)
        summary = ingestion.refresh_live(conn, yf=None, ts_pro=_FakeTsPro())
        n_a = _count_by_market("A股")
        assert summary["updated"] == n_a, f"updated={summary['updated']} 预期 A股 数 {n_a}"
        assert summary["fund_updated"] == n_a
        assert summary["skipped"] == _count_unlisted()
        # 美股/港股在 yf=None（离线）下优雅失败，不计入 updated
        assert summary["failed"] == _count_by_market("美股") + _count_by_market("港股")
        row = db.get_by_id(conn, "688012")  # 中微公司（A股）
        m = json.loads(row["metrics_json"])
        assert row["data_source"].startswith(config.SOURCE_TUSHARE)
        assert row["data_source"].endswith("(688012.SH)")
        # 行情：乱序日线被升序排序，110 vs 100 → +10%
        assert m["price"] == 110.0 and m["change_pct"] == 10.0
        # 估值 / 市值（万元→亿元）
        assert m["pe"] == 30.0 and m["pb"] == 3.0 and m["ps"] == 5.0
        assert m["market_cap"] == 2000.0
        # 基本面
        assert m["roe"] == 20.0 and m["gross_margin"] == 45.0 and m["net_margin"] == 18.0
        assert m["debt_ratio"] == 35.0 and m["current_ratio"] == 2.5
        assert m["revenue_growth"] == 28.0 and m["profit_growth"] == 33.0
    finally:
        ingestion._TS_SLEEP = old_sleep
        conn.close()


class _EmptyTsPro:
    """全部接口返回空的 tushare 桩（模拟无数据 / 停牌）。"""

    def daily(self, ts_code=None, start_date=None, end_date=None):
        return _FakeDF([])

    def daily_basic(self, ts_code=None, limit=None, fields=None):
        return _FakeDF([])

    def fina_indicator(self, ts_code=None, limit=None, fields=None):
        return _FakeDF([])


def test_refresh_a_share_tushare_empty_preserves_cache():
    """tushare 无数据时：A股 优雅失败并保留原缓存（data_source / market_cap 不被污染）。"""
    conn = db.get_conn()
    old_sleep = ingestion._TS_SLEEP
    ingestion._TS_SLEEP = 0
    try:
        db.init_db(conn)
        autoupdate.init_settings(conn)
        db.init_update_settings(conn)
        ingestion.rebuild_from_seed(conn)
        before = {c["id"]: (db.get_by_id(conn, c["id"])["data_source"],
                            db.get_by_id(conn, c["id"])["market_cap"])
                  for c in seed_data.build_seed() if c["market"] == "A股"}
        summary = ingestion.refresh_live(conn, yf=None, ts_pro=_EmptyTsPro())
        assert summary["updated"] == 0
        assert summary["fund_updated"] == 0
        for cid, (src, cap) in before.items():
            row = db.get_by_id(conn, cid)
            assert row["data_source"] == src and row["market_cap"] == cap
    finally:
        ingestion._TS_SLEEP = old_sleep
        conn.close()


class _InfoTicker(_FakeTicker):
    """带 info 基本面的桩 Ticker（美股路径）。"""

    @property
    def info(self):
        return {"trailingPE": 25.0, "priceToBook": 4.0, "priceToSalesTrailing12Months": 8.0,
                "grossMargins": 0.62, "profitMargins": 0.28, "returnOnEquity": 0.35,
                "revenueGrowth": 0.22, "earningsGrowth": 0.31, "currentRatio": 1.8,
                "totalRevenue": 2e11}  # USD → ×7.2/1e8 = 14400 亿元


class _InfoYF:
    def Ticker(self, sym):
        return _InfoTicker(sym, 1e11)


def test_refresh_us_via_yfinance_info_updates_fundamentals():
    """美股走 yfinance info 路径：比率为 0-1 小数需 ×100；totalRevenue 换算亿元人民币。"""
    conn = db.get_conn()
    try:
        db.init_db(conn)
        autoupdate.init_settings(conn)
        db.init_update_settings(conn)
        ingestion.rebuild_from_seed(conn)
        summary = ingestion.refresh_live(conn, yf=_InfoYF(), ts_pro=None)  # ts_pro=None → A股回退 yf 桩
        n_us = _count_by_market("美股")
        n_hk = _count_by_market("港股")
        assert summary["fund_updated"] == n_us + n_hk  # A股 桩 Ticker 无 info → 不计入
        row = db.get_by_id(conn, "NVDA")
        m = json.loads(row["metrics_json"])
        assert row["data_source"].startswith(config.SOURCE_YFINANCE)
        assert m["pe"] == 25.0 and m["pb"] == 4.0 and m["ps"] == 8.0
        assert m["gross_margin"] == 62.0 and m["net_margin"] == 28.0 and m["roe"] == 35.0
        assert m["revenue_growth"] == 22.0 and m["profit_growth"] == 31.0
        assert m["current_ratio"] == 1.8
        assert m["revenue"] == 14400.0
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# token 加载（.env 兜底）与 yfinance 限流韧性
# ---------------------------------------------------------------------------
def test_load_tushare_token_env_takes_precedence(tmp_path, monkeypatch):
    """环境变量优先于 .env 文件；无环境变量时回退 .env；均无时返回 None。"""
    env_file = tmp_path / ".env"
    env_file.write_text('# comment\nTUSHARE_TOKEN="file_token_123"\nOTHER=1\n', encoding="utf-8")
    monkeypatch.setenv("TUSHARE_TOKEN", "env_token_abc")
    assert ingestion._load_tushare_token(str(env_file)) == "env_token_abc"
    monkeypatch.delenv("TUSHARE_TOKEN")
    assert ingestion._load_tushare_token(str(env_file)) == "file_token_123"
    assert ingestion._load_tushare_token(str(tmp_path / "不存在")) is None


class YFRateLimitError(Exception):
    """模拟 yfinance 的限流异常（类名含 RateLimit 即被识别，无需真导入 yfinance）。"""


class _FlakyYF:
    """前 fail_times 次 Ticker() 抛限流，之后正常（验证「限流后重试一次」）。"""

    def __init__(self, mc, fail_times):
        self._mc = mc
        self.calls = 0
        self._fail_times = fail_times

    def Ticker(self, sym):
        self.calls += 1
        if self.calls <= self._fail_times:
            raise YFRateLimitError("Too Many Requests")
        return _FakeTicker(sym, self._mc)


def test_refresh_rate_limit_retry_succeeds_after_backoff():
    """限流命中后应等待重试一次：首次限流、重试成功的标的计入 updated 而非 failed。"""
    conn = db.get_conn()
    try:
        db.init_db(conn)
        autoupdate.init_settings(conn)
        db.init_update_settings(conn)
        ingestion.rebuild_from_seed(conn)
        # 只刷 1 家；该家首次请求限流、重试成功
        summary = ingestion.refresh_live(conn, yf=_FlakyYF(1e11, fail_times=1), ts_pro=None, limit=1)
        assert summary["updated"] == 1, f"updated={summary['updated']} errors={summary['errors']}"
        assert summary["failed"] == 0
    finally:
        conn.close()


def test_refresh_aborts_after_consecutive_rate_limits():
    """连续限流达到 _YF_RL_ABORT 即提前中止：不再空耗请求，剩余标的保留缓存，
    且 errors 尾部带「提前中止」说明（指向 TUSHARE_TOKEN 配置建议）。"""
    conn = db.get_conn()
    old_abort = ingestion._YF_RL_ABORT
    ingestion._YF_RL_ABORT = 3
    try:
        db.init_db(conn)
        autoupdate.init_settings(conn)
        db.init_update_settings(conn)
        ingestion.rebuild_from_seed(conn)
        stub = _FlakyYF(1e11, fail_times=10**9)  # 永远限流
        summary = ingestion.refresh_live(conn, yf=stub, ts_pro=None)
        # 每家首次限流 → 重试一次仍限流 → 计失败；连续 3 家后中止
        assert summary["failed"] == 3, f"failed={summary['failed']}"
        assert summary["updated"] == 0
        assert stub.calls == 6  # 3 家 × (首试 + 重试)，第 4 家起不再请求
        assert any("提前中止" in e and "TUSHARE_TOKEN" in e for e in summary["errors"])
        # 未尝试的标的缓存完整（公司数不变）
        assert db.count_companies(conn) == len(seed_data.build_seed())
    finally:
        ingestion._YF_RL_ABORT = old_abort
        conn.close()


# ---------------------------------------------------------------------------
# akshare 数据源（A股 免费免 token 源）+ 数据源优先级回退链
# ---------------------------------------------------------------------------
class _FakeAk:
    """最小化 akshare 模块桩：stock_zh_a_hist 返回乱序日线（验证升序排序），
    stock_zh_a_spot_em 返回含估值/市值快照的全市场 DataFrame。"""

    def stock_zh_a_hist(self, symbol=None, period=None, start_date=None, end_date=None,
                        adjust=None):
        return _FakeDF([
            {"日期": "2026-07-31", "收盘": 110.0},
            {"日期": "2026-07-30", "收盘": 100.0},
        ])

    def stock_zh_a_spot_em(self):
        # 总市值单位「元」；688012 → 2e9 元 = 20 亿元
        return _FakeDF([
            {"代码": "688012", "市盈率-动态": 30.0, "市净率": 3.0, "总市值": 2e9},
            {"代码": "600570", "市盈率-动态": 20.0, "市净率": 2.0, "总市值": 1e9},
        ])


class _EmptyAk:
    """全部接口返回空的 akshare 桩（模拟无数据 / 停牌 / 接口失败）。"""

    def stock_zh_a_hist(self, **kwargs):
        return _FakeDF([])

    def stock_zh_a_spot_em(self):
        return _FakeDF([])


def test_pick_source_priority_chain():
    """数据源按 config.SOURCE_PRIORITY 回退：A股 tushare→akshare→yfinance；美/港股仅 yfinance。"""
    ts, ak, yf = object(), object(), object()
    assert ingestion._pick_source("A股", ts, ak, yf) == "tushare"
    assert ingestion._pick_source("A股", None, ak, yf) == "akshare"
    assert ingestion._pick_source("A股", None, None, yf) == "yfinance"
    assert ingestion._pick_source("A股", None, None, None) is None
    # 美股/港股只走 yfinance，不受 tushare/akshare 可用性影响
    assert ingestion._pick_source("美股", ts, ak, yf) == "yfinance"
    assert ingestion._pick_source("港股", ts, ak, None) is None
    # 未上市无实时行情，无数据源
    assert ingestion._pick_source("未上市", ts, ak, yf) is None


def test_ak_date_str_handles_date_and_str():
    """akshare 日期可能是 datetime.date 或 str（YYYYMMDD / YYYY-MM-DD），统一为 YYYY-MM-DD。"""
    from datetime import date
    assert ingestion._ak_date_str(date(2026, 7, 31)) == "2026-07-31"
    assert ingestion._ak_date_str("2026-07-31") == "2026-07-31"
    assert ingestion._ak_date_str("20260731") == "2026-07-31"


def test_source_status_shape():
    """source_status 返回三种来源的布尔可用性（供 /api/health 展示）。"""
    s = ingestion.source_status()
    assert set(s.keys()) == {config.SOURCE_TUSHARE, config.SOURCE_AKSHARE, config.SOURCE_YFINANCE}
    assert all(isinstance(v, bool) for v in s.values())


def test_refresh_a_share_via_akshare_updates_price_and_cap():
    """A股 走 akshare 路径（tushare 不可用时）：行情（升序收盘→涨跌）+ 估值/市值快照；
    基本面保留种子值（fund_updated=0）；美股/港股在 yf=None 下优雅失败。"""
    conn = db.get_conn()
    try:
        db.init_db(conn)
        autoupdate.init_settings(conn)
        db.init_update_settings(conn)
        ingestion.rebuild_from_seed(conn)
        summary = ingestion.refresh_live(conn, yf=None, ts_pro=None, ak=_FakeAk())
        n_a = _count_by_market("A股")
        assert summary["updated"] == n_a, f"updated={summary['updated']} 预期 A股 数 {n_a}"
        assert summary["fund_updated"] == 0  # akshare 路径不刷新基本面（保留种子值）
        assert summary["skipped"] == _count_unlisted()
        assert summary["failed"] == _count_by_market("美股") + _count_by_market("港股")
        row = db.get_by_id(conn, "688012")  # 中微公司（A股）
        m = json.loads(row["metrics_json"])
        assert row["data_source"] == f"{config.SOURCE_AKSHARE}(688012)"
        # 行情：乱序日线被升序排序，110 vs 100 → +10%
        assert m["price"] == 110.0 and m["change_pct"] == 10.0
        # 估值 / 市值（元 → 亿元）
        assert m["pe"] == 30.0 and m["pb"] == 3.0
        assert m["market_cap"] == 20.0
    finally:
        conn.close()


def test_refresh_a_share_akshare_empty_preserves_cache():
    """akshare 无数据时：A股 优雅失败并保留原缓存（data_source / market_cap 不被污染）。"""
    conn = db.get_conn()
    try:
        db.init_db(conn)
        autoupdate.init_settings(conn)
        db.init_update_settings(conn)
        ingestion.rebuild_from_seed(conn)
        before = {c["id"]: (db.get_by_id(conn, c["id"])["data_source"],
                            db.get_by_id(conn, c["id"])["market_cap"])
                  for c in seed_data.build_seed() if c["market"] == "A股"}
        summary = ingestion.refresh_live(conn, yf=None, ts_pro=None, ak=_EmptyAk())
        assert summary["updated"] == 0
        assert summary["fund_updated"] == 0
        for cid, (src, cap) in before.items():
            row = db.get_by_id(conn, cid)
            assert row["data_source"] == src and row["market_cap"] == cap
    finally:
        conn.close()
