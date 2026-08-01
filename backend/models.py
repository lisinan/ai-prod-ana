"""数据模型：产业链分类体系 + 5 大策略定义（权重严格来自产品方案）。

所有推荐都必须可解释、可追溯：每个维度的得分都能回溯到具体指标。
"""

# ---------------------------------------------------------------------------
# 产业链分类体系（上游 / 中游 / 下游）
# tier2 为二级环节，tier3 为该环节下的示例三级标签
# ---------------------------------------------------------------------------
CHAIN_TAXONOMY = {
    "上游": {
        "算力芯片": ["GPU", "ASIC", "AI 训练芯片", "推理芯片", "HBM"],
        "半导体设备": ["光刻机", "刻蚀机", "薄膜沉积", "量测设备", "清洗设备"],
        "半导体材料": ["光刻胶", "电子特气", "硅片", "CMP 材料", "靶材"],
        "光模块": ["800G 光模块", "1.6T 光模块", "光芯片", "CPO"],
        "服务器": ["AI 服务器", "液冷服务器", "整机代工", "主板"],
        "液冷": ["冷板液冷", "浸没式液冷", "CDU", "快接接头"],
        "IDC": ["智算中心", "数据中心运营", "机房温控", "电力配套"],
        "电源": ["服务器电源", "PSU", "储能配套", "UPS"],
    },
    "中游": {
        "大模型": ["基础大模型", "多模态模型", "行业模型", "模型API"],
        "云平台": ["智算云", "MaaS", "GPU 云", "私有云"],
        "数据服务": ["数据标注", "数据集", "数据治理", "向量数据库"],
        "AI工具链": ["训练框架", "推理引擎", "MLOps", "编译器", "EDA"],
    },
    "下游": {
        "AI办公": ["办公助手", "协作软件", "文档智能", "邮箱智能"],
        "AI金融": ["智能投研", "风控", "智能客服", "量化"],
        "AI医疗": ["医疗影像", "新药研发", "智能问诊", "基因"],
        "智能汽车": ["智能驾驶", "座舱", "域控", "车端算力"],
        "机器人": ["人形机器人", "工业机器人", "减速器", "执行器"],
        "AI终端": ["AI PC", "AI 手机", "AI 眼镜", "边缘AI"],
    },
}

# 便捷：一级环节列表
TIER1_LIST = list(CHAIN_TAXONOMY.keys())
# 全部二级环节（扁平）
TIER2_LIST = [t2 for t1 in CHAIN_TAXONOMY for t2 in CHAIN_TAXONOMY[t1]]


# ---------------------------------------------------------------------------
# 推荐等级（阈值单一事实来源）
# ---------------------------------------------------------------------------
LEVELS = ["强关注", "关注", "观察", "谨慎"]

# 推荐等级阈值（单一事实来源）：level_from_score 与前端等级筛选/晒图共用本表，
# 改一处即全链路同步，避免「后端逻辑」与「config 文案注释」各写一份阈值而悄然漂移
# （历史上 config.py 曾单独声明 LEVEL_STRONG/WATCH/OBSERVE/CAUTION 仅作注释，
# 实际阈值却硬编码在 level_from_score，形成双重事实来源；现收敛到本表）。
# 顺序：从高到低。（强关注, 关注, 观察, 谨慎）对应 [80, 65, 50)，低于 50 即谨慎。
LEVEL_THRESHOLDS = [
    ("强关注", 80),
    ("关注", 65),
    ("观察", 50),
]


def level_from_score(score: float) -> str:
    """分数 -> 推荐等级。阈值来自 LEVEL_THRESHOLDS 单一事实来源，绝不另写硬编码。"""
    score = float(score)
    for name, thr in LEVEL_THRESHOLDS:
        if score >= thr:
            return name
    return "谨慎"


# 推荐标签阈值（单一事实来源）：某策略总分 >= 本值 且 未被该策略排除，
# 即纳入该策略「推荐池」并授予对应 strategy_tag。
# 种子构建（seed_data.build_seed）与在线刷新（ingestion.refresh_live）必须共用本常量——
# 此前两处各自硬编码 55，任一处调整都会让「刷新后标签」与「种子标签」悄然不一致，
# 表现为同一公司离网/在线两种状态下推荐标签不同。集中于此，改一处即全链路同步。
TAG_THRESHOLD = 55


