"""内置种子数据集（AI 产业链公司库）。

说明：
- 这是一套「示例/演示」数据：基础面为近似真实值，策略维度来自同环节画像 + 确定性扰动。
- 当网络可用时，ingestion 模块会用 yfinance / AkShare 拉取真实行情财务并覆盖缓存；
  离网时直接读取本缓存，保证「网络请求关键数据，离网后可查看」。
- 所有数字均为样本值，仅供方法演示，不构成投资建议。
"""
import hashlib
from datetime import datetime, timedelta
from . import scoring
from . import config
from . import models

# 注：dd12（近12月最大回撤）不是基础面输入，由估值分位反推得到，故不在 RAW 字段中。
FIELDS = [
    "ticker", "name", "market", "main", "industry", "tier1", "tier2", "tier3", "ai",
    "mcap", "price", "chg", "pe", "pb", "ps", "rev", "rg", "pg", "gm", "nm", "roe",
    "dr", "cr", "rnd", "ytd", "mom3", "vpct",
]

# 各二级环节的「定性维度画像」（0-100；order_growth 为百分比）
PROFILE = {
    "算力芯片": dict(tech_barrier=90, domestic_substitution_space=55, policy_support=80, customer_validation=88, overseas_restriction_sensitivity=85, supply_chain_scarcity=90, downstream_capex_prosperity=90, order_growth=50, capacity_expansion_signal=82, revenue_elasticity=85, gross_margin_stability=85, customer_structure=88, delivery_capability=82, industry_prosperity_continuity=88, earnings_forecast_stability=80, volume_stabilization=70, relative_oversold=40, attention_level=90, ai_business_ratio=92),
    "半导体设备": dict(tech_barrier=88, domestic_substitution_space=90, policy_support=92, customer_validation=72, overseas_restriction_sensitivity=88, supply_chain_scarcity=85, downstream_capex_prosperity=80, order_growth=35, capacity_expansion_signal=70, revenue_elasticity=72, gross_margin_stability=78, customer_structure=75, delivery_capability=70, industry_prosperity_continuity=82, earnings_forecast_stability=72, volume_stabilization=65, relative_oversold=50, attention_level=78, ai_business_ratio=55),
    "半导体材料": dict(tech_barrier=82, domestic_substitution_space=88, policy_support=85, customer_validation=65, overseas_restriction_sensitivity=82, supply_chain_scarcity=80, downstream_capex_prosperity=72, order_growth=28, capacity_expansion_signal=62, revenue_elasticity=65, gross_margin_stability=72, customer_structure=68, delivery_capability=66, industry_prosperity_continuity=75, earnings_forecast_stability=68, volume_stabilization=60, relative_oversold=52, attention_level=68, ai_business_ratio=45),
    "光模块": dict(tech_barrier=78, domestic_substitution_space=70, policy_support=78, customer_validation=82, overseas_restriction_sensitivity=75, supply_chain_scarcity=78, downstream_capex_prosperity=92, order_growth=70, capacity_expansion_signal=85, revenue_elasticity=88, gross_margin_stability=75, customer_structure=82, delivery_capability=80, industry_prosperity_continuity=90, earnings_forecast_stability=82, volume_stabilization=72, relative_oversold=45, attention_level=85, ai_business_ratio=85),
    "服务器": dict(tech_barrier=70, domestic_substitution_space=68, policy_support=78, customer_validation=80, overseas_restriction_sensitivity=72, supply_chain_scarcity=72, downstream_capex_prosperity=90, order_growth=55, capacity_expansion_signal=78, revenue_elasticity=82, gross_margin_stability=70, customer_structure=78, delivery_capability=82, industry_prosperity_continuity=88, earnings_forecast_stability=78, volume_stabilization=68, relative_oversold=48, attention_level=80, ai_business_ratio=80),
    "液冷": dict(tech_barrier=65, domestic_substitution_space=72, policy_support=80, customer_validation=72, overseas_restriction_sensitivity=60, supply_chain_scarcity=68, downstream_capex_prosperity=88, order_growth=60, capacity_expansion_signal=82, revenue_elasticity=80, gross_margin_stability=72, customer_structure=74, delivery_capability=76, industry_prosperity_continuity=85, earnings_forecast_stability=76, volume_stabilization=66, relative_oversold=50, attention_level=72, ai_business_ratio=78),
    "IDC": dict(tech_barrier=55, domestic_substitution_space=60, policy_support=85, customer_validation=70, overseas_restriction_sensitivity=50, supply_chain_scarcity=60, downstream_capex_prosperity=92, order_growth=45, capacity_expansion_signal=85, revenue_elasticity=78, gross_margin_stability=68, customer_structure=72, delivery_capability=74, industry_prosperity_continuity=85, earnings_forecast_stability=72, volume_stabilization=64, relative_oversold=52, attention_level=70, ai_business_ratio=70),
    "电源": dict(tech_barrier=62, domestic_substitution_space=70, policy_support=78, customer_validation=72, overseas_restriction_sensitivity=66, supply_chain_scarcity=70, downstream_capex_prosperity=88, order_growth=50, capacity_expansion_signal=78, revenue_elasticity=78, gross_margin_stability=72, customer_structure=74, delivery_capability=78, industry_prosperity_continuity=82, earnings_forecast_stability=74, volume_stabilization=66, relative_oversold=50, attention_level=66, ai_business_ratio=72),
    "大模型": dict(tech_barrier=88, domestic_substitution_space=75, policy_support=90, customer_validation=78, overseas_restriction_sensitivity=80, supply_chain_scarcity=82, downstream_capex_prosperity=78, order_growth=40, capacity_expansion_signal=60, revenue_elasticity=70, gross_margin_stability=70, customer_structure=76, delivery_capability=72, industry_prosperity_continuity=82, earnings_forecast_stability=70, volume_stabilization=62, relative_oversold=55, attention_level=88, ai_business_ratio=90),
    "云平台": dict(tech_barrier=80, domestic_substitution_space=65, policy_support=85, customer_validation=82, overseas_restriction_sensitivity=72, supply_chain_scarcity=75, downstream_capex_prosperity=88, order_growth=42, capacity_expansion_signal=72, revenue_elasticity=76, gross_margin_stability=78, customer_structure=82, delivery_capability=84, industry_prosperity_continuity=85, earnings_forecast_stability=78, volume_stabilization=66, relative_oversold=50, attention_level=85, ai_business_ratio=75),
    "数据服务": dict(tech_barrier=70, domestic_substitution_space=72, policy_support=82, customer_validation=66, overseas_restriction_sensitivity=68, supply_chain_scarcity=70, downstream_capex_prosperity=75, order_growth=38, capacity_expansion_signal=55, revenue_elasticity=68, gross_margin_stability=70, customer_structure=70, delivery_capability=68, industry_prosperity_continuity=78, earnings_forecast_stability=68, volume_stabilization=58, relative_oversold=55, attention_level=62, ai_business_ratio=80),
    "AI工具链": dict(tech_barrier=92, domestic_substitution_space=90, policy_support=92, customer_validation=64, overseas_restriction_sensitivity=90, supply_chain_scarcity=88, downstream_capex_prosperity=70, order_growth=30, capacity_expansion_signal=55, revenue_elasticity=62, gross_margin_stability=75, customer_structure=68, delivery_capability=64, industry_prosperity_continuity=78, earnings_forecast_stability=66, volume_stabilization=58, relative_oversold=55, attention_level=70, ai_business_ratio=70),
    "AI办公": dict(tech_barrier=72, domestic_substitution_space=60, policy_support=80, customer_validation=75, overseas_restriction_sensitivity=55, supply_chain_scarcity=60, downstream_capex_prosperity=70, order_growth=35, capacity_expansion_signal=50, revenue_elasticity=65, gross_margin_stability=78, customer_structure=72, delivery_capability=74, industry_prosperity_continuity=78, earnings_forecast_stability=72, volume_stabilization=60, relative_oversold=55, attention_level=78, ai_business_ratio=78),
    "AI金融": dict(tech_barrier=70, domestic_substitution_space=62, policy_support=82, customer_validation=74, overseas_restriction_sensitivity=52, supply_chain_scarcity=60, downstream_capex_prosperity=68, order_growth=32, capacity_expansion_signal=48, revenue_elasticity=62, gross_margin_stability=76, customer_structure=72, delivery_capability=74, industry_prosperity_continuity=76, earnings_forecast_stability=70, volume_stabilization=58, relative_oversold=55, attention_level=70, ai_business_ratio=70),
    "AI医疗": dict(tech_barrier=76, domestic_substitution_space=65, policy_support=85, customer_validation=70, overseas_restriction_sensitivity=58, supply_chain_scarcity=62, downstream_capex_prosperity=66, order_growth=30, capacity_expansion_signal=48, revenue_elasticity=60, gross_margin_stability=75, customer_structure=70, delivery_capability=70, industry_prosperity_continuity=75, earnings_forecast_stability=68, volume_stabilization=56, relative_oversold=55, attention_level=66, ai_business_ratio=68),
    "智能汽车": dict(tech_barrier=74, domestic_substitution_space=68, policy_support=84, customer_validation=76, overseas_restriction_sensitivity=60, supply_chain_scarcity=66, downstream_capex_prosperity=74, order_growth=36, capacity_expansion_signal=60, revenue_elasticity=70, gross_margin_stability=72, customer_structure=76, delivery_capability=78, industry_prosperity_continuity=80, earnings_forecast_stability=72, volume_stabilization=60, relative_oversold=52, attention_level=74, ai_business_ratio=72),
    "机器人": dict(tech_barrier=80, domestic_substitution_space=82, policy_support=88, customer_validation=66, overseas_restriction_sensitivity=72, supply_chain_scarcity=78, downstream_capex_prosperity=70, order_growth=34, capacity_expansion_signal=58, revenue_elasticity=66, gross_margin_stability=70, customer_structure=70, delivery_capability=72, industry_prosperity_continuity=78, earnings_forecast_stability=68, volume_stabilization=58, relative_oversold=55, attention_level=76, ai_business_ratio=65),
    "AI终端": dict(tech_barrier=72, domestic_substitution_space=64, policy_support=80, customer_validation=72, overseas_restriction_sensitivity=58, supply_chain_scarcity=64, downstream_capex_prosperity=72, order_growth=34, capacity_expansion_signal=58, revenue_elasticity=68, gross_margin_stability=72, customer_structure=72, delivery_capability=76, industry_prosperity_continuity=78, earnings_forecast_stability=70, volume_stabilization=60, relative_oversold=53, attention_level=72, ai_business_ratio=70),
}

