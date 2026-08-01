"""API 冒烟测试：用 FastAPI TestClient 验证主要接口（临时库，lifespan 自动播种）。"""
import pytest
from fastapi.testclient import TestClient
from backend.api import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:  # 进入上下文触发 lifespan（建表 + 播种临时库）
        yield c


def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["companies"] > 0


def test_companies(client):
    r = client.get("/api/companies")
    assert r.status_code == 200
    j = r.json()
    assert j["count"] > 0
    assert "items" in j


def test_recommendations(client):
    r = client.get("/api/recommendations/composite")
    assert r.status_code == 200
    j = r.json()
    assert j["count"] > 0
    assert j["items"][0]["rank"] == 1


def test_recommendations_level_filter(client):
    """recommendations 支持服务端 level 过滤（与 /api/companies 同源）：
    返回项等级应全部等于过滤值，rank 连续、count 一致，且 <= 未过滤总数。"""
    r = client.get("/api/recommendations/composite?level=强关注")
    assert r.status_code == 200
    j = r.json()
    assert j["level_filter"] == "强关注"
    if j["count"]:
        assert all(it["level"] == "强关注" for it in j["items"])
        assert [it["rank"] for it in j["items"]] == list(range(1, j["count"] + 1))
    full = client.get("/api/recommendations/composite").json()["count"]
    assert j["count"] <= full


def test_recommendations_level_with_excluded_and_limit(client):
    """组合过滤回归：level + 仅未排除 + limit 须在所有过滤完成后才截断，
    不能「先按 limit 截断再过滤」（否则 top-N 整体被取走后按等级过滤可能为空）。"""
    # 观察 在 composite 全量中应有较多成员（非 0）
    full = client.get("/api/recommendations/composite?level=观察").json()
    assert full["count"] > 3, f"前置：观察等级应有 >3 条，实际 {full['count']}"
    r = client.get("/api/recommendations/composite?level=观察&excluded=0&limit=3")
    assert r.status_code == 200
    j = r.json()
    assert j["count"] == 3, j["count"]
    assert all(it["level"] == "观察" for it in j["items"])
    assert all(it["excluded"] is False for it in j["items"])
    assert [it["rank"] for it in j["items"]] == [1, 2, 3]


def test_compare(client):
    ids = [c["id"] for c in client.get("/api/companies").json()["items"][:3]]
    r = client.get("/api/compare?ids=" + ",".join(ids))
    assert r.status_code == 200
    j = r.json()
    assert len(j["companies"]) == len(ids)
    assert len(j["radar"]["indicators"]) == 5
    assert len(j["radar"]["series"]) == len(ids)
    assert len(j["bar"]["dims"]) == 6


def test_compare_empty_ids_400(client):
    """空 ids（如直接打开 #/compare）应返回 400 + 友好提示，而非空白图表。"""
    r = client.get("/api/compare?ids=")
    assert r.status_code == 400
    assert "error" in r.json()


def test_company_detail_has_consensus(client):
    """个股详情必须返回 consensus 字段（多策略共识数），供前端展示。

    回归：此前 /api/companies/{id} 直接返回原始公司对象（未经 _company_summary），
    而 consensus 仅在列表接口计算，导致详情页 company.consensus 为 undefined、
    前端渲染出 "undefined 策略共识"。现统一在「加载→缓存」阶段预计算，详情页应含该字段。
    """
    cid = client.get("/api/companies").json()["items"][0]["id"]
    r = client.get(f"/api/companies/{cid}")
    assert r.status_code == 200
    c = r.json()["company"]
    assert "consensus" in c, "详情响应缺失 consensus 字段"
    assert c["consensus"] == len(c.get("strategy_tags") or [])
    assert c["consensus"] >= 0


def test_company_detail_consensus_matches_list(client):
    """详情页 consensus 应与列表接口的 consensus 完全一致（同一单一事实来源）。"""
    items = client.get("/api/companies").json()["items"]
    for it in items[:5]:
        c = client.get(f"/api/companies/{it['id']}").json()["company"]
        assert c["consensus"] == it["consensus"], f"{it['id']} 详情与列表 consensus 不一致"


def test_compare_unknown_ids_400(client):
    """全部无效 id 应返回 400 并附带 unknown_ids 清单。"""
    r = client.get("/api/compare?ids=NOPE,ZZZ")
    assert r.status_code == 400
    j = r.json()
    assert j["unknown_ids"] == ["NOPE", "ZZZ"]


