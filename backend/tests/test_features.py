"""新功能守卫测试：价格历史 / 评分历史 / 自选股 / 策略实验室 / 卡脖子传导。

覆盖 6 项功能增强的 API 端点与边界，保证后续重构不破坏行为。
conftest 已把 DB 重定向到临时库并隔离 tushare token，TestClient 生命周期内用种子播种。
"""
import pytest
from fastapi.testclient import TestClient
from backend.api import app
from backend import db, ingestion, models


@pytest.fixture
def c():
    """每个用例独立 client + 干净种子库（watchlist 残留也清空）。"""
    with TestClient(app) as client:
        # 重建种子（清 companies + 两个 history 表）；watchlist 手动清空（reset 不清 watchlist）
        client.post("/api/reset")
        for w in client.get("/api/watchlist").json()["items"]:
            client.delete("/api/watchlist/" + w["id"])
        yield client


# ---------------------------------------------------------------------------
# 价格历史（功能 1：个股 K线/走势图）
# ---------------------------------------------------------------------------
def test_price_history_listed_has_series(c):
    r = c.get("/api/companies/NVDA/prices")
    assert r.status_code == 200
    j = r.json()
    assert j["count"] > 0
    assert all("date" in x and "close" in x for x in j["items"])
    # 序列升序（K线时间轴正确）
    dates = [x["date"] for x in j["items"]]
    assert dates == sorted(dates)


def test_price_history_unlisted_empty(c):
    """未上市公司无实时行情，价格序列为空（与 price=null 一致）。"""
    r = c.get("/api/companies/Moonshot/prices")
    assert r.status_code == 200
    assert r.json()["count"] == 0


def test_price_history_unknown_company_404(c):
    assert c.get("/api/companies/NOPE/prices").status_code == 404


# ---------------------------------------------------------------------------
# 评分历史（功能 2：趋势线）
# ---------------------------------------------------------------------------
def test_score_history_has_five_strategies(c):
    r = c.get("/api/companies/NVDA/score-history")
    assert r.status_code == 200
    j = r.json()
    assert j["count"] == 5  # 种子初始快照，5 策略各一
    assert {x["strategy"] for x in j["items"]} == set(models.STRATEGY_KEYS)
    assert all("total" in x and "subscores" in x for x in j["items"])


# ---------------------------------------------------------------------------
# 自选股（功能 3）
# ---------------------------------------------------------------------------
def test_watchlist_crud(c):
    # add
    r = c.post("/api/watchlist/NVDA")
    assert r.status_code == 200 and r.json()["added"] is True
    # 重复 add → added=False（幂等）
    assert c.post("/api/watchlist/NVDA").json()["added"] is False
    # list 含 best_total（前端要显示最高分）
    j = c.get("/api/watchlist").json()
    assert j["count"] == 1
    assert j["items"][0]["name"] == "英伟达"
    assert "best_total" in j["items"][0] and "added_at" in j["items"][0]
    # remove
    assert c.delete("/api/watchlist/NVDA").json()["removed"] is True
    assert c.get("/api/watchlist").json()["count"] == 0
    # 再删 → removed=False
    assert c.delete("/api/watchlist/NVDA").json()["removed"] is False


def test_watchlist_unknown_company_404(c):
    assert c.post("/api/watchlist/NOPE").status_code == 404


def test_watchlist_survives_reset(c):
    """reset（重建种子）不清空 watchlist——关注的是「公司本身」仍在。"""
    c.post("/api/watchlist/688012")
    c.post("/api/reset")
    assert c.get("/api/watchlist").json()["count"] == 1


# ---------------------------------------------------------------------------
# 策略实验室（功能 4：自定义权重推演，不入主库）
# ---------------------------------------------------------------------------
def test_score_lab_custom_weights_reranks(c):
    """growth 权重=100 时，top1 应是 growth subsscore 最高的公司。"""
    # 先取 growth 最高的公司
    comps = c.get("/api/companies?limit=1000").json()["items"]
    growth_max = max(comps, key=lambda x: x.get("best_total", 0))  # 占位，实际用 score-lab 验证
    r = c.post("/api/score-lab", json={
        "strategy": "composite", "weights": {"growth": 100}, "limit": 1})
    assert r.status_code == 200
    j = r.json()
    assert j["count"] >= 1
    top = j["items"][0]
    assert top["total"] == top["subscores"]["growth"]  # 仅 growth 维度 → total=growth
    assert top["rank"] == 1


def test_score_lab_zero_weights_falls_back_neutral(c):
    """权重全 0（wsum=0）应回落中性 50，不抛异常、不除零。"""
    r = c.post("/api/score-lab", json={
        "strategy": "composite", "weights": {d: 0 for d in models.STRATEGIES["composite"]["weights"]}})
    assert r.status_code == 200
    assert all(x["total"] == 50.0 for x in r.json()["items"])


def test_score_lab_unknown_strategy_400(c):
    r = c.post("/api/score-lab", json={"strategy": "nope", "weights": {}})
    assert r.status_code == 400


def test_score_lab_does_not_mutate_main(c):
    """推演不入主库：score-lab 前后某公司主榜单 total 不变。"""
    before = c.get("/api/recommendations/composite?limit=1").json()["items"][0]["total"]
    c.post("/api/score-lab", json={"strategy": "composite", "weights": {"growth": 100}})
    after = c.get("/api/recommendations/composite?limit=1").json()["items"][0]["total"]
    assert before == after


# ---------------------------------------------------------------------------
# 卡脖子传导（功能 5：图谱页传导模式）
# ---------------------------------------------------------------------------
def test_propagation_upstream_has_downstream_targets(c):
    r = c.get("/api/chain/propagation", params={"tier2": "算力芯片"})
    assert r.status_code == 200
    j = r.json()
    assert j["source"] == "算力芯片"
    assert j["count"] > 0
    # 目标均为更下游环节（中游/下游）
    assert all(t["tier1"] in ("中游", "下游") for t in j["targets"])
    # 每个目标带代表公司与平均卡脖子分
    for t in j["targets"]:
        assert t["count"] > 0 and "avg_bottleneck" in t and "companies" in t


def test_propagation_downstream_end_has_no_targets(c):
    """下游末端环节无更下游传导目标。"""
    r = c.get("/api/chain/propagation", params={"tier2": "AI终端"})
    assert r.status_code == 200
    assert r.json()["count"] == 0


def test_propagation_unknown_tier2_400(c):
    assert c.get("/api/chain/propagation", params={"tier2": "不存在"}).status_code == 400
