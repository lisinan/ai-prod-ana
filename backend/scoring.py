"""5 大策略评分引擎。

设计原则：
- 每个维度得分都能回溯到具体指标（可追溯）；
- 推荐理由由规则基于真实指标生成（可解释，无黑盒）；
- 每个推荐结果都带 总分 / 分项得分 / 排名 / 推荐等级 / 推荐理由 / 主要证据 / 风险提示 / 数据来源 / 更新时间 / 策略版本号。
"""
from . import models
from . import config
from . import common
from datetime import datetime, timezone, timedelta
import math


def clamp(x, lo=0, hi=100):
    try:
        return max(lo, min(hi, float(x)))
    except (TypeError, ValueError):
        return 50.0


def pos(v, lo, hi):
    """越高越好：把 v 从 [lo,hi] 线性映射到 [0,100]。
    非数值（脏数据/缺失）回落中性 50，保证评分永不崩坏。"""
    if hi == lo:
        return 50.0
    try:
        fv = float(v)
    except (TypeError, ValueError):
        return 50.0
    return clamp((fv - lo) / (hi - lo) * 100)


def inv(v, lo, hi):
    """越低越好：把 v 从 [lo,hi] 线性映射到 [100,0]。
    非数值（脏数据/缺失）回落中性 50，保证评分永不崩坏。"""
    if hi == lo:
        return 50.0
    try:
        fv = float(v)
    except (TypeError, ValueError):
        return 50.0
    return clamp(100 - (fv - lo) / (hi - lo) * 100)


def _num(m, k, d=50.0):
    """数值安全取值：非数值（字符串/None/缺失）回落默认值 d。
    用于风险阈值比较与格式化，避免脏数据触发 TypeError。"""
    v = m.get(k, d)
    if v is None:
        return d
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def posn(m, k, lo, hi):
    """pos 的区间映射版，但指标缺失/None 时返回中性 50。

    背景（缺失值中性化）：原 scorer 用 pos(_g(m, key, 50), lo, hi)，
    _g 默认 50 是「指标默认值」而非「中性分」，经 pos/inv 区间映射后
    会被放大成非中性分（如空 metrics 的 revenue_growth=50 被映射到 ~86 分），
    使缺字段标的虚高。这里先判缺失：缺失即直接给中性 50，
    仅当指标真实存在时才做区间映射。直接 0-100 评分类维度（如 industry_position）
    仍用 _g 默认 50（本身即中性分），不受影响。
    """
    v = m.get(k)
    if v is None:
        return 50.0
    return pos(v, lo, hi)


def invn(m, k, lo, hi):
    """inv 的区间映射版，但指标缺失/None 时返回中性 50（见 posn 说明）。"""
    v = m.get(k)
    if v is None:
        return 50.0
    return inv(v, lo, hi)


def _g(m, k, d=50.0):
    v = m.get(k, d)
    return v if v is not None else d


# ---------------------------------------------------------------------------
# 每个策略的维度打分函数：输入 metrics，输出 {dim: 0-100 得分}
# ---------------------------------------------------------------------------
def score_composite(m):
    growth = 0.5 * posn(m, "revenue_growth", -10, 60) + 0.5 * posn(m, "profit_growth", -30, 80)
    profitability = (posn(m, "gross_margin", 10, 70) + posn(m, "net_margin", 0, 30) + posn(m, "roe", 0, 25)) / 3
    safety = 0.6 * invn(m, "debt_ratio", 20, 80) + 0.4 * posn(m, "current_ratio", 0.8, 3)
    valuation = 0.5 * invn(m, "pe", 10, 60) + 0.3 * invn(m, "pb", 1, 10) + 0.2 * invn(m, "valuation_percentile", 20, 80)
    position = _g(m, "industry_position")
    momentum = posn(m, "momentum_3m", -30, 60)
    # ai_relevance 是 0-1 占比；默认按中性 0.5 处理，缺失时落到 50 分而非 5000。
    ai = clamp(_g(m, "ai_relevance", 0.5) * 100)
    return {
        "growth": growth, "profitability": profitability, "safety": safety,
        "valuation": valuation, "position": position, "momentum": momentum, "ai_relevance": ai,
    }