# 基础公司库（字段顺序见 FIELDS）。mcap/rev 单位：亿元人民币；price 为当地货币。
RAW = [
    # ---- 上游 · 算力芯片 ----
    ("NVDA", "英伟达", "美股", "GPU/AI计算芯片", "半导体", "上游", "算力芯片", "GPU", 0.98, 230000, 125, 1.5, 65, 45, 35, 3800, 110, 60, 70, 55, 95, 35, 2.5, 12, 70, 90, 80),
    ("AMD", "超威半导体", "美股", "CPU/GPU/AI芯片", "半导体", "上游", "算力芯片", "GPU", 0.92, 17000, 105, 2.0, 120, 8, 18, 1500, 25, 30, 50, 12, 12, 40, 2.2, 8, 55, 80, 55),
    ("688256", "寒武纪", "A股", "AI训练/推理芯片", "半导体", "上游", "算力芯片", "ASIC", 0.95, 2200, 520, 3.2, 220, 12, 40, 25, 80, -20, 60, -25, -10, 30, 1.5, 50, 120, 40, 45),
    # ---- 上游 · 半导体设备 ----
    ("688012", "中微公司", "A股", "刻蚀/MOCVD设备", "半导体设备", "上游", "半导体设备", "刻蚀机", 0.8, 1200, 195, 2.1, 70, 8, 20, 65, 35, 25, 45, 28, 12, 28, 2.8, 22, 60, 55, 35),
    ("002371", "北方华创", "A股", "半导体设备平台", "半导体设备", "上游", "半导体设备", "薄膜沉积", 0.82, 1800, 340, 1.8, 38, 6, 12, 220, 40, 30, 43, 22, 15, 50, 2.2, 25, 55, 50, 38),
    ("688072", "拓荆科技", "A股", "薄膜沉积设备", "半导体设备", "上游", "半导体设备", "薄膜沉积", 0.78, 600, 320, 2.5, 65, 9, 22, 30, 45, 35, 50, 25, 14, 40, 2.5, 28, 50, 45, 40),
    ("ASML", "阿斯麦", "美股", "光刻机", "半导体设备", "上游", "半导体设备", "光刻机", 0.85, 23000, 920, 1.2, 42, 18, 22, 280, 25, 20, 55, 30, 45, 30, 2.5, 10, 45, 60, 30),
    # ---- 上游 · 半导体材料 ----
    ("688126", "沪硅产业", "A股", "半导体硅片", "半导体材料", "上游", "半导体材料", "硅片", 0.7, 400, 16, 1.5, 150, 3, 10, 40, 30, 15, 18, 5, 3, 45, 1.2, 30, 35, 40, 42),
    ("688019", "安集科技", "A股", "抛光液/光刻胶去除剂", "半导体材料", "上游", "半导体材料", "电子特气", 0.72, 300, 165, 2.0, 45, 7, 18, 18, 40, 28, 55, 28, 16, 30, 3.0, 35, 40, 42, 38),
    ("300054", "鼎龙股份", "A股", "CMP抛光垫/材料", "半导体材料", "上游", "半导体材料", "CMP材料", 0.68, 350, 38, 1.8, 42, 5, 14, 32, 28, 22, 38, 18, 12, 35, 2.5, 33, 38, 40, 40),
    # ---- 上游 · 光模块 ----
    ("300308", "中际旭创", "A股", "800G/1.6T光模块", "通信设备", "上游", "光模块", "800G光模块", 0.9, 1800, 200, 3.0, 35, 9, 18, 280, 90, 80, 33, 18, 25, 40, 2.8, 40, 95, 30, 30),
    ("300502", "新易盛", "A股", "高速光模块", "通信设备", "上游", "光模块", "800G光模块", 0.88, 1200, 170, 2.8, 40, 10, 20, 90, 110, 90, 42, 25, 30, 35, 3.0, 38, 100, 32, 32),
    ("300394", "天孚通信", "A股", "光器件/光引擎", "通信设备", "上游", "光模块", "光芯片", 0.85, 700, 180, 2.5, 45, 10, 22, 35, 75, 70, 52, 32, 28, 30, 3.5, 36, 90, 35, 35),
    # ---- 上游 · 服务器 ----
    ("601138", "工业富联", "A股", "AI服务器代工", "电子制造", "上游", "服务器", "AI服务器", 0.85, 4500, 23, 1.2, 20, 3, 1.2, 4700, 25, 18, 8, 4, 14, 55, 1.8, 35, 70, 45, 40),
    ("000977", "浪潮信息", "A股", "AI服务器", "计算机", "上游", "服务器", "整机代工", 0.82, 800, 55, 1.6, 30, 4, 1.5, 650, 20, 12, 11, 3, 9, 60, 1.5, 32, 60, 48, 42),
    # ---- 上游 · 液冷 ----
    ("002837", "英维克", "A股", "精密温控/液冷", "专用设备", "上游", "液冷", "冷板液冷", 0.8, 350, 33, 2.2, 40, 7, 12, 55, 35, 25, 32, 14, 15, 45, 3.2, 34, 75, 42, 38),
    ("300499", "高澜股份", "A股", "液冷解决方案", "专用设备", "上游", "液冷", "浸没式液冷", 0.72, 80, 28, 1.5, 60, 4, 8, 18, 30, 20, 28, 8, 10, 50, 2.5, 30, 60, 45, 42),
    # ---- 上游 · IDC ----
    ("300738", "奥飞数据", "A股", "IDC运营", "通信服务", "上游", "IDC", "智算中心", 0.7, 200, 22, 1.0, 50, 4, 6, 28, 30, 18, 28, 10, 12, 55, 1.5, 30, 45, 50, 44),
    ("603881", "数据港", "A股", "IDC运营", "通信服务", "上游", "IDC", "数据中心运营", 0.7, 180, 28, 0.8, 40, 3, 5, 25, 22, 15, 30, 12, 13, 50, 1.2, 31, 40, 52, 45),
    ("300442", "润泽科技", "A股", "智算中心", "通信服务", "上游", "IDC", "智算中心", 0.75, 900, 55, 1.3, 35, 5, 7, 55, 45, 35, 32, 16, 18, 48, 1.5, 33, 55, 48, 40),
    # ---- 上游 · 电源 ----
    ("300870", "欧陆通", "A股", "服务器电源", "电力设备", "上游", "电源", "服务器电源", 0.75, 150, 48, 1.8, 35, 5, 4, 40, 30, 22, 22, 9, 16, 52, 2.0, 32, 65, 45, 40),
    ("002851", "麦格米特", "A股", "电源/电控", "电力设备", "上游", "电源", "PSU", 0.7, 350, 66, 1.5, 30, 4, 3, 90, 28, 20, 25, 11, 17, 50, 2.2, 33, 60, 46, 42),
    # ---- 中游 · 大模型 ----
    ("BIDU", "百度", "美股", "文心大模型/自动驾驶", "互联网", "中游", "大模型", "基础大模型", 0.85, 3000, 105, 1.0, 12, 1.2, 3.5, 1100, 12, 10, 52, 16, 9, 40, 2.0, 20, 30, 55, 45),
    ("002230", "科大讯飞", "A股", "星火大模型", "计算机", "中游", "大模型", "行业模型", 0.88, 1200, 52, 1.6, 80, 6, 8, 200, 18, 15, 42, 8, 8, 55, 4.5, 30, 50, 50, 42),
    ("00020", "商汤", "港股", "日日新大模型", "计算机", "中游", "大模型", "多模态模型", 0.82, 500, 1.5, 0.8, 200, 2, 8, 45, 15, -10, 45, -18, -8, 45, 5.0, 25, 40, 55, 48),
    # ---- 中游 · 大模型（头部独立大模型公司）----
    # 注：智谱AI(02513.HK)、MiniMax(0100.HK) 已于 2026-01 登陆港交所，价格/市值用港股口径
    # （price 为 HKD，mcap 为亿 HKD，与腾讯/联想/商汤等港股条目一致，仅用于演示）；
    # Kimi(月之暗面)、DeepSeek 截至 2026-07 仍未上市，价格字段为 None（无实时行情），
    # 市值为样本估值（亿元人民币），仅用于方法演示，不构成任何投资/估值结论。
    ("02513", "智谱AI", "港股", "GLM大模型/智能体", "AI大模型", "中游", "大模型", "基础大模型", 0.95, 7950, 1707.9, 2.0, 200, 15, 50, 30, 45, 30, 55, -15, -8, 40, 2.0, 35, 40, 30, 88),
    ("Moonshot", "Kimi(月之暗面)", "未上市", "Kimi长文本大模型", "AI大模型", "中游", "大模型", "长文本模型", 0.92, 500, None, 1.5, 220, 2.2, 11, 22, 50, 25, 52, -18, -6, 38, 1.8, 33, 35, 28, 40),
    ("0100", "MiniMax", "港股", "多模态大模型/语音", "AI大模型", "中游", "大模型", "多模态模型", 0.90, 910, 260.6, 1.5, 250, 12, 40, 20, 40, 20, 50, -20, -10, 42, 1.9, 32, 38, 32, 82),
    ("DeepSeek", "深度求索(DeepSeek)", "未上市", "DeepSeek开源大模型", "AI大模型", "中游", "大模型", "开源模型", 0.97, 350, None, 1.8, 150, 4.0, 6, 15, 60, 40, 60, -5, 2, 35, 3.0, 30, 45, 35, 35),
    # ---- 中游 · 云平台 ----
    ("BABA", "阿里巴巴", "美股", "阿里云/通义", "互联网", "中游", "云平台", "智算云", 0.78, 18000, 95, 1.2, 18, 2.0, 3.0, 4900, 10, 12, 38, 12, 12, 35, 2.5, 22, 35, 55, 45),
    ("0700", "腾讯控股", "港股", "腾讯云/混元", "互联网", "中游", "云平台", "GPU云", 0.75, 38000, 420, 0.9, 20, 3.5, 5.5, 5200, 12, 30, 50, 28, 20, 45, 2.8, 18, 30, 52, 42),
    ("MSFT", "微软", "美股", "Azure OpenAI", "软件", "中游", "云平台", "MaaS", 0.8, 270000, 420, 1.0, 35, 12, 13, 15000, 16, 22, 70, 38, 35, 40, 3.0, 18, 35, 55, 40),
    # ---- 中游 · 数据服务 ----
    ("688787", "海天瑞声", "A股", "训练数据/标注", "计算机", "中游", "数据服务", "数据集", 0.82, 80, 95, 2.0, 120, 6, 12, 4, 30, 20, 55, 18, 10, 30, 4.0, 28, 45, 50, 48),
    ("688031", "星环科技", "A股", "大数据/向量库", "计算机", "中游", "数据服务", "向量数据库", 0.78, 90, 75, 1.5, 150, 4, 9, 12, 25, 10, 50, -5, -3, 35, 4.5, 26, 40, 52, 50),
    # ---- 中游 · AI工具链 (EDA) ----
    ("301269", "华大九天", "A股", "EDA工具", "软件", "中游", "AI工具链", "EDA", 0.85, 700, 130, 1.8, 120, 10, 25, 12, 35, 28, 90, 22, 12, 30, 6.0, 30, 40, 52, 45),
    ("688206", "概伦电子", "A股", "EDA/器件建模", "软件", "中游", "AI工具链", "EDA", 0.8, 200, 48, 1.5, 150, 6, 18, 5, 30, 22, 85, 12, 8, 32, 5.5, 28, 38, 52, 46),
    # ---- 下游 · AI办公 ----
    ("688111", "金山办公", "A股", "WPS AI", "软件", "下游", "AI办公", "办公助手", 0.82, 1500, 325, 1.2, 90, 12, 30, 50, 25, 22, 85, 30, 16, 25, 4.5, 30, 45, 50, 42),
    ("300624", "万兴科技", "A股", "创意软件/AI", "软件", "下游", "AI办公", "文档智能", 0.78, 150, 78, 1.6, 80, 6, 10, 16, 28, 20, 95, 16, 12, 30, 4.0, 28, 42, 50, 45),
    # ---- 下游 · AI金融 ----
    ("600570", "恒生电子", "A股", "金融IT/投研", "计算机", "下游", "AI金融", "智能投研", 0.75, 600, 32, 1.0, 45, 6, 8, 75, 18, 15, 72, 22, 18, 35, 4.0, 30, 38, 52, 44),
    ("300033", "同花顺", "A股", "金融数据/AI投顾", "计算机", "下游", "AI金融", "量化", 0.78, 900, 170, 1.4, 50, 8, 15, 45, 22, 18, 88, 35, 22, 30, 3.5, 32, 42, 50, 42),
    # ---- 下游 · AI医疗 ----
    ("300253", "卫宁健康", "A股", "医疗IT/AI问诊", "计算机", "下游", "AI医疗", "智能问诊", 0.72, 250, 12, 0.8, 60, 4, 6, 35, 18, 12, 45, 12, 9, 40, 3.5, 28, 35, 52, 46),
    ("688271", "联影医疗", "A股", "医学影像AI", "医疗器械", "下游", "AI医疗", "医疗影像", 0.74, 1200, 145, 1.2, 45, 5, 8, 130, 22, 18, 48, 18, 14, 35, 3.0, 30, 38, 50, 44),
    # ---- 下游 · 智能汽车 ----
    ("002920", "德赛西威", "A股", "智能驾驶域控", "汽车电子", "下游", "智能汽车", "域控", 0.78, 800, 145, 1.5, 35, 7, 4, 240, 40, 35, 22, 11, 20, 45, 2.0, 35, 55, 48, 40),
    ("603596", "伯特利", "A股", "线控/智驾底盘", "汽车电子", "下游", "智能汽车", "座舱", 0.7, 350, 58, 1.2, 30, 5, 3, 85, 30, 25, 22, 13, 18, 42, 1.8, 33, 50, 50, 42),
    ("688326", "经纬恒润", "A股", "智能驾驶解决方案", "汽车电子", "下游", "智能汽车", "车端算力", 0.72, 250, 110, 1.0, 50, 4, 4, 55, 25, 18, 24, 8, 10, 45, 2.5, 30, 45, 50, 44),
    # ---- 下游 · 机器人 ----
    ("002747", "埃斯顿", "A股", "工业机器人", "自动化", "下游", "机器人", "工业机器人", 0.7, 250, 30, 1.2, 60, 4, 4, 50, 25, 18, 33, 6, 8, 55, 2.5, 30, 45, 50, 44),
    ("601689", "拓普集团", "A股", "机器人执行器", "汽车零部件", "下游", "机器人", "执行器", 0.75, 1100, 66, 1.4, 30, 4, 3, 280, 28, 22, 22, 12, 16, 50, 2.0, 33, 55, 48, 40),
    ("688017", "绿的谐波", "A股", "谐波减速器", "自动化", "下游", "机器人", "减速器", 0.82, 300, 170, 1.6, 80, 6, 12, 12, 30, 22, 42, 15, 12, 40, 3.5, 30, 48, 50, 42),
    ("002050", "三花智控", "A股", "热管理/机器人机电", "汽车零部件", "下游", "机器人", "执行器", 0.72, 1100, 30, 1.0, 30, 4, 3, 280, 18, 15, 27, 13, 17, 48, 2.2, 32, 50, 50, 42),
    # ---- 下游 · AI终端 ----
    ("688036", "传音控股", "A股", "AI手机/端侧", "电子制造", "下游", "AI终端", "AI手机", 0.7, 1500, 130, 1.2, 20, 4, 1.5, 650, 20, 15, 22, 10, 18, 45, 1.8, 33, 50, 50, 42),
    ("002241", "歌尔股份", "A股", "AI终端代工", "电子制造", "下游", "AI终端", "AI眼镜", 0.7, 900, 27, 1.0, 35, 3, 1.2, 980, 15, 12, 12, 4, 9, 55, 1.5, 32, 45, 52, 44),
    ("0992", "联想集团", "港股", "AI PC/服务器", "电子制造", "下游", "AI终端", "AI PC", 0.72, 1500, 12, 1.0, 14, 1.5, 0.6, 3800, 18, 15, 18, 5, 12, 50, 1.2, 33, 50, 50, 42),
]