def test_compare_partial_ids_ok(client):
    """部分有效 id（含无效项）应只对比有效项，且不报错。"""
    valid = client.get("/api/companies").json()["items"][0]["id"]
    r = client.get("/api/compare?ids=" + valid + ",NOPE")
    assert r.status_code == 200
    assert len(r.json()["companies"]) == 1


def test_recommendations_invalid_level_400(client):
    """非法 level（未知推荐等级）应返回 400 + 合法等级清单，而非静默空列表。

    与「未知策略 / 无效对比 id」的处理风格一致：入参健壮性——无效等级若静默返回
    空列表，前端会误以为该策略无数据，掩盖真实问题。
    """
    r = client.get("/api/recommendations/composite?level=泡沫级")
    assert r.status_code == 400
    j = r.json()
    assert "error" in j and "valid_levels" in j
    assert j["valid_levels"] == ["强关注", "关注", "观察", "谨慎"]


def test_companies_invalid_level_400(client):
    """/api/companies 非法 level 应同样返回 400 + 合法等级清单。"""
    r = client.get("/api/companies?level=foo")
    assert r.status_code == 400
    assert "valid_levels" in r.json()


def test_recommendations_only_excluded(client):
    """excluded=1 应仅返回被排除项（与被排除条件命中的标的），且与全量排除集合一致。"""
    full = client.get("/api/recommendations/composite").json()["items"]
    excluded_ids = {x["id"] for x in full if x["excluded"]}
    assert excluded_ids, "样本应含被排除项"
    r = client.get("/api/recommendations/composite?excluded=1")
    assert r.status_code == 200
    items = r.json()["items"]
    assert items
    assert all(x["excluded"] for x in items)
    assert {x["id"] for x in items} == excluded_ids
    # 排名连续、从 1 开始
    assert [x["rank"] for x in items] == list(range(1, len(items) + 1))


def test_dashboard(client):
    r = client.get("/api/dashboard")
    assert r.status_code == 200
    j = r.json()
    assert "risks" in j and "heat" in j and "entries" in j
    # 风险高亮为结构化主题（含 count），而非脆弱文案
    assert all("risk" in x and "count" in x for x in j["risks"])


def test_companies_filter_by_market(client):
    r = client.get("/api/companies?market=港股")
    assert r.status_code == 200
    items = r.json()["items"]
    assert items and all(c["market"] == "港股" for c in items)


def test_companies_summary_has_best_level(client):
    """列表 summary 应附带 best_level/best_total，且均为有效值。"""
    items = client.get("/api/companies").json()["items"]
    assert items
    for c in items:
        assert "best_level" in c and "best_total" in c
        assert c["best_level"] in ("强关注", "关注", "观察", "谨慎")


def test_companies_filter_by_level(client):
    """?level= 仅返回该推荐等级的公司；等级应一致。"""
    r = client.get("/api/companies?level=强关注")
    assert r.status_code == 200
    items = r.json()["items"]
    assert items
    assert all(c["best_level"] == "强关注" for c in items)
    # 不同等级过滤结果应互不相交
    other = client.get("/api/companies?level=谨慎").json()["items"]
    overlap = {c["id"] for c in items} & {c["id"] for c in other}
    assert not overlap


def test_companies_sort_by_market_cap(client):
    """?sort=market_cap 应降序。"""
    items = client.get("/api/companies?sort=market_cap").json()["items"]
    caps = [c.get("market_cap") or 0 for c in items]
    assert caps == sorted(caps, reverse=True)


def test_companies_sort_by_level(client):
    """?sort=level 应按 best_total 降序。"""
    items = client.get("/api/companies?sort=level").json()["items"]
    totals = [c["best_total"] for c in items]
    assert totals == sorted(totals, reverse=True)


def test_companies_search_by_tier1(client):
    """?q=上游 应命中上游环节公司（R2：搜索范围扩展到 tier1）。"""
    r = client.get("/api/companies?q=上游")
    assert r.status_code == 200
    items = r.json()["items"]
    assert items
    assert all(c["tier1"] == "上游" for c in items)


def test_companies_search_by_industry(client):
    """?q=半导体 应命中半导体相关公司（R2：搜索范围扩展到 industry/tier2/main_business）。

    验证：纯「industry=半导体」的公司（如英伟达）能被搜到；且所有命中项确实在
    行业相关字段中出现了「半导体」关键字。
    """
    r = client.get("/api/companies?q=半导体")
    assert r.status_code == 200
    items = r.json()["items"]
    assert items
    ids = {c["id"] for c in items}
    assert "NVDA" in ids  # 英伟达 industry=半导体，证明确实检索了 industry 字段
    for c in items:
        hay = " ".join(str(c.get(k) or "") for k in ("industry", "tier2", "main_business"))
        assert "半导体" in hay