def score_potential(m):
    rev_growth_imp = posn(m, "revenue_growth_delta", -15, 30)
    profit_elasticity = _g(m, "profit_elasticity")
    trend_boost = 10 if str(_g(m, "ai_business_ratio_trend", "")).startswith("改善") else 0
    ai_ratio_up = clamp(posn(m, "ai_business_ratio", 0, 60) + trend_boost)
    rnd_intensity = posn(m, "rnd_ratio", 2, 25)
    val_discount = invn(m, "valuation_percentile", 30, 90)
    low_attention = invn(m, "attention_level", 20, 90)
    not_overheated = invn(m, "momentum_3m", 20, 100)
    return {
        "rev_growth_imp": rev_growth_imp, "profit_elasticity": profit_elasticity,
        "ai_ratio_up": ai_ratio_up, "rnd_intensity": rnd_intensity,
        "val_discount": val_discount, "low_attention": low_attention,
        "not_overheated": not_overheated,
    }


def score_bottleneck(m):
    return {
        "tech_barrier": _g(m, "tech_barrier"),
        "substitution": _g(m, "domestic_substitution_space"),
        "policy": _g(m, "policy_support"),
        "rnd": posn(m, "rnd_ratio", 2, 25),
        "validation": _g(m, "customer_validation"),
        "overseas_risk": _g(m, "overseas_restriction_sensitivity"),
        "scarcity": _g(m, "supply_chain_scarcity"),
    }


def score_capacity(m):
    return {
        "capex": _g(m, "downstream_capex_prosperity"),
        "order_growth": posn(m, "order_growth", -10, 80),
        "capacity_exp": _g(m, "capacity_expansion_signal"),
        "rev_elasticity": _g(m, "revenue_elasticity"),
        "gm_stability": _g(m, "gross_margin_stability"),
        "cust_structure": _g(m, "customer_structure"),
        "delivery": _g(m, "delivery_capability"),
    }


def score_rebound(m):
    return {
        "drawdown": posn(m, "max_drawdown_12m", 5, 60),
        "val_pct": invn(m, "valuation_percentile", 20, 80),
        "fin_stability": _g(m, "financial_stability"),
        "prosperity": _g(m, "industry_prosperity_continuity"),
        "earn_stability": _g(m, "earnings_forecast_stability"),
        "vol_stable": _g(m, "volume_stabilization"),
        "rel_oversold": _g(m, "relative_oversold"),
    }


SCORERS = {
    "composite": score_composite,
    "potential": score_potential,
    "bottleneck": score_bottleneck,
    "capacity": score_capacity,
    "rebound": score_rebound,
}


# 每个维度对应的"主要证据指标"展示（用于可追溯）
DIM_EVIDENCE = {
    "growth": ("revenue_growth", "{:+.0f}%", "营收增速"),
    "profitability": ("gross_margin", "{:.0f}%", "毛利率"),
    "safety": ("debt_ratio", "{:.0f}%", "资产负债率"),
    "valuation": ("valuation_percentile", "{:.0f}分位", "PE历史分位"),
    "position": ("industry_position", "{:.0f}", "行业地位评分"),
    "momentum": ("momentum_3m", "{:+.0f}%", "近3月涨跌"),
    "ai_relevance": ("ai_relevance", "{:.0%}", "AI相关度"),
    "rev_growth_imp": ("revenue_growth_delta", "{:+.0f}%", "营收增速环比变化"),
    "profit_elasticity": ("profit_elasticity", "{:.0f}", "利润弹性评分"),
    "ai_ratio_up": ("ai_business_ratio", "{:.0f}%", "AI业务占比"),
    "rnd_intensity": ("rnd_ratio", "{:.0f}%", "研发强度"),
    "val_discount": ("valuation_percentile", "{:.0f}分位", "估值分位(越低越折价)"),
    "low_attention": ("attention_level", "{:.0f}", "市场关注度(越低越好)"),
    "not_overheated": ("momentum_3m", "{:+.0f}%", "近3月涨跌(越低越不热)"),
    "tech_barrier": ("tech_barrier", "{:.0f}", "技术壁垒评分"),
    "substitution": ("domestic_substitution_space", "{:.0f}", "国产替代空间评分"),
    "policy": ("policy_support", "{:.0f}", "政策支持力度评分"),
    "rnd": ("rnd_ratio", "{:.0f}%", "研发强度"),
    "validation": ("customer_validation", "{:.0f}", "客户验证进展评分"),
    "overseas_risk": ("overseas_restriction_sensitivity", "{:.0f}", "海外限制敏感度评分"),
    "scarcity": ("supply_chain_scarcity", "{:.0f}", "供应链稀缺性评分"),
    "capex": ("downstream_capex_prosperity", "{:.0f}", "下游CAPEX景气评分"),
    "order_growth": ("order_growth", "{:+.0f}%", "订单增速"),
    "capacity_exp": ("capacity_expansion_signal", "{:.0f}", "产能扩张信号评分"),
    "rev_elasticity": ("revenue_elasticity", "{:.0f}", "收入弹性评分"),
    "gm_stability": ("gross_margin_stability", "{:.0f}", "毛利率稳定性评分"),
    "cust_structure": ("customer_structure", "{:.0f}", "客户结构评分"),
    "delivery": ("delivery_capability", "{:.0f}", "交付能力评分"),
    "drawdown": ("max_drawdown_12m", "{:.0f}%", "近12月最大回撤"),
    "val_pct": ("valuation_percentile", "{:.0f}分位", "估值历史分位(越低越好)"),
    "fin_stability": ("financial_stability", "{:.0f}", "财务稳定性评分"),
    "prosperity": ("industry_prosperity_continuity", "{:.0f}", "行业景气延续性评分"),
    "earn_stability": ("earnings_forecast_stability", "{:.0f}", "盈利预测稳定性评分"),
    "vol_stable": ("volume_stabilization", "{:.0f}", "成交企稳信号评分"),
    "rel_oversold": ("relative_oversold", "{:.0f}", "相对行业超卖评分"),
}