# 个别公司的画像覆盖（国产替代空间等）
OVERRIDE = {
    "NVDA": {"domestic_substitution_space": 35, "tech_barrier": 97, "overseas_restriction_sensitivity": 80},
    "AMD": {"domestic_substitution_space": 45, "tech_barrier": 90},
    "ASML": {"domestic_substitution_space": 40, "tech_barrier": 95},
    "MSFT": {"domestic_substitution_space": 50},
    "688256": {"domestic_substitution_space": 92, "tech_barrier": 84, "customer_validation": 62},
    "688012": {"domestic_substitution_space": 92, "customer_validation": 78},
    "002371": {"domestic_substitution_space": 92, "customer_validation": 80},
    "688072": {"domestic_substitution_space": 90, "customer_validation": 70},
    "688126": {"domestic_substitution_space": 90},
    "688019": {"domestic_substitution_space": 88},
    "300054": {"domestic_substitution_space": 86},
    "301269": {"domestic_substitution_space": 93, "customer_validation": 60},
    "688206": {"domestic_substitution_space": 90, "customer_validation": 55},
    # 头部大模型公司：在「大模型」环节画像基础上微调，体现各自差异化定位
    # （智谱/MiniMax 已港股上市，用港股代码作 key；Kimi/DeepSeek 未上市，沿用原 key）
    "02513": {"tech_barrier": 90, "customer_validation": 80, "attention_level": 92,
              "ai_business_ratio": 95, "overseas_restriction_sensitivity": 78},
    "Moonshot": {"tech_barrier": 86, "customer_validation": 76, "attention_level": 90,
                 "ai_business_ratio": 92, "domestic_substitution_space": 70},
    "0100": {"tech_barrier": 84, "customer_validation": 74, "attention_level": 85,
             "ai_business_ratio": 90, "downstream_capex_prosperity": 80},
    "DeepSeek": {"tech_barrier": 93, "customer_validation": 82, "attention_level": 95,
                 "ai_business_ratio": 97, "policy_support": 92, "domestic_substitution_space": 78},
}


