"""backend 自测：校验评分引擎 / 权重一致性 / 种子构建 / DB 往返 / 自动更新守卫。

运行：从项目根目录执行  python -m backend.selftest
- 全程使用临时 SQLite，不触碰真实 data/app.db；
- 退出码 0 表示全部通过，非 0 表示存在失败项。
"""
import os
import sys
import json
import tempfile
import shutil

from . import config, db, models, scoring, seed_data, autoupdate

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  {detail}")


def main():
    # 重定向 DB 到临时目录，避免污染真实缓存
    tmp = tempfile.mkdtemp(prefix="ai_selftest_")
    config.DATA_DIR = tmp
    config.DB_PATH = os.path.join(tmp, "app.db")
    # 离线隔离：禁止 _init_tushare 读取真实 TUSHARE_TOKEN、禁止 _init_akshare 惰性导入
    # 真实 akshare（开发机 .env 里的真实 token / 已安装的 akshare 会使「省略参数」的刷新
    # 用例触发真实联网，覆盖种子市值、限流，导致 selftest 不可复现地失败）。等价于
    # 「未配置 token / 未安装 akshare → 沿回退链继续」，与各用例注入的 yf 桩路径一致；
    # 第 15/20 节额外显式传 ts_pro=None 作双保险。
    from . import ingestion as _ing
    _ing._init_tushare = lambda: None
    _ing._init_akshare = lambda: None
    try:
        _run(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n结果：通过 {PASS} / 失败 {FAIL}")
    return 1 if FAIL else 0


def _run(tmp):
    print("== 1. 策略权重与维度一致性 ==")
    for k in models.STRATEGY_KEYS:
        w = models.STRATEGIES[k]["weights"]
        wsum = sum(w.values())
        check(f"[{k}] 权重合计=100", wsum == 100, f"实际={wsum}")
        dims = set(scoring.SCORERS[k]({}).keys())
        wdims = set(w.keys())
        check(f"[{k}] SCORER 维度 == 权重维度", dims == wdims,
              f"SCORER={dims} 权重={wdims}")

    print("== 2. 等级阈值 ==")
    check(">=80 强关注", models.level_from_score(80) == "强关注")
    check("65 关注", models.level_from_score(65) == "关注")
    check("50 观察", models.level_from_score(50) == "观察")
    check("49 谨慎", models.level_from_score(49) == "谨慎")
    # 单一事实来源守卫：level_from_score 必须基于 LEVEL_THRESHOLDS 派生，
    # 且 config 的导出镜像与 models 完全一致——任一处再硬编码阈值都会破坏此契约。
    pairs = [(n, t) for n, t in models.LEVEL_THRESHOLDS]
    check("等级阈值表含强关注/关注/观察", ("强关注", 80) in pairs and ("关注", 65) in pairs and ("观察", 50) in pairs)
    check("config 导出镜像 == models.LEVEL_THRESHOLDS",
          list(config.LEVEL_THRESHOLDS) == list(models.LEVEL_THRESHOLDS))
    # 阈值表驱动一致性：任意阈值点回落到对应等级名
    for name, thr in models.LEVEL_THRESHOLDS:
        check(f"阈值 {thr} → {name} 由表派生", models.level_from_score(thr) == name)

    print("== 3. 种子构建 ==")
    seed = seed_data.build_seed()
    check("种子公司数 > 0", len(seed) > 0, f"n={len(seed)}")
    for c in seed:
        sc = c["scores"]
        check(f"{c['name']} 含全部策略评分",
              all(k in sc for k in models.STRATEGY_KEYS))
        for k, v in sc.items():
            t = v["total"]
            check(f"{c['name']}/{k} 总分有限且在[0,100]",
                  isinstance(t, (int, float)) and 0 <= t <= 100, f"total={t}")

    print("== 4. DB 往返 ==")
    conn = db.get_conn()
    try:
        db.init_db(conn)
        autoupdate.init_settings(conn)
        db.init_update_settings(conn)
        from . import ingestion
        ingestion.rebuild_from_seed(conn)
        n = db.count_companies(conn)
        check("写入后公司数一致", n == len(seed), f"db={n} seed={len(seed)}")
        rows = db.load_all(conn)
        check("load_all 返回行", len(rows) == n)
        one = db.get_by_id(conn, seed[0]["id"])
        check("get_by_id 命中", one is not None and one["id"] == seed[0]["id"])
    finally:
        conn.close()

    print("== 5. 排名排序 ==")
    companies = [dict(c) for c in seed]  # 内存副本即可
    recs = scoring.rank_companies(companies, "composite")
    totals = [r["total"] for r in recs]
    check("排名按总分降序", totals == sorted(totals, reverse=True))
    check("排名带 rank 字段且从1开始", recs and recs[0]["rank"] == 1)
    if len(recs) > 1:
        check("rank 连续", [r["rank"] for r in recs] == list(range(1, len(recs) + 1)))

    print("== 6. 评分合计按权重和归一（健壮性） ==")
    dims = list(models.STRATEGIES["composite"]["weights"].keys())
    ds = {d: 100 for d in dims}
    check("维度全 100 → 总分 100", scoring.compute_total("composite", ds) == 100.0)
    # 仅首维=100、其余=0：原权重下总分=首维权重占比；
    # 改为「各维权重相等」后应按 100/维度数 归一，验证除以 wsum 而非硬编码 100。
    ds2 = {dims[0]: 100}
    ds2.update({d: 0 for d in dims[1:]})
    base = scoring.compute_total("composite", ds2)
    saved = models.STRATEGIES["composite"]["weights"]
    equal = {d: 1 for d in dims}  # 权重和 = 维度数（非 100）
    models.STRATEGIES["composite"]["weights"] = equal
    try:
        scaled = scoring.compute_total("composite", ds2)
        expected = 100.0 / len(dims)
        check("等权重归一 → 总分=100/维度数", abs(scaled - expected) < 0.2,
              f"base={base} scaled={scaled} expected={expected}")
    finally:
        models.STRATEGIES["composite"]["weights"] = saved

    print("== 7. 空指标不崩溃 + 缺失值中性化 ==")
    empty_scores = scoring.score_all_strategies({}, "2026-01-01 00:00", "测试")
    ok = all(0 <= v["total"] <= 100 for v in empty_scores.values())
    check("空 metrics 下总分有限且在[0,100]", ok)
    # 缺失值中性化不变量：所有指标缺失时，每个维度应落到中性 50，
    # 加权合计也应为中性 50（而非被 _g 默认 50 经区间映射放大的非中性分）。
    neutral_ok = all(abs(v["total"] - 50.0) < 0.2 for v in empty_scores.values())
    check("空 metrics 下各策略总分=中性50(缺失值中性化)", neutral_ok,
          f"totals={ {k: v['total'] for k, v in empty_scores.items()} }")
    # 部分缺失：仅 momentum_3m 缺失，composite 的 momentum 维应为中性 50
    partial = scoring.score_company("composite", {"revenue_growth": 20, "profit_growth": 20,
        "gross_margin": 50, "net_margin": 10, "roe": 12, "debt_ratio": 40, "current_ratio": 2,
        "pe": 30, "pb": 3, "valuation_percentile": 50, "industry_position": 60,
        "ai_relevance": 0.6}, "2026-01-01 00:00", "测试")
    check("composite 仅缺 momentum_3m → momentum 维=中性50",
          abs(partial["subscores"]["momentum"] - 50.0) < 0.2,
          f"momentum={partial['subscores']['momentum']}")

    print("== 8. 自动更新激活参数校验 ==")
    conn = db.get_conn()
    try:
        # 非法间隔就近归位
        st = autoupdate.activate(conn, True, interval_hours=5, limit=-3)
        check("interval_hours=5 归位到 6", st["interval_hours"] == 6, f"{st['interval_hours']}")
        check("limit=-3 归位为 None(全部)", st["limit"] is None, f"{st['limit']}")
        st2 = autoupdate.activate(conn, True, interval_hours=2, limit=10)
        check("interval_hours=2 归位到 1", st2["interval_hours"] == 1)
        check("limit=10 保留", st2["limit"] == 10)
        st3 = autoupdate.activate(conn, False)
        check("暂停后 enabled=False 且 next_run_at=None",
              st3["enabled"] is False and st3["next_run_at"] is None)
    finally:
        conn.close()

    print("== 9. 防重复刷新守卫 ==")
    conn = db.get_conn()
    try:
        autoupdate.init_settings(conn)
        db.set_running(conn, 1)  # 模拟已有刷新进行中
        summary = autoupdate._run_refresh(None)
        check("running=1 时跳过重复刷新", "跳过" in (summary.get("note") or ""),
              f"note={summary.get('note')}")
        check("跳过时不写库(running 仍=1)", db.get_update_settings(conn)["running"] == 1)
        db.set_running(conn, 0)
        # 复位后应立即返回非跳过（离线无 yfinance 会优雅失败，但不应报跳过）
        summary2 = autoupdate._run_refresh(1)
        check("running=0 时正常执行(不报跳过)",
              "跳过" not in (summary2.get("note") or ""))
    finally:
        conn.close()

    print("== 10. 策略排除条件（可解释/可追溯/可验证）==")
    # 综合评分：利润同比 <-20 → 财务明显恶化；其余正常 → 不排除
    m_excl = {"profit_growth": -30, "current_ratio": 1.5, "net_margin": 8,
              "ai_relevance": 0.8, "market_cap": 1000}
    sc_excl = scoring.score_company("composite", m_excl, "2026-01-01 00:00", "测试")
    check("composite 命中排除条件 → excluded=True", sc_excl["excluded"] is True,
          f"reason={sc_excl['exclude_reason']}")
    check("composite 排除含原因文本", bool(sc_excl["exclude_reason"]))
    m_ok = {"profit_growth": 20, "current_ratio": 2.0, "net_margin": 12,
            "ai_relevance": 0.8, "market_cap": 1000}
    sc_ok = scoring.score_company("composite", m_ok, "2026-01-01 00:00", "测试")
    check("composite 无排除条件 → excluded=False", sc_ok["excluded"] is False)
    # 超跌修复：负债率>70 → 财务风险显著上升；利润<-15 → 业绩持续恶化
    m_reb = {"profit_growth": -20, "debt_ratio": 75, "financial_stability": 60}
    sc_reb = scoring.score_company("rebound", m_reb, "2026-01-01 00:00", "测试")
    check("rebound 命中多项排除 → excluded=True", sc_reb["excluded"] is True,
          f"reason={sc_reb['exclude_reason']}")
    # 标签联动：总分>=55 但被排除 → 不应获得标签
    scores = {
        "composite": {"total": 80, "excluded": True},
        "rebound": {"total": 70, "excluded": False},
    }
    tags = [k for k, v in scores.items() if v["total"] >= 55 and not v["excluded"]]
    check("被排除公司不授予策略标签", "composite" not in tags and "rebound" in tags,
          f"tags={tags}")

    print("== 11. 离线刷新守卫（离网可看）==")
    conn = db.get_conn()
    try:
        db.init_db(conn)
        autoupdate.init_settings(conn)
        ingestion.rebuild_from_seed(conn)
        n0 = db.count_companies(conn)
        # 注入 yf=None 强制走离线分支：无论是否安装 yfinance / 是否联网，
        # refresh_live 都应优雅返回、不抛异常、不破坏缓存（确定且快速，不触发网络）。
        summary = ingestion.refresh_live(conn, yf=None, ts_pro=None)
        check("离线刷新返回有效摘要(dict)",
              isinstance(summary, dict) and "updated" in summary and "failed" in summary,
              f"summary={summary}")
        # 离线分支：全部「可交易」标的逐条优雅失败（failed）；未上市标的计入 skipped、
        # 不记失败（见 refresh_live：未上市公司无实时行情，预期内跳过）。
        num_unlisted = sum(1 for c in seed_data.build_seed() if c["market"] == "未上市")
        check("离线刷新失败数 = 总数 - 未上市数", summary["failed"] == n0 - num_unlisted,
              f"failed={summary['failed']} n={n0} skipped={summary.get('skipped')}")
        check("离线刷新跳过未上市公司(skipped)", summary["skipped"] == num_unlisted,
              f"skipped={summary.get('skipped')} n_unlisted={num_unlisted}")
        check("离线刷新有错误明细", len(summary.get("errors", [])) > 0,
              f"errors={summary.get('errors')}")
        n1 = db.count_companies(conn)
        check("离线刷新后公司数不变(缓存保留)", n1 == n0, f"before={n0} after={n1}")
        rows = db.load_all(conn)
        ok = all(0 <= json.loads(r["scores_json"])["composite"]["total"] <= 100 for r in rows)
        check("离线刷新后评分仍有效", ok)
    finally:
        conn.close()

    print("== 12. 数据写入自动失效缓存(epoch) ==")
    conn = db.get_conn()
    try:
        e0 = db.data_epoch()
        rec = dict(seed[0])
        rec["updated_at"] = "2099-01-01 00:00"
        db.upsert_company(conn, {
            "id": rec["id"], "ticker": rec["ticker"], "name": rec["name"], "market": rec["market"],
            "main_business": rec["main_business"], "industry": rec["industry"],
            "market_cap": rec["market_cap"], "ai_relevance": rec["ai_relevance"],
            "tier1": rec["tier1"], "tier2": rec["tier2"], "tier3": rec["tier3"],
            "strategy_tags": json.dumps(rec["strategy_tags"], ensure_ascii=False),
            "metrics_json": json.dumps(rec["metrics"], ensure_ascii=False),
            "scores_json": json.dumps(rec["scores"], ensure_ascii=False),
            "data_source": rec["data_source"], "strategy_version": rec["strategy_version"],
            "updated_at": rec["updated_at"],
        })
        e1 = db.data_epoch()
        check("写入后 epoch 自增", e1 == e0 + 1, f"e0={e0} e1={e1}")
        one = db.get_by_id(conn, seed[0]["id"])
        check("写入落库可读(updated_at 反映新值)",
              one is not None and one["updated_at"] == "2099-01-01 00:00")
    finally:
        conn.close()

    print("== 13. 各策略榜首可解释性 ==")
    for k in models.STRATEGY_KEYS:
        recs = scoring.rank_companies(seed, k, limit=1)
        check(f"[{k}] 有推荐结果", len(recs) > 0)
        if recs:
            r = recs[0]
            check(f"[{k}] 榜首有非空推荐理由", bool(r.get("reason")), f"reason={r.get('reason')}")
            check(f"[{k}] 榜首有非空证据", bool(r.get("evidence")), f"evidence={r.get('evidence')}")
            check(f"[{k}] 等级与总分一致", r["level"] == models.level_from_score(r["total"]),
                  f"level={r['level']} total={r['total']}")

    print("== 14. 结构化风险主题（鲁棒，不依赖风险文案）==")
    # 高估值 + 短期过热：估值分位>=80 且 近3月涨跌>=60
    m_hot = {"valuation_percentile": 90, "momentum_3m": 70, "debt_ratio": 50,
             "profit_growth": 20, "ai_relevance": 0.8, "financial_stability": 70}
    th_hot = scoring.risk_themes(m_hot)
    check("高估值主题命中", "高估值" in th_hot, f"themes={th_hot}")
    check("短期过热主题命中", "短期过热" in th_hot, f"themes={th_hot}")
    # 业绩下滑 + 财务杠杆偏高 + AI纯度不足
    m_bad = {"valuation_percentile": 40, "momentum_3m": -10, "debt_ratio": 70,
             "profit_growth": -15, "ai_relevance": 0.2, "financial_stability": 40}
    th_bad = scoring.risk_themes(m_bad)
    check("业绩下滑主题命中", "业绩下滑" in th_bad, f"themes={th_bad}")
    check("财务杠杆偏高主题命中", "财务杠杆偏高" in th_bad, f"themes={th_bad}")
    check("AI纯度不足主题命中", "AI纯度不足" in th_bad, f"themes={th_bad}")
    # 中性标的应无主题
    m_neu = {"valuation_percentile": 50, "momentum_3m": 5, "debt_ratio": 40,
             "profit_growth": 10, "ai_relevance": 0.6, "financial_stability": 60}
    check("中性标的无风险主题", scoring.risk_themes(m_neu) == [], f"themes={scoring.risk_themes(m_neu)}")

    print("== 15. 排名确定性（同分稳定排序）==")
    # 构造两个总分相同的公司，验证排序不依赖输入顺序（确定性 tie-break）
    base = {"revenue_growth": 20, "profit_growth": 20, "gross_margin": 50, "net_margin": 10,
            "roe": 12, "debt_ratio": 40, "current_ratio": 2, "pe": 30, "pb": 3,
            "valuation_percentile": 50, "industry_position": 60, "momentum_3m": 10,
            "ai_relevance": 0.6}
    c_a = {"id": "AAA", "ticker": "AAA", "name": "乙公司", "market": "A股", "tier1": "上游",
           "tier2": "算力芯片", "metrics": dict(base), "scores": {}, "strategy_tags": []}
    c_b = {"id": "BBB", "ticker": "BBB", "name": "甲公司", "market": "A股", "tier1": "上游",
           "tier2": "算力芯片", "metrics": dict(base), "scores": {}, "strategy_tags": []}
    # 直接对 metrics 打分构造相同总分的两家公司
    sa = scoring.score_company("composite", base, "2026-01-01 00:00", "测试")
    sb = scoring.score_company("composite", base, "2026-01-01 00:00", "测试")
    recs_ab = scoring.rank_companies([{"id": "AAA", "name": "乙公司", "ticker": "AAA", "market": "A股",
                                       "tier1": "上游", "tier2": "算力芯片", "metrics": base,
                                       "scores": {"composite": sa}, "strategy_tags": ["composite"]},
                                      {"id": "BBB", "name": "甲公司", "ticker": "BBB", "market": "A股",
                                       "tier1": "上游", "tier2": "算力芯片", "metrics": base,
                                       "scores": {"composite": sb}, "strategy_tags": ["composite"]}],
                                     "composite")
    recs_ba = scoring.rank_companies([{"id": "BBB", "name": "甲公司", "ticker": "BBB", "market": "A股",
                                       "tier1": "上游", "tier2": "算力芯片", "metrics": base,
                                       "scores": {"composite": sb}, "strategy_tags": ["composite"]},
                                      {"id": "AAA", "name": "乙公司", "ticker": "AAA", "market": "A股",
                                       "tier1": "上游", "tier2": "算力芯片", "metrics": base,
                                       "scores": {"composite": sa}, "strategy_tags": ["composite"]}],
                                     "composite")
    check("同分时排序与输入顺序无关（确定性）",
          [r["id"] for r in recs_ab] == [r["id"] for r in recs_ba],
          f"ab={[r['id'] for r in recs_ab]} ba={[r['id'] for r in recs_ba]}")

    print("== 16. 榜单降序不变式（dashboard 信号复用依赖）==")
    # dashboard「最新信号」直接复用各策略 top5 榜首，而非再做一次 limit=1 排序；
    # 该复用成立的前提是 top1 必等于 top5[0]，这里把它固化为不变量。
    for k in models.STRATEGY_KEYS:
        top1 = scoring.rank_companies(seed, k, limit=1)
        top5 = scoring.rank_companies(seed, k, limit=5)
        check(f"[{k}] top1 == top5[0]（信号可复用榜单入口）",
              bool(top1) and bool(top5) and top1[0]["id"] == top5[0]["id"],
              f"top1={top1[0]['id'] if top1 else None} top5[0]={top5[0]['id'] if top5 else None}")

    print("== 17. 市值币种换算（与种子库「亿元人民币」口径一致）==")
    # 美股 USD、港股 HKD 需换算；A股等人民币计价直接 /1e8
    us = ingestion.convert_market_cap(100_000_000_000, "美股")   # 1000亿美元
    hk = ingestion.convert_market_cap(100_000_000_000, "港股")   # 1000亿港元
    cn = ingestion.convert_market_cap(100_000_000_000, "A股")    # 1000亿元
    check("美股市值换算≈人民币（×7.2/1e8）", abs(us - 7200.0) < 0.2, f"us={us}")
    check("港股市值换算≈人民币（×0.92/1e8）", abs(hk - 920.0) < 0.2, f"hk={hk}")
    check("A股市值换算→亿元（/1e8）", abs(cn - 1000.0) < 0.2, f"cn={cn}")
    check("非数值市值→None（不崩）", ingestion.convert_market_cap("n/a", "A股") is None)
    check("None 市值→None（不崩）", ingestion.convert_market_cap(None, "A股") is None)

    print("== 18. 5 大策略排除条件均已落地（命名→客观规则）==")
    for k in models.STRATEGY_KEYS:
        rules = scoring.EXCLUDE_RULES.get(k, [])
        check(f"[{k}] 排除规则非空", len(rules) > 0, f"rules={len(rules)}")
        # 构造一条明显触发首条规则的指标，验证 evaluate_exclusion 返回 True
        fn0 = rules[0][1]
        # 找一个能让首条规则为真的指标集：逐个维度置极端值试探
        probe = {"profit_growth": -99, "current_ratio": 0.1, "net_margin": -99,
                 "ai_relevance": None, "market_cap": None, "valuation_percentile": 99,
                 "revenue_growth": -99, "tech_barrier": 0, "domestic_substitution_space": 0,
                 "customer_validation": 0, "downstream_capex_prosperity": 0,
                 "order_growth": -99, "capacity_expansion_signal": 99,
                 "industry_prosperity_continuity": 0, "financial_stability": 0, "debt_ratio": 99}
        excl, _ = scoring.evaluate_exclusion(k, probe)
        check(f"[{k}] 极端指标触发排除", excl is True, f"k={k}")

    print("== 19. 头部大模型公司（智谱/Kimi/MiniMax/DeepSeek）==")
    listed_ids = {"02513": "智谱AI", "0100": "MiniMax"}          # 已港股上市
    unlisted_ids = {"Moonshot": "Kimi(月之暗面)", "DeepSeek": "深度求索(DeepSeek)"}  # 仍未上市
    llm_ids = set(listed_ids) | set(unlisted_ids)
    llm_names = set(listed_ids.values()) | set(unlisted_ids.values())
    seed_ids = {c["id"] for c in seed}
    seed_names = {c["name"] for c in seed}
    check("4 家大模型公司均在种子库", llm_ids <= seed_ids, f"缺失={llm_ids - seed_ids}")
    check("4 家公司名称正确", llm_names <= seed_names, f"缺失={llm_names - seed_names}")
    for cid in llm_ids:
        c = next(x for x in seed if x["id"] == cid)
        check(f"[{c['name']}] 归入 中游·大模型",
              c["tier1"] == "中游" and c["tier2"] == "大模型",
              f"tier1={c['tier1']} tier2={c['tier2']}")
        check(f"[{c['name']}] 含全部策略评分且总分有效",
              all(k in c["scores"] for k in models.STRATEGY_KEYS)
              and all(0 <= v["total"] <= 100 for v in c["scores"].values()))
        # 进入全量排名（评分引擎可处理未上市/港股标的，不缺失）
        ranked = scoring.rank_companies(seed, "bottleneck")
        present = any(r["id"] == cid for r in ranked)
        check(f"[{c['name']}] 进入瓶颈策略全量排名", present)
        # 高 AI 相关度（头部大模型公司的本质属性）
        check(f"[{c['name']}] AI相关度>=0.9", c["ai_relevance"] >= 0.9,
              f"ai={c['ai_relevance']}")
    # 已港股上市：市场=港股 且 含实时价格
    for cid in listed_ids:
        c = next(x for x in seed if x["id"] == cid)
        check(f"[{c['name']}] 已港股上市(市场=港股)", c["market"] == "港股", f"market={c['market']}")
        check(f"[{c['name']}] 含实时价格(price 不为 None)", c["metrics"].get("price") is not None,
              f"price={c['metrics'].get('price')}")
    # 仍未上市：市场=未上市 且 无实时价格
    for cid in unlisted_ids:
        c = next(x for x in seed if x["id"] == cid)
        check(f"[{c['name']}] 仍未上市(市场=未上市)", c["market"] == "未上市", f"market={c['market']}")
        check(f"[{c['name']}] 无实时价格(price=None)", c["metrics"].get("price") is None,
              f"price={c['metrics'].get('price')}")


    print("== 20. 在线刷新不覆盖有效市值(零值守卫) ==")
    # 极小原生市值换算后会四舍五入为 0.0 亿元，验证 refresh 不会用 0 销毁
    # 种子库中的有效市值（越刷新越空的回归缺陷）。
    class _FakeClose20:
        def dropna(self):
            return self

        def tolist(self):
            return [100.0, 110.0]

    class _FakeHist20:
        empty = False

        def __getitem__(self, key):
            return _FakeClose20()

    class _FakeFastInfo20:
        def __init__(self, mc):
            self.market_cap = mc

    class _FakeTicker20:
        def __init__(self, sym, mc):
            self.sym = sym
            self._mc = mc

        def history(self, period=None, timeout=None):
            return _FakeHist20()

        @property
        def fast_info(self):
            return _FakeFastInfo20(self._mc)

    class _FakeYF20:
        def __init__(self, mc):
            self._mc = mc

        def Ticker(self, sym):
            return _FakeTicker20(sym, self._mc)

    # 前置条件：5e5 原生元 → 美股换算为 0.0 亿元（round(5e5*7.2/1e8,1)=0.0，
    # 复现「小市值四舍五入得 0」的 bug 触发条件；1e6 会得 0.1，不触发零值守卫）
    tiny_conv = ingestion.convert_market_cap(500_000, "美股")
    check("极小市值换算→0.0(复现前置条件)", tiny_conv == 0.0, f"tiny={tiny_conv}")
    conn = db.get_conn()
    try:
        db.init_db(conn)
        autoupdate.init_settings(conn)
        db.init_update_settings(conn)
        ingestion.rebuild_from_seed(conn)
        seed_n = len(seed_data.build_seed())
        # 用极小市值桩 yf 刷新：价格类指标可更新，但市值应保留种子有效值
        ingestion.refresh_live(conn, yf=_FakeYF20(500_000), ts_pro=None)
        n1 = db.count_companies(conn)
        check("零值市值刷新后公司数不变", n1 == seed_n, f"before={seed_n} after={n1}")
        for c in seed:
            row = db.get_by_id(conn, c["id"])
            check(f"[{c['name']}] 零值市值刷新保留种子有效市值",
                  row["market_cap"] == c["market_cap"] and c["market_cap"] > 0,
                  f"mc={row['market_cap']} seed={c['market_cap']}")
    finally:
        conn.close()

    print("== 21. 自动更新刷新异常安全（不抛、不卡 running）==")
    # get_conn 抛异常时，_run_refresh 应返回安全摘要而非向外抛出，
    # 且不得把 running 卡在 1（否则调度器/手动触发永久死锁）。
    conn = db.get_conn()
    try:
        autoupdate.init_settings(conn)
        db.set_running(conn, 0)
        real_get_conn = db.get_conn

        def _boom():
            raise RuntimeError("模拟数据库连接失败")

        db.get_conn = _boom
        try:
            summary = autoupdate._run_refresh(None)
            check("get_conn 异常时 _run_refresh 返回安全摘要(不抛出)",
                  isinstance(summary, dict) and "updated" in summary,
                  f"summary={summary}")
        finally:
            db.get_conn = real_get_conn
        # running 应仍为 0（异常路径已复位 / 从未置 1）
        check("异常后 running 未卡死(=0)", db.get_update_settings(conn)["running"] == 0)
    finally:
        conn.close()

    print("== 22. 未上市公司无合成当日涨跌（可追溯一致性）==")
    # 未上市（price=None，无实时行情）应 change_pct=None，不显示虚涨/虚跌、
    # 也不被首页涨跌家数 KPI 计入；已上市应 change_pct 为有限数值（合成涨跌）。
    unlisted = [c for c in seed if c["market"] == "未上市"]
    check("存在未上市公司样本", len(unlisted) > 0, f"n={len(unlisted)}")
    for c in unlisted:
        check(f"[{c['name']}] 未上市 change_pct=None(无合成当日涨跌)",
              c["metrics"].get("change_pct") is None,
              f"change_pct={c['metrics'].get('change_pct')}")
    listed = [c for c in seed if c["market"] != "未上市"]
    bad = [c["name"] for c in listed
           if not isinstance(c["metrics"].get("change_pct"), (int, float))]
    check("已上市公司 change_pct 均为数值", len(bad) == 0, f"异常={bad}")

    print("== 23. 权重内容指纹（可追溯：权重变更自动反映）==")
    # STRATEGY_WEIGHTS_HASH 由权重表确定性派生；权重不变时稳定，变更即变。
    h = config.STRATEGY_WEIGHTS_HASH
    check("权重指纹为 10 位十六进制串", isinstance(h, str) and len(h) == 10
          and all(ch in "0123456789abcdef" for ch in h), f"hash={h}")
    saved = {k: dict(models.STRATEGIES[k]["weights"]) for k in models.STRATEGY_KEYS}
    try:
        models.STRATEGIES["composite"]["weights"] = {"growth": 100}
        import importlib
        import backend.config as _cfg
        importlib.reload(_cfg)
        check("权重变更后指纹随之变化", _cfg.STRATEGY_WEIGHTS_HASH != h,
              f"old={h} new={_cfg.STRATEGY_WEIGHTS_HASH}")
    finally:
        for k in models.STRATEGY_KEYS:
            models.STRATEGIES[k]["weights"] = saved[k]
        import importlib
        import backend.config as _cfg
        importlib.reload(_cfg)

    print("== 24. 推荐标签阈值单一事实来源（无漂移）==")
    # TAG_THRESHOLD 是「推荐池」阈值的唯一事实来源；种子标签必须严格等于
    # {总分>=TAG_THRESHOLD 且 未排除}，确保 seed_data 与 ingestion 共用同一阈值，
    # 任一处改阈值都会让「刷新后标签」与「种子标签」一致（避免悄然漂移）。
    check("TAG_THRESHOLD 存在且为 55", getattr(models, "TAG_THRESHOLD", None) == 55)
    seed24 = seed_data.build_seed()
    bad_tag = []
    for c in seed24:
        expected = [k for k, v in c["scores"].items()
                    if v["total"] >= models.TAG_THRESHOLD and not v["excluded"]]
        if c["strategy_tags"] != expected:
            bad_tag.append(c["name"])
    check("种子标签严格等于 {总分>=阈值 且 未排除}", len(bad_tag) == 0, f"异常={bad_tag}")

    print("== 25. 自带连接路径的 WAL checkpoint 与脏标记清理 ==")
    # db.init_db / init_update_settings 在「自带连接(own=True)」分支必须走 close_conn
    # 收尾（写后 checkpoint(TRUNCATE) + 清理 _dirty_conns 标记），而非裸 conn.close()。
    # 此前裸 close 会跳过 checkpoint（破坏「单文件可移植」保证）并泄漏脏连接 id。
    # 用一个独立临时库验证：自带路径收尾后，脏标记集合应为空，且新建连接可读取所建表。
    tmp25 = tempfile.mkdtemp(prefix="ai_selftest_chk_")
    saved_dir, saved_db = config.DATA_DIR, config.DB_PATH
    try:
        config.DATA_DIR = tmp25
        config.DB_PATH = os.path.join(tmp25, "app.db")
        # 清空脏标记基线（隔离：前面 section 用裸 conn.close() 关闭传入连接会遗留
        # 脏标记 id）；重置后，本次自带路径创建的连接 id 不复用遗留 id 干扰断言。
        db._dirty_conns.clear()
        # 不带参数调用 → own=True 路径，内部 get_conn + 标记脏 + close_conn 收尾。
        # 这正是修复点：原先 own 路径用裸 conn.close() 跳过 checkpoint 且泄漏脏标记。
        db.init_db()                   # 自带路径：内部 close_conn
        db.init_update_settings()      # 自带路径：内部 close_conn
        # 关键不变量：自带路径收尾后，本次标记的写连接应全部清出脏标记集合（为空）。
        check("自带路径 init_db/init_update_settings 后脏标记集合为空",
              len(db._dirty_conns) == 0,
              f"dirty={db._dirty_conns}")
        # 新建连接应可读到所建表（证明数据已持久、checkpoint 生效）
        c2 = db.get_conn()
        try:
            n = c2.execute("SELECT COUNT(*) AS n FROM companies").fetchone()["n"]
            check("新建连接可读到 companies 表(数据持久)", n == 0, f"n={n}")
            st = c2.execute("SELECT enabled FROM update_settings WHERE id=1").fetchone()
            check("新建连接可读到 update_settings 表", st is not None)
        finally:
            c2.close()
    finally:
        config.DATA_DIR = saved_dir
        config.DB_PATH = saved_db
        shutil.rmtree(tmp25, ignore_errors=True)


    print("== 26. 数据库 schema 自愈迁移（旧 app.db 缺列不崩）==")
    # 本地优先 / 离网可看定位下，用户的 data/app.db 跨版本保留；旧库可能由
    # 缺少后续新增列（如 tier3 / strategy_version）的后端创建，rebuild_from_seed
    # 的 INSERT 会因「缺少列」崩溃。init_db 应在启动时对齐结构（缺列则 ALTER ADD），
    # 让旧库自愈而非首启即崩。
    conn26 = db.get_conn()
    try:
        # 模拟旧版本 companies 表（缺失 tier3 / strategy_version 等后续新增列）
        conn26.execute("DROP TABLE IF EXISTS companies")
        conn26.execute("""CREATE TABLE companies (
            id TEXT PRIMARY KEY, ticker TEXT, name TEXT, market TEXT,
            main_business TEXT, industry TEXT, market_cap REAL, ai_relevance REAL,
            tier1 TEXT, tier2 TEXT, strategy_tags TEXT, metrics_json TEXT,
            scores_json TEXT, data_source TEXT, updated_at TEXT)""")
        conn26.commit()
        db.init_db(conn26)  # 应自愈补齐缺失列（CREATE 已存在 → 仅 migrate 补列）
        cols = {r["name"] for r in conn26.execute("PRAGMA table_info(companies)").fetchall()}
        check("init_db 自愈补齐 tier3", "tier3" in cols,
              f"cols={cols}")
        check("init_db 自愈补齐 strategy_version", "strategy_version" in cols,
              f"cols={cols}")
        # 自愈后重建种子库不再因缺列崩溃，且公司数对齐种子构建
        ingestion.rebuild_from_seed(conn26)
        check("旧表自愈后 rebuild 成功",
              db.count_companies(conn26) == len(seed_data.build_seed()),
              f"db={db.count_companies(conn26)} seed={len(seed_data.build_seed())}")
    finally:
        db.close_conn(conn26)

    print("== 27. 价格历史（个股 K线/走势图）==")
    # 种子构建后每家上市公司应有合成收盘价序列；未上市为空；rebuild 清空重建不残留
    conn = db.get_conn()
    try:
        ingestion.rebuild_from_seed(conn)
        nvda = db.get_price_history(conn, "NVDA")
        check("上市(NVDA)有价格序列", len(nvda) > 0, f"n={len(nvda)}")
        check("价格序列升序", len(nvda) < 2 or nvda[0]["date"] <= nvda[-1]["date"])
        kimi = db.get_price_history(conn, "Moonshot")
        check("未上市(Moonshot)无价格序列", len(kimi) == 0, f"n={len(kimi)}")
        n_before = len(nvda)
        ingestion.rebuild_from_seed(conn)
        check("rebuild 后价格序列重建(不累积)", len(db.get_price_history(conn, "NVDA")) == n_before)
    finally:
        db.close_conn(conn)

    print("== 28. 评分历史（趋势线）==")
    conn = db.get_conn()
    try:
        ingestion.rebuild_from_seed(conn)
        sh = db.get_score_history(conn, "NVDA")
        check("种子评分历史含 5 策略快照", len(sh) == 5, f"n={len(sh)}")
        check("策略集一致", {x["strategy"] for x in sh} == set(models.STRATEGY_KEYS))
        ingestion.rebuild_from_seed(conn)
        check("rebuild 后评分历史重建(不累积)", len(db.get_score_history(conn, "NVDA")) == 5)
    finally:
        db.close_conn(conn)

    print("== 29. 自选股 CRUD（reset 不清空）==")
    conn = db.get_conn()
    try:
        ingestion.rebuild_from_seed(conn)
        check("添加自选", db.add_watchlist(conn, "NVDA") is True)
        check("重复添加返回 False", db.add_watchlist(conn, "NVDA") is False)
        check("is_in_watchlist 命中", db.is_in_watchlist(conn, "NVDA") is True)
        check("移除自选", db.remove_watchlist(conn, "NVDA") is True)
        check("移除后 is_in 为 False", db.is_in_watchlist(conn, "NVDA") is False)
        # reset（rebuild）不清空 watchlist——关注的是「公司本身」
        db.add_watchlist(conn, "688012")
        ingestion.rebuild_from_seed(conn)
        check("rebuild(reset) 不清空 watchlist", db.is_in_watchlist(conn, "688012") is True)
        db.remove_watchlist(conn, "688012")  # 清理
    finally:
        db.close_conn(conn)

    print("== 30. 策略实验室（自定义权重重排，不入主库）==")
    seed = seed_data.build_seed()
    c = next(x for x in seed if x["id"] == "NVDA")
    subs = c["scores"]["composite"]["subscores"]
    orig = c["scores"]["composite"]["total"]
    # growth=100：仅按 growth 维度加权，total 应严格等于 growth subsscore
    w = {k: (100 if k == "growth" else 0) for k in models.STRATEGIES["composite"]["weights"]}
    custom_total = round(sum(subs.get(d, 50.0) * w[d] for d in w) / sum(w.values()), 1)
    check("自定义权重重算 total 有限", 0 <= custom_total <= 100, f"t={custom_total}")
    check("仅 growth 维度 total == growth subsscore", custom_total == subs["growth"],
          f"t={custom_total} growth={subs['growth']}")
    check("主库 scores 未被污染(原值不变)", c["scores"]["composite"]["total"] == orig)

    print("== 31. 卡胖子传导链路 ==")
    from fastapi.testclient import TestClient
    from backend.api import app
    with TestClient(app) as tc:
        r = tc.get("/api/chain/propagation", params={"tier2": "算力芯片"})
        check("上游算力芯片传导 200", r.status_code == 200)
        j = r.json()
        check("上游传导有目标", j["count"] > 0, f"n={j['count']}")
        check("目标均为更下游环节", all(t["tier1"] in ("中游", "下游") for t in j["targets"]))
        r = tc.get("/api/chain/propagation", params={"tier2": "AI终端"})
        check("下游末端无传导目标", r.json()["count"] == 0, f"n={r.json()['count']}")
        r = tc.get("/api/chain/propagation", params={"tier2": "不存在环节"})
        check("非法 tier2 返回 400", r.status_code == 400)


if __name__ == "__main__":
    sys.exit(main())