def _fmt(v, fmt):
    try:
        return fmt.format(v)
    except Exception:
        return str(v)


def compute_dim_scores(strategy_key, metrics):
    """逐维度打分；任何 NaN / None / 非数值都回落到中性 50，保证总分永不崩坏。"""
    raw = SCORERS[strategy_key](metrics)
    out = {}
    for k, v in raw.items():
        try:
            v = float(v)
            if math.isnan(v) or math.isinf(v):
                v = 50.0
        except (TypeError, ValueError):
            v = 50.0
        out[k] = round(v, 1)
    return out


def compute_total(strategy_key, dim_scores):
    """加权合计；除以权重实际之和（而非硬编码 100），权重表变更时更稳健。"""
    weights = models.STRATEGIES[strategy_key]["weights"]
    wsum = sum(weights.values()) or 1
    total = sum((dim_scores.get(d) or 0) * weights[d] for d in weights) / wsum
    return round(total, 1)


def build_reason(strategy_key, metrics, dim_scores):
    """基于真实指标生成可解释推荐理由（取贡献最大的 3 个维度）。"""
    weights = models.STRATEGIES[strategy_key]["weights"]
    dims = models.STRATEGIES[strategy_key]["dims"]
    contrib = sorted(weights.keys(), key=lambda d: weights[d] * dim_scores.get(d, 0), reverse=True)
    clauses = []
    for d in contrib[:3]:
        score = dim_scores.get(d, 0)
        label = dims[d]
        ev_key, ev_fmt, ev_name = DIM_EVIDENCE.get(d, (None, "{}", d))
        if ev_key:
            clauses.append(f"{label}突出（{score:.0f}分，{ev_name}{_fmt(metrics.get(ev_key), ev_fmt)}）")
        else:
            clauses.append(f"{label}突出（{score:.0f}分）")
    return "；".join(clauses) + "。"


def build_evidence(strategy_key, metrics, dim_scores):
    """可追溯：列出主要支撑指标与数值。"""
    weights = models.STRATEGIES[strategy_key]["weights"]
    contrib = sorted(weights.keys(), key=lambda d: weights[d] * dim_scores.get(d, 0), reverse=True)
    ev = []
    for d in contrib[:4]:
        ev_key, ev_fmt, ev_name = DIM_EVIDENCE.get(d, (None, "{}", d))
        if ev_key:
            ev.append(f"{ev_name}={_fmt(metrics.get(ev_key), ev_fmt)}")
    return ev