def test_companies_search_case_insensitive(client):
    """搜索应大小写不敏感。"""
    r1 = client.get("/api/companies?q=nvda")
    r2 = client.get("/api/companies?q=NVDA")
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json()["count"] == r2.json()["count"] > 0


def test_recommendations_tier2_filter(client):
    """推荐榜单应按二级环节(tier2)过滤，且与 /api/companies?tier2= 结果一致（R6）。"""
    t2 = "光模块"
    r = client.get(f"/api/recommendations/composite?tier2={t2}")
    assert r.status_code == 200
    items = r.json()["items"]
    assert items, "该二级环节应有推荐结果"
    assert all(c["tier2"] == t2 for c in items)
    # 与列表接口同条件过滤结果一致
    comps = client.get(f"/api/companies?tier2={t2}").json()["items"]
    assert {c["id"] for c in items} == {c["id"] for c in comps}


def test_companies_filter_by_tier3(client):
    """?tier3= 应按三级标签过滤（与 tier1/tier2 同源），且结果 tier3 一致。
    例：GPU 标签对应英伟达/AMD 等算力芯片公司。"""
    r = client.get("/api/companies?tier3=GPU")
    assert r.status_code == 200
    items = r.json()["items"]
    assert items, "GPU 三级标签应有命中公司"
    assert all(c["tier3"] == "GPU" for c in items)
    ids = {c["id"] for c in items}
    assert "NVDA" in ids and "AMD" in ids


def test_recommendations_tier3_filter(client):
    """推荐榜单应按三级标签(tier3)过滤，且与 /api/companies?tier3= 结果一致。"""
    r = client.get("/api/recommendations/composite?tier3=GPU")
    assert r.status_code == 200
    items = r.json()["items"]
    assert items, "GPU 三级标签应有推荐结果"
    assert all(c["tier3"] == "GPU" for c in items)
    comps = client.get("/api/companies?tier3=GPU").json()["items"]
    assert {c["id"] for c in items} == {c["id"] for c in comps}


def test_recommendations_excluded_limit_semantics(client):
    """excluded=0&limit=N 应返回「前 N 条未排除」，而非对含排除的完整榜单纯取前 N（R7）。"""
    full = client.get("/api/recommendations/composite").json()["items"]
    unex = [x for x in full if not x["excluded"]]
    assert len(unex) >= 3, "样本应含足够未排除项"
    top3 = unex[:3]
    r = client.get("/api/recommendations/composite?excluded=0&limit=3")
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) == 3
    assert all(not x["excluded"] for x in items)
    # 排名连续、且等于全量未排除榜的前 3
    assert [x["id"] for x in items] == [x["id"] for x in top3]
    assert [x["rank"] for x in items] == [1, 2, 3]


def test_rank_cache_skips_stale_epoch(client):
    """计算期间若有并发写推进 epoch，_rank_companies 不应把过期结果写入缓存（R1）。"""
    import backend.api as api
    import backend.db as db

    saved_cache = dict(api._RANK_CACHE)
    saved_load = api._load_companies
    saved_epoch = db.data_epoch
    try:
        api._RANK_CACHE["data"] = {}
        api._RANK_CACHE["order"] = []
        e0 = db.data_epoch()
        api._RANK_CACHE["epoch"] = e0
        flag = {"loaded": False}

        def _tracked_load():
            flag["loaded"] = True
            return saved_load()

        api._load_companies = _tracked_load

        def _patched_epoch():
            # 进入函数时的快照在 _load_companies 之前取；进入「计算期」后视为已被并发写推进
            return e0 + 1 if flag["loaded"] else e0

        db.data_epoch = _patched_epoch
        res = api._rank_companies("composite", limit=5)
        assert isinstance(res, list) and len(res) > 0
        # epoch 不一致 → 不应写入缓存（避免过期榜单）；键为 8 元组（含 tier3/sort/order）
        assert ("composite", 5, None, None, None, None, None, "desc") not in api._RANK_CACHE["data"]
    finally:
        db.data_epoch = saved_epoch
        api._load_companies = saved_load
        api._RANK_CACHE.clear()
        api._RANK_CACHE.update(saved_cache)


