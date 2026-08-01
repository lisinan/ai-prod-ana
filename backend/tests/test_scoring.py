"""评分引擎单元测试：权重一致性 / 空指标兜底 / 排名 / 风险主题 / 排除条件。"""
from backend import scoring, models, seed_data


def test_weights_sum_to_100():
    for k in models.STRATEGY_KEYS:
        assert sum(models.STRATEGIES[k]["weights"].values()) == 100


def test_scorer_dims_match_weights():
    for k in models.STRATEGY_KEYS:
        dims = set(scoring.SCORERS[k]({}).keys())
        assert dims == set(models.STRATEGIES[k]["weights"].keys())


def test_empty_metrics_no_nan():
    scores = scoring.score_all_strategies({}, "2026-01-01 00:00", "测试")
    for v in scores.values():
        assert isinstance(v["total"], (int, float))
        assert 0 <= v["total"] <= 100


def test_compute_dim_scores_no_nan():
    ds = scoring.compute_dim_scores("composite", {})
    for v in ds.values():
        assert 0 <= v <= 100


def test_missing_metrics_are_neutral():
    """缺失值中性化：所有指标缺失时，每个策略总分应=中性50（而非被放大）。"""
    scores = scoring.score_all_strategies({}, "2026-01-01 00:00", "测试")
    for k, v in scores.items():
        assert v["total"] == 50.0, f"{k} total={v['total']}"


def test_dirty_non_numeric_metrics_never_crash():
    """脏数据（非数值字符串）兜底：评分永不崩坏，相关维度回落中性50。
    回归用例：pos/inv 直接 float(v) 在脏数据上会抛 ValueError。"""
    dirty = {
        "revenue_growth": "abc", "profit_growth": "-5", "gross_margin": "40",
        "net_margin": 10, "roe": 12, "debt_ratio": "bad", "current_ratio": 1.5,
        "pe": 25, "pb": 3, "valuation_percentile": "99", "industry_position": 70,
        "momentum_3m": "70", "ai_relevance": 0.6, "market_cap": 1000,
    }
    scores = scoring.score_all_strategies(dirty, "2026-01-01 00:00", "测试")
    for k, v in scores.items():
        assert isinstance(v["total"], (int, float))
        assert 0 <= v["total"] <= 100, f"{k} total={v['total']}"
        for d, dv in v["subscores"].items():
            assert 0 <= dv <= 100
    # 映射层单点兜底：非数值直接回落中性 50（本次缺陷的根因点）
    assert scoring.pos("abc", -10, 60) == 50.0
    assert scoring.inv("bad", 20, 80) == 50.0
    # 风险构建同样不崩，且脏估值/动量仍触发提示
    assert scoring.risk_themes(dirty)


def test_partial_missing_dim_is_neutral():
    """仅 momentum_3m 缺失时，composite 的 momentum 维应=中性50。"""
    s = scoring.score_company("composite", {
        "revenue_growth": 20, "profit_growth": 20, "gross_margin": 50, "net_margin": 10,
        "roe": 12, "debt_ratio": 40, "current_ratio": 2, "pe": 30, "pb": 3,
        "valuation_percentile": 50, "industry_position": 60, "ai_relevance": 0.6,
    }, "2026-01-01 00:00", "t")
    assert s["subscores"]["momentum"] == 50.0


def test_compute_total_normalizes_by_weight_sum():
    dims = list(models.STRATEGIES["composite"]["weights"].keys())
    assert scoring.compute_total("composite", {d: 100 for d in dims}) == 100.0
    saved = models.STRATEGIES["composite"]["weights"]
    models.STRATEGIES["composite"]["weights"] = {d: 1 for d in dims}  # 权重和=维度数(非100)
    try:
        scaled = scoring.compute_total("composite", {dims[0]: 100})
        assert abs(scaled - 100.0 / len(dims)) < 0.2
    finally:
        models.STRATEGIES["composite"]["weights"] = saved


def test_rank_companies_descending_and_ranked():
    seed = seed_data.build_seed()
    recs = scoring.rank_companies(seed, "composite")
    totals = [r["total"] for r in recs]
    assert totals == sorted(totals, reverse=True)
    assert recs[0]["rank"] == 1
    assert [r["rank"] for r in recs] == list(range(1, len(recs) + 1))