def _risk_flags(metrics):
    """风险阈值单一事实来源：把 6 个通用风险主题的「指标 + 阈值 + 方向」集中定义，
    供 build_risks（文案化风险）与 risk_themes（组合层风险主题统计）共用，
    避免两处阈值漂移导致「风险统计」与「风险文案」各说各话——历史上曾出现
    改一处阈值而漏改另一处，使 Dashboard 风险高亮与实际提示口径不一致。

    返回 (flags, values) 二元组：
      - flags  : {flag_name: bool}，阈值与方向均在此一处定义；
      - values : {指标名: 数值}，build_risks 的提示文案复用同一份数值，
        避免「判阈值」与「展示数值」各读一次指标导致的不一致（详见 build_risks）。
    指标值只在此读取一次，flags 与 values 天然同源、永不漂移。
    """
    values = {
        "valuation_percentile": _num(metrics, "valuation_percentile"),
        "momentum_3m": _num(metrics, "momentum_3m"),
        "debt_ratio": _num(metrics, "debt_ratio"),
        "profit_growth": _num(metrics, "profit_growth"),
        "ai_relevance": _num(metrics, "ai_relevance"),
        "financial_stability": _num(metrics, "financial_stability"),
    }
    vp, mo, dr, pg, ar, fs = (
        values["valuation_percentile"], values["momentum_3m"], values["debt_ratio"],
        values["profit_growth"], values["ai_relevance"], values["financial_stability"],
    )
    flags = {
        "high_valuation": vp >= 80,      # PE 历史分位高位
        "overheated": mo >= 60,          # 近3月涨幅偏大
        "high_leverage": dr >= 65,       # 资产负债率偏高
        "earnings_decline": pg < 0,      # 盈利同比下滑
        "low_ai_purity": ar < 0.3,       # AI 相关度偏低
        "weak_fin_stability": fs < 45,   # 财务稳定性弱
    }
    return flags, values


# 风险主题展示文案（与 _risk_flags 的键一一对应；集中维护，避免拼写漂移）
_RISK_FLAG_THEME = {
    "high_valuation": "高估值",
    "overheated": "短期过热",
    "high_leverage": "财务杠杆偏高",
    "earnings_decline": "业绩下滑",
    "low_ai_purity": "AI纯度不足",
    "weak_fin_stability": "财务稳定性弱",
}


def build_risks(metrics, strategy_key):
    """基于指标阈值生成风险提示标签（阈值统一来自 _risk_flags，避免漂移）。"""
    risks = []
    # 复用 _risk_flags 已读取的数值（单一读取）：阈值判定与提示文案展示的「数值」
    # 现在来自同一份快照，避免「判阈值」用一份读、「展示数值」再 _num 读一份导致漂移
    # （历史教训：两处各读一次，任一处调整口径另一处不会同步）。
    flags, vals = _risk_flags(metrics)
    vp = vals["valuation_percentile"]
    mo = vals["momentum_3m"]
    dr = vals["debt_ratio"]
    pg = vals["profit_growth"]
    ar = vals["ai_relevance"]
    if flags["high_valuation"]:
        risks.append(f"估值处于历史高位（PE分位{vp:.0f}%），高估值回撤风险")
    if flags["overheated"]:
        risks.append(f"近3月涨幅{mo:.0f}%偏大，短期过热/获利盘兑现风险")
    if flags["high_leverage"]:
        risks.append(f"资产负债率{dr:.0f}%偏高，财务杠杆风险")
    if flags["earnings_decline"]:
        risks.append(f"盈利同比{pg:.0f}%下滑，业绩兑现风险")
    if flags["low_ai_purity"]:
        risks.append("AI相关度偏低，主题纯度不足风险")
    if strategy_key == "rebound":
        dd = _num(metrics, "max_drawdown_12m")
        if dd < 15:
            risks.append(f"近12月回撤仅{dd:.0f}%，超跌修复空间有限")
        if flags["weak_fin_stability"]:
            risks.append("财务稳定性偏弱，警惕基本面恶化")
    if strategy_key == "bottleneck":
        val = _num(metrics, "customer_validation")
        if val < 45:
            risks.append("客户验证进展尚早，放量节奏不确定")
    if strategy_key == "capacity":
        og = _num(metrics, "order_growth")
        if og < 0:
            risks.append(f"订单增速{og:.0f}%为负，扩产逻辑待验证")
    # 策略层面通用提示
    risks.append(models.STRATEGIES[strategy_key]["risk"])
    # 去重
    seen, out = set(), []
    for r in risks:
        if r not in seen:
            seen.add(r)
            out.append(r)
    return out