def _jitter(ticker, salt, span=6):
    h = int(hashlib.md5((ticker + salt).encode("utf-8")).hexdigest(), 16)
    return (h % (2 * span + 1)) - span


def clamp(x, lo=0, hi=100):
    return max(lo, min(hi, x))


def _recompute_derived(m, ticker=""):
    """重算依赖「市场类 / 基本面」输入的衍生维度（在线刷新后可能变化）。

    - industry_position：随市值变化（在线刷新会更新 market_cap）；
    - financial_stability：随负债率 / ROE 变化（若未来接入基本面刷新）；
    - max_drawdown_3m：由近12月最大回撤直接派生。
    本函数对「种子构建路径」完全幂等：种子阶段 market_cap / debt_ratio / roe
    均为原始值，调用后数值与原内联实现逐字一致；在线刷新后传入已更新的
    metrics，可让 composite 的「行业地位」与 rebound 的「财务稳定性」维度反映
    最新基本面——避免「市值已刷新、但行业地位仍按种子市值计算」的评分口径不一致。
    ticker 用于保持决定性扰动（jitter）与种子一致；为空时退化为无扰动。
    """
    cap = m.get("market_cap") or 0
    m["industry_position"] = round(clamp(35 + min(50, cap / 180) + _jitter(ticker, "pos", 8)), 1)
    dr = m.get("debt_ratio") or 0
    roe = m.get("roe") or 0
    m["financial_stability"] = round(clamp(100 - dr * 0.6 + min(18, roe) + _jitter(ticker, "fs", 6), 0, 100), 1)
    dd12 = m.get("max_drawdown_12m")
    if dd12 is not None:
        m["max_drawdown_3m"] = round(dd12 * 0.55, 1)
    return m