# ---------------------------------------------------------------------------
# 5 大策略定义
# 每个策略：
#   name        中文名
#   weights     维度权重（来自产品方案，合计 100）
#   dims        维度中文名映射（用于前端展示与理由生成）
#   scenario    适用场景
#   definition  策略定义
#   exclude     排除条件
#   risk        策略层面风险提示
# ---------------------------------------------------------------------------
STRATEGIES = {
    "composite": {
        "name": "综合评分",
        "definition": "筛选整体质量较高、适合重点跟踪的公司。",
        "scenario": "寻找基本面扎实、各维度均衡的优质标的。",
        "weights": {
            "growth": 20,
            "profitability": 20,
            "safety": 15,
            "valuation": 15,
            "position": 15,
            "momentum": 10,
            "ai_relevance": 5,
        },
        "dims": {
            "growth": "成长性",
            "profitability": "盈利能力",
            "safety": "财务安全",
            "valuation": "估值合理性",
            "position": "行业地位",
            "momentum": "市场表现",
            "ai_relevance": "AI相关度",
        },
        "exclude": ["财务明显恶化", "流动性太差", "连续亏损且无改善迹象", "数据缺失严重"],
        "risk": "综合打分高不代表短期上涨；需结合估值与景气周期。",
    },
    "potential": {
        "name": "潜力挖掘",
        "definition": "发现尚未充分定价、但具备边际改善的公司。",
        "scenario": "找还没充分上涨的弹性标的、边际改善公司。",
        "weights": {
            "rev_growth_imp": 20,
            "profit_elasticity": 15,
            "ai_ratio_up": 20,
            "rnd_intensity": 10,
            "val_discount": 15,
            "low_attention": 10,
            "not_overheated": 10,
        },
        "dims": {
            "rev_growth_imp": "营收增速改善",
            "profit_elasticity": "利润弹性",
            "ai_ratio_up": "AI业务占比提升",
            "rnd_intensity": "研发强度",
            "val_discount": "估值相对折价",
            "low_attention": "市场关注度低",
            "not_overheated": "股价未明显过热",
        },
        "exclude": ["已有明显泡沫", "主业与AI关联弱", "业绩持续下滑"],
        "risk": "边际改善能否兑现存在不确定性；需跟踪订单与验证进展。",
    },
    "bottleneck": {
        "name": "卡脖子受益",
        "definition": "识别国产替代、自主可控、安全可控方向受益标的。",
        "scenario": "国产替代、供应链安全、政策催化。",
        "weights": {
            "tech_barrier": 20,
            "substitution": 20,
            "policy": 15,
            "rnd": 15,
            "validation": 15,
            "overseas_risk": 10,
            "scarcity": 5,
        },
        "dims": {
            "tech_barrier": "技术壁垒",
            "substitution": "国产替代空间",
            "policy": "政策支持力度",
            "rnd": "研发投入强度",
            "validation": "客户验证进展",
            "overseas_risk": "海外限制敏感度",
            "scarcity": "供应链稀缺性",
        },
        "exclude": ["技术路线被证伪", "替代空间已被充分定价", "无实质客户验证"],
        "risk": "国产替代周期长，验证与放量节奏可能慢于预期。",
    },
    "capacity": {
        "name": "扩产利好",
        "definition": "寻找受益于 AI 基础设施扩张的公司。",
        "scenario": "AI基建扩张、智算中心建设、数据中心投资上行。",
        "weights": {
            "capex": 20,
            "order_growth": 20,
            "capacity_exp": 15,
            "rev_elasticity": 15,
            "gm_stability": 10,
            "cust_structure": 10,
            "delivery": 10,
        },
        "dims": {
            "capex": "下游CAPEX景气",
            "order_growth": "订单增长",
            "capacity_exp": "产能扩张",
            "rev_elasticity": "收入弹性",
            "gm_stability": "毛利率稳定性",
            "cust_structure": "客户结构",
            "delivery": "交付能力",
        },
        "exclude": ["下游资本开支放缓", "订单证伪", "产能严重过剩"],
        "risk": "扩产兑现与价格战风险；警惕产能过剩与毛利下滑。",
    },
    "rebound": {
        "name": "超跌修复",
        "definition": "寻找基本面未明显恶化、但估值和股价已明显回落的公司。",
        "scenario": "寻找情绪修复机会、被错杀公司。",
        "weights": {
            "drawdown": 20,
            "val_pct": 20,
            "fin_stability": 20,
            "prosperity": 15,
            "earn_stability": 10,
            "vol_stable": 10,
            "rel_oversold": 5,
        },
        "dims": {
            "drawdown": "股价回撤幅度",
            "val_pct": "估值历史分位",
            "fin_stability": "财务稳定性",
            "prosperity": "行业景气延续性",
            "earn_stability": "盈利预测稳定性",
            "vol_stable": "成交企稳信号",
            "rel_oversold": "相对行业超卖程度",
        },
        "exclude": ["业绩持续恶化", "核心逻辑破坏", "财务风险显著上升"],
        "risk": "超跌可能反映基本面问题；需确认逻辑未被破坏。",
    },
}

STRATEGY_KEYS = list(STRATEGIES.keys())