def risk_themes(metrics):
    """组合层面的「结构化风险主题」：基于指标阈值统计，用于 Dashboard 风险高亮。

    与 build_risks 共用 _risk_flags 单一阈值来源，文案调整不会改变统计口径；
    返回该标的触发的高频风险主题清单（可空）。
    """
    return [_RISK_FLAG_THEME[k] for k, on in _risk_flags(metrics)[0].items() if on]


# ---------------------------------------------------------------------------
# 排除条件（可解释 / 可追溯）：把 models.STRATEGIES[k]["exclude"] 的命名条件
# 落地为「客观、可回溯」的指标规则。每条规则都可回溯到具体指标，命中即说明原因。
# 注意：排除只做「标记 + 理由」，不直接把公司从榜单删除——保证透明、可追溯，
# 是否纳入推荐由 strategy_tags 联动（见 seed_data / ingestion）。
# ---------------------------------------------------------------------------
EXCLUDE_RULES = {
    "composite": [
        ("财务明显恶化", lambda m: _g(m, "profit_growth") < -20),
        ("流动性太差", lambda m: _g(m, "current_ratio", 2.0) < 1.0),
        ("连续亏损且无改善迹象", lambda m: _g(m, "net_margin") < 0 and _g(m, "profit_growth") < 0),
        ("数据缺失严重", lambda m: m.get("ai_relevance") is None or m.get("market_cap") is None),
    ],
    "potential": [
        ("已有明显泡沫", lambda m: _g(m, "valuation_percentile") >= 90),
        ("主业与AI关联弱", lambda m: _g(m, "ai_relevance", 0.5) < 0.3),
        ("业绩持续下滑", lambda m: _g(m, "revenue_growth") < 0 and _g(m, "profit_growth") < 0),
    ],
    "bottleneck": [
        ("技术路线被证伪", lambda m: _g(m, "tech_barrier") < 30),
        ("替代空间已被充分定价", lambda m: _g(m, "domestic_substitution_space") < 35),
        ("无实质客户验证", lambda m: _g(m, "customer_validation") < 40),
    ],
    "capacity": [
        ("下游资本开支放缓", lambda m: _g(m, "downstream_capex_prosperity") < 50),
        ("订单证伪", lambda m: _g(m, "order_growth") < 0),
        ("产能严重过剩", lambda m: _g(m, "capacity_expansion_signal") > 80 and _g(m, "industry_prosperity_continuity") < 55),
    ],
    "rebound": [
        ("业绩持续恶化", lambda m: _g(m, "profit_growth") < -15),
        ("核心逻辑破坏", lambda m: _g(m, "financial_stability") < 40),
        ("财务风险显著上升", lambda m: _g(m, "debt_ratio") > 70),
    ],
}


def _safe_bool(fn, m):
    try:
        return bool(fn(m))
    except Exception:
        return False


def evaluate_exclusion(strategy_key, metrics):
    """返回 (excluded: bool, reason: str|None)。

    命中的排除条件逐条列出原因，便于前端展示与审计；无命中返回 (False, None)。
    """
    rules = EXCLUDE_RULES.get(strategy_key, [])
    triggered = [name for name, fn in rules if _safe_bool(fn, metrics)]
    if triggered:
        return True, "；".join(triggered)
    return False, None


def score_company(strategy_key, metrics, updated_at, data_source):
    dim_scores = compute_dim_scores(strategy_key, metrics)
    total = compute_total(strategy_key, dim_scores)
    level = models.level_from_score(total)
    excluded, exclude_reason = evaluate_exclusion(strategy_key, metrics)
    return {
        "strategy": strategy_key,
        "strategy_name": models.STRATEGIES[strategy_key]["name"],
        "total": total,
        "subscores": dim_scores,
        "level": level,
        "reason": build_reason(strategy_key, metrics, dim_scores),
        "evidence": build_evidence(strategy_key, metrics, dim_scores),
        "risks": build_risks(metrics, strategy_key),
        "excluded": excluded,
        "exclude_reason": exclude_reason,
        "data_source": data_source,
        "strategy_version": config.STRATEGY_VERSION,
        "updated_at": updated_at,
    }