def test_recommendations_sort_by_subscore_desc(client):
    """?sort_by=<维度> 应按该分项维度降序排列；回退默认仍是总分降序。"""
    # 默认（无 sort_by）：按总分降序
    base = client.get("/api/recommendations/composite").json()["items"]
    totals = [r["total"] for r in base]
    assert totals == sorted(totals, reverse=True)
    # 按估值维度降序：subscores.valuation 序列应非递增
    r = client.get("/api/recommendations/composite?sort_by=valuation").json()
    assert r["sort_by"] == "valuation" and r["order"] == "desc"
    vals = [x["subscores"]["valuation"] for x in r["items"]]
    assert vals == sorted(vals, reverse=True)
    # 排名连续、从 1 开始
    assert [x["rank"] for x in r["items"]] == list(range(1, len(r["items"]) + 1))


def test_recommendations_sort_by_subscore_asc(client):
    """?sort_by=<维度>&order=asc 应按该分项维度升序（如找相对低估标的）。"""
    r = client.get("/api/recommendations/composite?sort_by=valuation&order=asc").json()
    assert r["order"] == "asc"
    vals = [x["subscores"]["valuation"] for x in r["items"]]
    assert vals == sorted(vals), "升序下估值分项应单调递增"


def test_recommendations_sort_by_invalid_falls_back_to_total(client):
    """非法 sort_by 应安全回退到总分降序，不抛异常、不静默错排。"""
    r = client.get("/api/recommendations/composite?sort_by=not_a_dim").json()
    assert r["sort_by"] == "not_a_dim"  # 透传原值（前端可见）
    totals = [x["total"] for x in r["items"]]
    assert totals == sorted(totals, reverse=True)


def test_companies_sort_consensus(client):
    """?sort=consensus 按「被多少策略推荐」降序。"""
    j = client.get("/api/companies?sort=consensus").json()
    counts = [len(c.get("strategy_tags") or []) for c in j["items"]]
    assert counts == sorted(counts, reverse=True)
    # summary 应带 consensus 字段
    assert "consensus" in j["items"][0]


def test_companies_summary_has_consensus(client):
    for c in client.get("/api/companies").json()["items"]:
        assert "consensus" in c
        assert isinstance(c["consensus"], int) and c["consensus"] >= 0


def test_meta_has_consensus_distribution(client):
    """/api/meta 应返回共识度分布（被 N 个策略推荐的公司数）。"""
    m = client.get("/api/meta").json()
    assert "consensus_distribution" in m
    dist = m["consensus_distribution"]
    assert isinstance(dist, dict)
    # 分布键为 0..5 的整数，值为公司数；总和为公司总数
    total = client.get("/api/companies").json()["count"]
    assert sum(dist.values()) == total
    assert all(0 <= int(k) <= 5 for k in dist)


def test_meta_exposes_levels_and_thresholds(client):
    """/api/meta 应暴露等级文案与阈值（单一事实来源镜像），供前端动态图例/高亮。"""
    m = client.get("/api/meta").json()
    assert m["levels"] == ["强关注", "关注", "观察", "谨慎"]
    # 阈值与 models.LEVEL_THRESHOLDS 完全一致（单一事实来源守护；
    # JSON 序列化后元组变列表，故用等价的可序列化形式比较）
    from backend import models, config
    expected = [[n, t] for n, t in models.LEVEL_THRESHOLDS]
    assert m["level_thresholds"] == expected
    assert [[n, t] for n, t in config.LEVEL_THRESHOLDS] == expected
    # consensus_max 等于实际分布的最大键
    assert m["consensus_max"] == max(int(k) for k in m["consensus_distribution"])


def test_meta_exposes_weights_hash(client):
    """/api/meta 应暴露权重内容指纹（可追溯：权重变更自动反映）。"""
    m = client.get("/api/meta").json()
    assert "strategy_weights_hash" in m
    h = m["strategy_weights_hash"]
    assert isinstance(h, str) and len(h) == 10
    assert all(ch in "0123456789abcdef" for ch in h)


def test_strategies_exposes_weights_hash(client):
    """/api/strategies 应暴露权重内容指纹。"""
    r = client.get("/api/strategies")
    assert r.status_code == 200
    assert r.json()["strategy_weights_hash"] == client.get("/api/meta").json()["strategy_weights_hash"]


def test_unlisted_company_no_change_pct(client):
    """未上市公司（无实时价格）change_pct 应为 null，而非合成的虚涨/虚跌。"""
    items = client.get("/api/companies").json()["items"]
    unlisted = [c for c in items if c["market"] == "未上市"]
    assert unlisted, "样本应含未上市公司"
    for c in unlisted:
        assert c["change_pct"] is None
    listed = [c for c in items if c["market"] != "未上市"]
    assert any(isinstance(c["change_pct"], (int, float)) for c in listed)

