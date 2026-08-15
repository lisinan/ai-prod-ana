"""全局配置：路径、版本、常量。本地优先（local-first）设计。"""
import os

# 项目根目录（backend 的上一级）
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "app.db")
STATIC_DIR = os.path.join(BASE_DIR, "backend", "static")

# 策略版本号：任何推荐结论都带版本，保证可追溯
STRATEGY_VERSION = "v1.0"

# 推荐等级阈值（综合得分 0-100）：单一事实来源在 models.LEVEL_THRESHOLDS。
# 这里仅做「导出镜像」供接口 / 文档 / 前端动态读取，避免任何一处再硬编码。
# 原 config.LEVEL_STRONG/WATCH/OBSERVE/CAUTION 仅作注释、与实际阈值脱节，
# 已被移除并收敛到 models.LEVEL_THRESHOLDS（见 models.level_from_score）。
from . import models  # 延迟 / 轻量导入：models 无循环依赖
LEVELS = list(models.LEVELS)
LEVEL_THRESHOLDS = list(models.LEVEL_THRESHOLDS)

# 数据来源标签（用于可追溯展示）
SOURCE_SEED = "内置种子数据集"
SOURCE_YFINANCE = "yfinance"
SOURCE_TUSHARE = "tushare"
SOURCE_AKSHARE = "akshare"

# 数据源优先级回退链（按市场 → 数据源优先级，单一事实来源）。
# refresh_live 据此为每个标的挑选「第一个实际可用」的来源；来源不可用（未安装 /
# 无 token）自动向后回退，全部不可用则离线优雅失败（保留种子缓存）。
# - A股：tushare（需 token，行情+估值+基本面最完整）→ akshare（免费免 token，行情+估值/市值）
#        → yfinance（A股 覆盖差、易限流，仅作兜底）；
# - 美股/港股：yfinance（行情 + info 基本面）；
# - 未上市：无实时行情，不参与在线刷新（refresh_live 直接 skip）。
SOURCE_PRIORITY = {
    "A股": (SOURCE_TUSHARE, SOURCE_AKSHARE, SOURCE_YFINANCE),
    "美股": (SOURCE_YFINANCE,),
    "港股": (SOURCE_YFINANCE,),
    "未上市": (),
}

# 权重内容指纹（可追溯增强）：由 5 大策略的权重表确定性派生。
# 任何权重调整都会使该哈希变化，自动反映到 meta/strategies 接口，
# 无需手工维护版本号即可在「权重变更」时触发可追溯性更新
# （与 STRATEGY_VERSION 人类可读版本互补：版本看人话，指纹看内容）。
def _derive_weights_hash():
    import hashlib
    import json
    from . import models  # 延迟导入：models 无内部依赖，彻底避免循环导入

    payload = {k: models.STRATEGIES[k]["weights"] for k in models.STRATEGY_KEYS}
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:10]


STRATEGY_WEIGHTS_HASH = _derive_weights_hash()

os.makedirs(DATA_DIR, exist_ok=True)