def score_all_strategies(metrics, updated_at, data_source):
    return {k: score_company(k, metrics, updated_at, data_source) for k in models.STRATEGY_KEYS}


def beijing_now():
    return common.beijing_now()


def rank_companies(companies, strategy_key, limit=None, market=None, tier1=None, tier2=None,
                   tier3=None, sort_by=None, order="desc"):
    """对某公司列表按某策略排序，返回带排名的推荐列表。

    tier2 过滤（二级环节）与 market / tier1 同源：在循环顶部对候选集裁剪，
    任一过滤条件不符的公司直接 skip、连 rec 字典都不构建，
    避免「先为全部公司建字典、再整体过滤」的冗余开销；排序结果与原先
    先构建后过滤完全一致。供「产业链图谱 → 某环节 → 该环节推荐」等场景
    复用同一份排名逻辑，也与 /api/companies 已支持的 tier2 过滤保持一致。

    sort_by / order（新增）：支持按「某分项维度」而非总分排序，便于在策略榜内
    做横向分析（如「综合评分榜内按估值维度升序，找相对低估标的」）。
    - sort_by 省略或为 "total"：按该策略总分降序（默认、与旧行为一致）；
    - sort_by 为合法维度键：按该维度得分排序，order="asc"/"desc" 控制方向；
    - sort_by 为非法值：安全回退到总分降序，绝不抛异常 / 不静默错排。
    """
    recs = []
    for c in companies:
        # 过滤前置：不满足 market / tier1 / tier2 直接跳过，零字典开销
        if market and c.get("market") != market:
            continue
        if tier1 and c.get("tier1") != tier1:
            continue
        if tier2 and c.get("tier2") != tier2:
            continue
        # tier3（三级标签）过滤：与 tier1/tier2 同源，在循环顶部裁剪、零字典开销。
        # 产业链分类体系定义了 tier3（如 GPU/ASIC/光芯片），此前 API 只能按一/二级
        # 环节过滤，无法下钻到具体三级标签；新增此过滤使「产业链图谱 → 某三级标签」
        # 与策略榜内按三级标签筛选成为可能，与 /api/companies 的 tier3 过滤保持一致。
        if tier3 and c.get("tier3") != tier3:
            continue
        scores = c.get("scores") or {}
        s = scores.get(strategy_key)
        if not s:
            continue
        m = c.get("metrics") or {}
        rec = {
            "id": c["id"],
            "ticker": c.get("ticker"),
            "name": c.get("name"),
            "market": c.get("market"),
            "tier1": c.get("tier1"),
            "tier2": c.get("tier2"),
            "tier3": c.get("tier3"),
            "ai_relevance": c.get("ai_relevance"),
            "total": s["total"],
            "subscores": s["subscores"],
            "level": s["level"],
            "reason": s["reason"],
            "evidence": s["evidence"],
            "risks": s["risks"],
            "excluded": s.get("excluded", False),
            "exclude_reason": s.get("exclude_reason"),
            "data_source": s["data_source"],
            "strategy_version": s["strategy_version"],
            "updated_at": s["updated_at"],
            "change_pct": m.get("change_pct"),
            "market_cap": c.get("market_cap"),
        }
        recs.append(rec)
    # 排序：默认总分降序；支持按分项维度排序；同分以名称稳定兜底，避免顺序抖动
    valid_dims = models.STRATEGIES[strategy_key]["weights"].keys()
    asc = (order or "desc").lower() == "asc"
    if sort_by and sort_by != "total":
        if sort_by in valid_dims:
            recs.sort(key=lambda r: (
                r["subscores"].get(sort_by, 50.0) if asc
                else -r["subscores"].get(sort_by, 50.0),
                r.get("name") or r.get("ticker") or "",
            ))
        else:
            # 非法维度：安全回退到总分降序，不抛异常
            recs.sort(key=lambda r: (-r["total"], r.get("name") or r.get("ticker") or ""))
    else:
        recs.sort(key=lambda r: (-r["total"], r.get("name") or r.get("ticker") or ""))
    for i, r in enumerate(recs, 1):
        r["rank"] = i
    if limit:
        recs = recs[:limit]
    return recs