def build_metrics(rec):
    t = rec["ticker"]
    profile = dict(PROFILE[rec["tier2"]])
    if t in OVERRIDE:
        profile.update(OVERRIDE[t])
    m = {}
    m["price"] = rec["price"]
    # 当日涨跌：仅对有真实市场价格的标的合成（在作者标注的日内方向基础上加确定性扰动，
    # 使涨跌家数呈现真实分化，避免「今日上涨/下跌」KPI 恒为全涨、热度虚高）。
    # 未上市公司（price=None，无实时行情）不合成"当日涨跌"，置为 None——
    # 否则会出现「无实时价格」却显示虚涨/虚跌、并被首页涨跌家数 KPI 计入的可追溯性瑕疵；
    # 下游 dashboard 的 up/down 用 `or 0` 兜底、前端 chg() 对 null 显示"—"，均安全。
    if rec["price"] is None:
        m["change_pct"] = None
    else:
        m["change_pct"] = round((rec["chg"] - 1.7) + _jitter(t, "chg", 3), 2)
    m["market_cap"] = rec["mcap"]
    m["ai_relevance"] = rec["ai"]
    m["pe"] = rec["pe"]
    m["pb"] = rec["pb"]
    m["ps"] = rec["ps"]
    m["revenue"] = rec["rev"]
    m["revenue_growth"] = round(rec["rg"] + _jitter(t, "rg", 3), 1)
    m["profit_growth"] = round(rec["pg"] + _jitter(t, "pg", 5), 1)
    m["gross_margin"] = rec["gm"]
    m["net_margin"] = rec["nm"]
    m["roe"] = rec["roe"]
    m["debt_ratio"] = rec["dr"]
    m["current_ratio"] = rec["cr"]
    m["rnd_ratio"] = rec["rnd"]
    m["ytd_return"] = rec["ytd"]
    m["momentum_3m"] = round(rec["mom3"] + _jitter(t, "mom3", 4), 1)
    m["valuation_percentile"] = rec["vpct"]
    # 衍生指标：max_drawdown_12m 非基础面输入，按「估值分位反推 + 近期动量修正」合成。
    # 基础项：估值分位越低，回撤往往越大（与 product 注释一致）；
    # 修正项：近3月动量越负（跌得多），近12月最大回撤通常越大——避免 rebound 策略的
    # drawdown 维与 val_pct 维完全同源（否则约 40% 权重由单一变量 valuation_percentile
    # 决定，策略区分度失真）。两项均加确定性扰动，保证可复现。
    base_dd = 15 + (80 - m["valuation_percentile"]) * 0.3
    mom_adj = (0 - m["momentum_3m"]) * 0.25  # 动量越负、回撤越大
    dd12 = round(clamp(base_dd + mom_adj + _jitter(t, "dd", 8), 2, 70), 1)
    m["max_drawdown_12m"] = dd12
    # 定性维度 + 扰动
    for k, v in profile.items():
        m[k] = round(clamp(v + _jitter(t, k, 6)), 1)
    # 衍生指标
    m["revenue_growth_delta"] = round(clamp(rec["rg"] * 0.35 + _jitter(t, "d", 6), -20, 40), 1)
    m["profit_elasticity"] = round(clamp(45 + rec["pg"] * 0.4 + _jitter(t, "pe2", 8), 0, 100), 1)
    abr = m["ai_business_ratio"]
    m["ai_business_ratio_trend"] = "改善" if abr > 35 else ("稳定" if abr > 15 else "下降")
    # 依赖「市值 / 负债率 / 回撤」的衍生维度统一在此重算：种子路径与内联旧实现
    # 逐字一致；在线刷新路径（ingestion.refresh_live 调用同名函数）传入已更新的
    # market_cap / max_drawdown_12m，使评分维度反映最新基本面（见 _recompute_derived）。
    _recompute_derived(m, t)
    return m