def test_rank_deterministic_tiebreak():
    base = {"revenue_growth": 20, "profit_growth": 20, "gross_margin": 50, "net_margin": 10,
            "roe": 12, "debt_ratio": 40, "current_ratio": 2, "pe": 30, "pb": 3,
            "valuation_percentile": 50, "industry_position": 60, "momentum_3m": 10,
            "ai_relevance": 0.6}
    sa = scoring.score_company("composite", base, "2026-01-01 00:00", "t")
    sb = scoring.score_company("composite", base, "2026-01-01 00:00", "t")
    mk = lambda cid, name: dict(id=cid, name=name, ticker=cid, market="A股", tier1="上游",
                                tier2="算力芯片", metrics=base, scores={"composite": sa},
                                strategy_tags=[])
    ab = [mk("AAA", "乙公司"), mk("BBB", "甲公司")]
    ba = [mk("BBB", "甲公司"), mk("AAA", "乙公司")]
    assert ([r["id"] for r in scoring.rank_companies(ab, "composite")]
            == [r["id"] for r in scoring.rank_companies(ba, "composite")])


def test_risk_themes():
    hot = {"valuation_percentile": 90, "momentum_3m": 70, "debt_ratio": 50,
           "profit_growth": 20, "ai_relevance": 0.8, "financial_stability": 70}
    th = scoring.risk_themes(hot)
    assert "高估值" in th and "短期过热" in th
    neu = {"valuation_percentile": 50, "momentum_3m": 5, "debt_ratio": 40,
           "profit_growth": 10, "ai_relevance": 0.6, "financial_stability": 60}
    assert scoring.risk_themes(neu) == []


def test_evaluate_exclusion():
    bad = {"profit_growth": -30, "current_ratio": 1.5, "net_margin": 8,
           "ai_relevance": 0.8, "market_cap": 1000}
    excluded, reason = scoring.evaluate_exclusion("composite", bad)
    assert excluded and bool(reason)
    ok = {"profit_growth": 20, "current_ratio": 2.0, "net_margin": 12,
          "ai_relevance": 0.8, "market_cap": 1000}
    assert scoring.evaluate_exclusion("composite", ok)[0] is False


def test_tag_threshold_is_single_source():
    """TAG_THRESHOLD 是「推荐池」阈值的唯一事实来源：种子标签必须严格等于
    {总分>=阈值 且 未排除} 的集合，确保 seed_data 与 ingestion 共用同一阈值（无漂移）。"""
    assert models.TAG_THRESHOLD == 55
    seed = seed_data.build_seed()
    for rec in seed:
        expected = [k for k, v in rec["scores"].items()
                    if v["total"] >= models.TAG_THRESHOLD and not v["excluded"]]
        assert rec["strategy_tags"] == expected, rec["name"]


def test_risk_flags_single_source_and_thresholds():
    """_risk_flags 是 6 个通用风险阈值的唯一来源；risk_themes 完全由其派生，
    且阈值方向与文档一致（改阈值只在一处，build_risks 与 risk_themes 不会漂移）。"""
    # 两处键必须一一对应，避免新增 flag 时漏改展示文案
    assert set(scoring._risk_flags({})[0].keys()) == set(scoring._RISK_FLAG_THEME.keys())
    hot = {"valuation_percentile": 80, "momentum_3m": 60, "debt_ratio": 65,
           "profit_growth": -0.0001, "ai_relevance": 0.2999, "financial_stability": 44.9}
    f, _ = scoring._risk_flags(hot)
    assert all(f.values()), f
    calm = {"valuation_percentile": 79, "momentum_3m": 59, "debt_ratio": 64,
            "profit_growth": 0, "ai_relevance": 0.3, "financial_stability": 45}
    fc, _ = scoring._risk_flags(calm)
    assert not any(fc.values()), fc
    # risk_themes 完全由 flags 派生（6 个主题全触发）
    assert set(scoring.risk_themes(hot)) == set(scoring._RISK_FLAG_THEME.values())


def test_build_risks_uses_flag_values_consistently():
    """build_risks 的提示文案数值必须与 _risk_flags 判阈值所用的数值同源（同一份读取）。
    回归：曾因 build_risks 各自 _num 重读指标，导致「判阈值」与「展示数值」潜在漂移。"""
    m = {"valuation_percentile": 85, "momentum_3m": 65, "debt_ratio": 70,
         "profit_growth": -5, "ai_relevance": 0.2, "financial_stability": 40}
    risks = scoring.build_risks(m, "composite")
    joined = " ".join(risks)
    assert "PE分位85%" in joined          # high_valuation 文案用 values 快照
    assert "近3月涨幅65%" in joined         # overheated
    assert "资产负债率70%偏高" in joined     # high_leverage
    assert "盈利同比-5%下滑" in joined       # earnings_decline
    # 阈值判定与展示数值同源：flags 与 values 来自同一 _risk_flags 调用
    flags, vals = scoring._risk_flags(m)
    assert flags["high_valuation"] and vals["valuation_percentile"] == 85
    assert flags["earnings_decline"] and vals["profit_growth"] == -5