def synth_price_series(metrics, ticker, n=60):
    """合成近 n 个交易日的收盘价序列（离网 K线/走势图用）。

    与 metrics 自洽（可追溯）：
    - 末点 = 当前 price；price=None（未上市）返回空序列（无实时行情，不发图）；
    - 走势反映 max_drawdown_12m（12 月内有个低谷）与 momentum_3m（近 3 月动量）；
    - 加基于 ticker 的确定性扰动（_jitter），保证可复现。
    仅用于离网演示，不构成任何行情判断。
    """
    price = metrics.get("price")
    if not isinstance(price, (int, float)) or price is None or price <= 0:
        return []
    dd = float(metrics.get("max_drawdown_12m", 20) or 20)
    mom = float(metrics.get("momentum_3m", 0) or 0)
    n = max(10, int(n))
    # 12 月前起点：整体仍处上行区间，略低于当前
    start = price * (1 - dd * 0.3 / 100)
    # 中段低谷：12 月最大回撇对应的低点
    trough = price / (1 + max(dd, 1) / 100)
    # 近 3 月起点：3 月动量反推（动量为正 → 3 月前更低 → 上行）
    m3 = price / (1 + mom / 100) if (1 + mom / 100) > 0.5 else price * 0.9
    base = datetime.now()
    out = []
    for i in range(n):
        t = i / (n - 1)
        if t < 0.5:
            v = start + (trough - start) * (t / 0.5)
        elif t < 0.75:
            v = trough + (m3 - trough) * ((t - 0.5) / 0.25)
        else:
            v = m3 + (price - m3) * ((t - 0.75) / 0.25)
        # 确定性扰动（可复现），幅度约 ±2%
        v += _jitter(ticker, f"px{i}", span=2) * v / 100
        d = (base - timedelta(days=n - 1 - i)).strftime("%Y-%m-%d")
        out.append((d, round(max(v, 0.01), 2)))
    return out


def build_seed():
    """返回种子公司记录列表（含 metrics 与 scores）。"""
    updated_at = scoring.beijing_now()
    out = []
    for row in RAW:
        rec = dict(zip(FIELDS, row))
        metrics = build_metrics(rec)
        scores = scoring.score_all_strategies(metrics, updated_at, config.SOURCE_SEED)
        # 标签仅在「未排除」时授予：命中策略排除条件的公司不进入该策略推荐池，
        # 保证 strategy_tags 与「排除条件」一致（可解释 / 可追溯）。
        tags = [k for k, v in scores.items() if v["total"] >= models.TAG_THRESHOLD and not v["excluded"]]
        out.append({
            "id": rec["ticker"],
            "ticker": rec["ticker"],
            "name": rec["name"],
            "market": rec["market"],
            "main_business": rec["main"],
            "industry": rec["industry"],
            "market_cap": rec["mcap"],
            "ai_relevance": rec["ai"],
            "tier1": rec["tier1"],
            "tier2": rec["tier2"],
            "tier3": rec["tier3"],
            "strategy_tags": tags,
            "metrics": metrics,
            "scores": scores,
            "data_source": config.SOURCE_SEED,
            "strategy_version": config.STRATEGY_VERSION,
            "updated_at": updated_at,
        })
    return out
