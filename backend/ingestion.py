"""数据接入层：本地 SQLite 缓存 + 可选在线刷新。

- 首次运行自动用内置种子库填充（保证离网可用）；
- 在线时可用 /api/refresh 拉取真实行情与基本面并覆盖缓存：
    * A股  → tushare（daily 日线行情 + daily_basic 估值/市值 + fina_indicator 基本面），
      token 取自环境变量 TUSHARE_TOKEN 或项目根目录 .env（热读取，无需重启）；
      未配置则回退 yfinance 行情路径；
    * 美股/港股 → yfinance（history 行情 + info 基本面，带限流重试与提前中止守卫）；
- 任何失败都优雅回退到已有缓存，保证「离网后可查看」。
"""
import json
import math
import os
import importlib
import time
from datetime import datetime, timedelta
from . import db, config, scoring, seed_data, common, models

# 近似汇率：外币 → 人民币（仅用于在线刷新时把市值换算为与种子库一致的「亿元人民币」）
FX_USD_CNY = 7.2
FX_HKD_CNY = 0.92  # 港股 yfinance 返回 HKD，需换算为人民币

# refresh_live 的 yf/ts_pro 默认值哨兵：
#  - 省略 yf（= _UNSET）→ 惰性导入 yfinance（在线刷新，未安装则离线回退）；
#  - 显式传入 yf=None   → 强制离线分支（即使 yfinance 已安装，也不会再尝试导入/联网）。
# ts_pro 同理：省略 → 按 TUSHARE_TOKEN 惰性初始化 tushare；显式 None → 禁用 tushare
# （A股 回退 yfinance 行情路径，与旧行为一致）。
# 区分二义性：原实现对「省略」与「显式传 None」不加区分，二者都被当作惰性导入，
# 导致传入 yf=None 的本意（强制离线 / 测试桩）在 yfinance 已安装时失效——
# 测试会误触发真实网络 I/O（慢且脆弱），离线守卫反而未被真正覆盖。
_UNSET = object()


def convert_market_cap(mc, market):
    """把 yfinance 返回的原生币种市值换算为「亿元人民币」（与种子库口径一致）。

    - 美股：USD，× FX_USD_CNY；
    - 港股：HKD，× FX_HKD_CNY；
    - A股等：yfinance 本身以人民币计价，直接 /1e8。
    yfinance 市值单位为「原生币种元」，/1e8 得「亿（原生币种）」，再乘汇率得「亿元人民币」。
    返回 None 表示无法换算（非数值 / None）。
    """
    try:
        mc = float(mc)
    except (TypeError, ValueError):
        return None
    if market == "美股":
        return round(mc * FX_USD_CNY / 1e8, 1)
    if market == "港股":
        return round(mc * FX_HKD_CNY / 1e8, 1)
    # A股等人民币计价市场
    return round(mc / 1e8, 1)


def beijing_now():
    return common.beijing_now()


def init_if_empty(conn):
    if db.count_companies(conn) == 0:
        rebuild_from_seed(conn)
        return True
    return False


def rebuild_from_seed(conn):
    """用内置种子库重建（离线安全）。

    先清空 companies + 价格历史 + 评分历史三表再插入，保证「重置」是完整重建而非叠加——
    否则种子库调整（如公司 id/ticker 变更、移除条目）会在表中留下孤儿旧行，导致公司数
    虚高、排名出现重复/失效标的；同时清空 history 表避免孤儿价格/评分序列指向已不存在的公司。
    （watchlist 是用户数据，reset 不清空——关注的「公司本身」仍在，仅行情回到种子值。）
    重建时为每家公司写入合成价格序列 + 评分初始快照，保证离网即可查 K线与评分趋势起点。
    """
    conn.execute("DELETE FROM companies")
    db.clear_price_history(conn)
    db.clear_score_history(conn)
    seed = seed_data.build_seed()
    for rec in seed:
        _upsert(conn, rec)
        db.save_price_history(conn, rec["id"],
                              seed_data.synth_price_series(rec["metrics"], rec["ticker"]))
        db.append_score_history(conn, rec["id"], rec["scores"], rec["updated_at"], rec["data_source"])
    conn.commit()


def _upsert(conn, rec):
    db.upsert_company(conn, {
        "id": rec["id"],
        "ticker": rec["ticker"],
        "name": rec["name"],
        "market": rec["market"],
        "main_business": rec["main_business"],
        "industry": rec["industry"],
        "market_cap": rec["market_cap"],
        "ai_relevance": rec["ai_relevance"],
        "tier1": rec["tier1"],
        "tier2": rec["tier2"],
        "tier3": rec["tier3"],
        "strategy_tags": json.dumps(rec.get("strategy_tags", []), ensure_ascii=False),
        "metrics_json": json.dumps(rec["metrics"], ensure_ascii=False),
        "scores_json": json.dumps(rec["scores"], ensure_ascii=False),
        "data_source": rec["data_source"],
        "strategy_version": rec["strategy_version"],
        "updated_at": rec["updated_at"],
    })


def _yf_symbol(ticker, market):
    if market == "美股":
        return ticker
    if market == "港股":
        return f"{ticker}.HK"
    if market == "A股":
        return f"{ticker}.SS" if ticker.startswith("6") else f"{ticker}.SZ"
    return ticker


def _merge_market_metrics(metrics, price, prev_close, hist_close):
    """用在线行情更新 metrics 中的市场类指标，并重算衍生分位/动量。

    market_cap 由调用方按市场用统一汇率换算后直接写入，这里只处理
    价格 / 涨跌 / 动量 / 估值分位 / 回撤等可由收盘价序列派生的量。
    """
    if price is not None:
        metrics["price"] = price
        if prev_close:
            metrics["change_pct"] = round((price - prev_close) / prev_close * 100, 2)
    if hist_close and len(hist_close) >= 2:
        # 近3月动量：用最近 ~63 交易日
        window = hist_close[-63:] if len(hist_close) >= 63 else hist_close
        first, last = window[0], window[-1]
        metrics["momentum_3m"] = round((last - first) / first * 100, 1)
        # 估值历史分位（用收盘价相对近1年位置近似）
        lo, hi = min(hist_close), max(hist_close)
        if hi > lo:
            metrics["valuation_percentile"] = round((last - lo) / (hi - lo) * 100, 1)
        # 近12月最大回撤
        peak = max(hist_close)
        metrics["max_drawdown_12m"] = round((peak - last) / peak * 100, 1)
        metrics["max_drawdown_3m"] = round(metrics["max_drawdown_12m"] * 0.55, 1)


def _fallback_date_pairs(close_list):
    """桩 / 无日期序列兜底：从今天往前推生成 (YYYY-MM-DD, close)。

    真实 yfinance 的 history 带 DatetimeIndex；测试桩（_FakeHist）可能无 index
    或只返回纯价格序列。此处用日历日倒推生成日期，足够画走势图/K线（仅演示用途）。
    """
    days = len(close_list)
    base = datetime.now()
    return [((base - timedelta(days=days - 1 - i)).strftime("%Y-%m-%d"), c)
            for i, c in enumerate(close_list)]


# ---------------------------------------------------------------------------
# 基本面在线刷新（行情之外的估值 / 财务 / 成长指标）
#
# 设计原则（与行情刷新一致）：
# - 「取不到 / 非法值 → 保留种子值」：_put 逐字段守卫，任何脏数据都不会覆盖缓存；
# - 基本面刷新失败不影响行情刷新的 updated/failed 计数（二者独立记账）；
# - 边界校验（如 PE 必须为正）防止「亏损公司 PE 为负被 invn 映射成满分」之类错判。
# ---------------------------------------------------------------------------
def _put(metrics, key, val, lo=None, hi=None, nd=1):
    """合法数值才覆盖 metrics[key]：非数值 / NaN / inf / 越界一律跳过，返回是否写入。"""
    try:
        v = float(val)
    except (TypeError, ValueError):
        return False
    if math.isnan(v) or math.isinf(v):
        return False
    if lo is not None and v < lo:
        return False
    if hi is not None and v > hi:
        return False
    metrics[key] = round(v, nd)
    return True


def _load_tushare_token(path=None):
    """读取 tushare token（优先级：环境变量 > 项目根目录 .env 文件）。

    .env 格式为 `TUSHARE_TOKEN=xxx` 一行（该文件已被 .gitignore，不会入库），
    解决「服务启动时忘记 export 环境变量 → A股 静默回退 yfinance 被限流」的问题；
    每次刷新即时读取，写入 .env 后无需重启服务即可生效。
    """
    token = os.environ.get("TUSHARE_TOKEN")
    if token:
        return token.strip()
    env_path = path or os.path.join(config.BASE_DIR, ".env")
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("TUSHARE_TOKEN="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    except Exception:
        pass
    return None


def _init_tushare():
    """惰性初始化 tushare pro 客户端：token 来自环境变量或 .env（见 _load_tushare_token）。
    未安装 tushare / 无 token / 初始化失败均返回 None（A股 回退 yfinance 行情路径）。"""
    token = _load_tushare_token()
    if not token:
        return None
    try:
        ts = importlib.import_module("tushare")
        ts.set_token(token)
        return ts.pro_api()
    except Exception:
        return None


# 轻微限速：3 个接口 × 约 40 家 A股，避免触发 tushare 频控（测试中可置 0）
_TS_SLEEP = 0.2

# yfinance 路径限流韧性（Yahoo 对高频请求返回 YFRateLimitError）：
#  - _YF_SLEEP：每个标的之间的间隔，降低触发限流的概率；
#  - _YF_RL_WAIT：命中限流后等待再重试一次（每个标的最多重试 1 次）；
#  - _YF_RL_ABORT：连续限流达到该次数即提前中止本次刷新（剩余标的保留缓存，
#    避免在全局限流时空耗数分钟并刷出几十条相同错误）。
# 测试中均可置 0 / 调小。
_YF_SLEEP = 1.0
_YF_RL_WAIT = 15.0
_YF_RL_ABORT = 5


def _ts_code(ticker):
    """A股 ticker → tushare ts_code（6 开头为上交所，其余深交所）。"""
    return f"{ticker}.SH" if ticker.startswith("6") else f"{ticker}.SZ"


def _ts_daily_closes(pro, ticker, days=400):
    """tushare daily：取近约 1 年收盘价（升序，附交易日）。

    返回 [(date, close), ...]（date 为 YYYY-MM-DD），供价格/涨跌/动量/分位/回撤派生，
    并持久化到 price_history 供个股 K线。无数据返回 None。
    """
    end = datetime.now().strftime("%Y%m%d")
    start = (datetime.now() - timedelta(days=days)).strftime("%Y%m%d")
    df = pro.daily(ts_code=_ts_code(ticker), start_date=start, end_date=end)
    if df is None or df.empty:
        return None
    df = df.sort_values("trade_date")
    dates = [str(d) for d in df["trade_date"].tolist()]
    closes = [float(x) for x in df["close"].tolist()]
    out = []
    for d, c in zip(dates, closes):
        d = f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else d  # YYYYMMDD → YYYY-MM-DD
        out.append((d, c))
    return out or None


def _ts_daily_basic(pro, ticker, metrics):
    """tushare daily_basic：PE(TTM)/PB/PS(TTM) 与总市值（万元→亿元人民币）。

    返回是否有有效市值写入（供 fetched_cap 判定）。total_mv 单位万元，/1e4 得亿元。
    """
    df = pro.daily_basic(ts_code=_ts_code(ticker), limit=1,
                         fields="trade_date,pe_ttm,pb,ps_ttm,total_mv")
    if df is None or df.empty:
        return False
    row = df.iloc[0]
    _put(metrics, "pe", row.get("pe_ttm"), lo=0.5, hi=2000)
    _put(metrics, "pb", row.get("pb"), lo=0.05, hi=300)
    _put(metrics, "ps", row.get("ps_ttm"), lo=0.05, hi=500)
    mv = row.get("total_mv")
    try:
        cap = float(mv) / 1e4
    except (TypeError, ValueError):
        cap = 0
    if cap > 0:
        metrics["market_cap"] = round(cap, 1)
        return True
    return False


# fina_indicator 字段 → metrics 键（含合法区间，防脏数据）
_TS_FINA_MAP = (
    ("roe", "roe", -100, 100),
    ("gross_margin", "grossprofit_margin", -100, 100),
    ("net_margin", "netprofit_margin", -100, 100),
    ("debt_ratio", "debt_to_assets", 0, 100),
    ("current_ratio", "current_ratio", 0, 50),
    ("revenue_growth", "or_yoy", -100, 500),
    ("profit_growth", "netprofit_yoy", -100, 1000),
)


def _ts_fina_indicator(pro, ticker, metrics):
    """tushare fina_indicator：最新一期 ROE / 毛利率 / 净利率 / 资产负债率 / 流动比率 /
    营收增速 / 利润增速。返回是否有任一字段更新（供 fund_updated 计数）。"""
    df = pro.fina_indicator(ts_code=_ts_code(ticker), limit=1,
                            fields="end_date,roe,grossprofit_margin,netprofit_margin,"
                                   "debt_to_assets,current_ratio,or_yoy,netprofit_yoy")
    if df is None or df.empty:
        return False
    row = df.iloc[0]
    changed = False
    for key, col, lo, hi in _TS_FINA_MAP:
        changed |= _put(metrics, key, row.get(col), lo=lo, hi=hi)
    return changed


# yfinance info 字段 → metrics 键（比率为 0-1 小数，×100 转百分比）
_YF_INFO_RATIO_MAP = (
    ("gross_margin", "grossMargins", -100, 100),
    ("net_margin", "profitMargins", -100, 100),
    ("roe", "returnOnEquity", -100, 100),
    ("revenue_growth", "revenueGrowth", -100, 500),
    ("profit_growth", "earningsGrowth", -100, 1000),
)


def _yf_fundamentals(tk, market, metrics):
    """yfinance info：PE/PB/PS、毛利率/净利率/ROE、营收/利润增速、流动比率、总营收。

    仅用于美股/港股（A股 基本面由 tushare 负责）。info 访问可能抛异常或返回非 dict，
    任一字段缺失/非法即跳过（保留种子值）。返回是否有任一字段更新。
    """
    try:
        info = tk.info
    except Exception:
        return False
    if not isinstance(info, dict):
        return False
    changed = False
    changed |= _put(metrics, "pe", info.get("trailingPE"), lo=0.5, hi=2000)
    changed |= _put(metrics, "pb", info.get("priceToBook"), lo=0.05, hi=300)
    changed |= _put(metrics, "ps", info.get("priceToSalesTrailing12Months"), lo=0.05, hi=500)
    for key, src, lo, hi in _YF_INFO_RATIO_MAP:
        v = info.get(src)
        changed |= _put(metrics, key, v * 100 if isinstance(v, (int, float)) else None,
                        lo=lo, hi=hi)
    changed |= _put(metrics, "current_ratio", info.get("currentRatio"), lo=0, hi=50, nd=2)
    # 总营收：原生币种元 → 亿元人民币（与种子库口径一致）
    rev = info.get("totalRevenue")
    if isinstance(rev, (int, float)) and rev > 0:
        fx = FX_USD_CNY if market == "美股" else FX_HKD_CNY if market == "港股" else 1.0
        metrics["revenue"] = round(rev * fx / 1e8, 1)
        changed = True
    return changed


def refresh_live(conn, limit=None, timeout=12, yf=_UNSET, ts_pro=_UNSET):
    """在线刷新行情 + 基本面关键数据。返回操作摘要。失败项保留原缓存。

    数据源路由：
      - A股（ts_pro 可用）→ tushare：daily 行情 + daily_basic 估值/市值 + fina_indicator 基本面；
      - A股（ts_pro 不可用）→ yfinance 行情（旧路径，基本面保持种子值）；
      - 美股/港股 → yfinance：history 行情 + info 基本面。

    yf/ts_pro 注入约定（区分「省略」与「显式 None」，避免离线守卫被绕过）：
      - 省略（= _UNSET）：惰性初始化（yfinance 导入 / TUSHARE_TOKEN 初始化 tushare）；
      - 显式 None：强制禁用对应数据源（离线 / 测试桩场景），不尝试导入或联网；
      - 显式传入桩/真实客户端：用其执行刷新。
    离网安全：任何网络失败都保留原缓存，保证「离网后可查看」。
    """
    if yf is _UNSET:
        try:
            yf = importlib.import_module("yfinance")
        except Exception:
            yf = None
    if ts_pro is _UNSET:
        ts_pro = _init_tushare()
    rows = db.load_all(conn)
    if limit:
        # 「前 N 家」语义修正：原实现按 ticker 字母序切片，刷新的是任意字母序公司，
        # 与用户预期的「最相关标的优先刷新」不符。改为按综合评分(composite 总分)降序
        # 取前 N，使 limit 真正作用于「最值得跟踪的 N 家」；评分缺失时兜底 -1 排末尾。
        def _comp_total(r):
            try:
                return json.loads(r["scores_json"])["composite"]["total"]
            except Exception:
                return -1
        rows = sorted(rows, key=_comp_total, reverse=True)[:limit]
    updated, failed, skipped, fund_updated = 0, 0, 0, 0
    errors = []
    rl_streak = 0  # 连续 Yahoo 限流计数（成功即清零）
    for idx, r in enumerate(rows):
        ticker = r["ticker"]
        market = r["market"]
        # 非交易标的（未上市公司）无法取得实时行情，直接跳过刷新：
        # 既不浪费网络 I/O，也不把它们计入「失败 / 错误」，避免自动更新摘要被
        # 预期内的「无法刷新」误导（见 README：Kimi/DeepSeek 截至样本时点未上市、
        # price=null，本就无实时行情）。其种子缓存与 data_source 等可追溯字段原样保留。
        # 此前实现会对未上市公司盲目发起 yfinance 请求并把它记为「失败」，
        # 使 /api/update/status 的 last_summary 充斥无意义的错误、掩盖真实问题。
        if market == "未上市":
            skipped += 1
            continue
        metrics = json.loads(r["metrics_json"])
        new_source = r["data_source"]
        yf_path = not (market == "A股" and ts_pro is not None)
        ok = False
        retried = False
        price_pairs = []  # 收集 (date, close) 用于 price_history（K线），离线/失败时留空
        while True:
            try:
                if not yf_path:
                    # ---- tushare 路径（A股）：行情 + 估值/市值 + 基本面 ----
                    pairs = _ts_daily_closes(ts_pro, ticker)
                    closes = [c for _, c in pairs] if pairs else None
                    fetched_price = False
                    if closes:
                        price = closes[-1]
                        prev_close = closes[-2] if len(closes) >= 2 else price
                        _merge_market_metrics(metrics, price, prev_close, closes)
                        fetched_price = True
                        price_pairs = pairs  # 收集用于 price_history（K线）
                    fetched_cap = _ts_daily_basic(ts_pro, ticker, metrics)
                    if _ts_fina_indicator(ts_pro, ticker, metrics):
                        fund_updated += 1
                    # 轻微限速：3 个接口 × 约 40 家 A股，避免触发 tushare 频控
                    time.sleep(_TS_SLEEP)
                    if not (fetched_price or fetched_cap):
                        failed += 1
                        errors.append(f"{ticker}: 未获取到有效行情数据")
                    else:
                        new_source = f"{config.SOURCE_TUSHARE}({_ts_code(ticker)})"
                        updated += 1
                        ok = True
                else:
                    # ---- yfinance 路径（美股/港股；无 tushare 时的 A股 回退）----
                    if yf is None:
                        raise RuntimeError("yfinance 未安装")
                    sym = _yf_symbol(ticker, market)
                    tk = yf.Ticker(sym)
                    # 行情历史（近1年，用于动量/分位/回撤 + price_history K线）
                    fetched_price = False
                    hist = tk.history(period="1y", timeout=timeout)
                    price = prev_close = None
                    if hist is not None and not hist.empty:
                        close = [float(x) for x in hist["Close"].dropna().tolist()]
                        if close:
                            price = close[-1]
                            prev_close = close[-2] if len(close) >= 2 else price
                            _merge_market_metrics(metrics, price, prev_close, close)
                            fetched_price = True
                            # 收集 (date, close) 用于 price_history：真实 yfinance 带
                            # DatetimeIndex；测试桩可能无 index，用从今日倒推的日历日兜底。
                            try:
                                dates = [d.strftime("%Y-%m-%d") for d in hist.index]
                            except Exception:
                                dates = None
                            if dates and len(dates) == len(close):
                                price_pairs = list(zip(dates, close))
                            else:
                                price_pairs = _fallback_date_pairs(close)
                    # 市值（尽量取）；yfinance 按股票原生币种返回，统一换算为亿元人民币
                    fetched_cap = False
                    try:
                        info = tk.fast_info
                        mc = getattr(info, "market_cap", None)
                        if mc:
                            conv = convert_market_cap(mc, market)
                            # 仅当换算结果为正时才覆盖：极小市值（< ~5千万元）四舍五入会得
                            # 0.0 亿元，若直接写入会销毁种子库中的有效市值，造成「越刷新越空」。
                            # conv>0 守卫确保零值/负值不回写，离网原缓存市值得以保留。
                            if conv is not None and conv > 0:
                                metrics["market_cap"] = conv
                                fetched_cap = True
                    except Exception:
                        pass
                    # 基本面（美股/港股）：PE/PB/PS、盈利、成长等；失败不影响行情记账
                    if market in ("美股", "港股") and _yf_fundamentals(tk, market, metrics):
                        fund_updated += 1
                    # 既无价格序列、又无有效市值：视为「未刷新成功」，保留原缓存
                    # （含原 data_source 与 updated_at），不污染可追溯字段，计入失败项。
                    # 此前实现会把此类空数据行错误地标记为「来自 yfinance 并已更新」，
                    # 破坏「失败保留原缓存」契约与 data_source 可追溯性。
                    if not (fetched_price or fetched_cap):
                        failed += 1
                        errors.append(f"{ticker}: 未获取到有效行情数据")
                    else:
                        new_source = f"{config.SOURCE_YFINANCE}({sym})"
                        updated += 1
                        ok = True
                rl_streak = 0
                break
            except Exception as e:
                # Yahoo 限流（YFRateLimitError）：等待后重试一次；仍限流则计失败并
                # 累计连续限流数，达到 _YF_RL_ABORT 提前中止整轮刷新（见下方守卫）。
                rate_limited = "RateLimit" in type(e).__name__
                if rate_limited and yf_path and not retried:
                    retried = True
                    time.sleep(_YF_RL_WAIT)
                    continue
                failed += 1
                errors.append(f"{ticker}: {type(e).__name__}: {e}")
                rl_streak = rl_streak + 1 if rate_limited else 0
                break
        if yf_path:
            time.sleep(_YF_SLEEP)  # 标的间限速，降低 Yahoo 限流概率
        if rl_streak >= _YF_RL_ABORT:
            errors.append(
                f"Yahoo 连续限流 {rl_streak} 次，提前中止本次刷新："
                f"剩余 {len(rows) - idx - 1} 家未尝试（原缓存完整保留）；"
                f"A股 建议配置 TUSHARE_TOKEN（环境变量或项目根目录 .env）走 tushare 数据源"
            )
            break
        if not ok:
            continue
        # 重算评分并落库（仅对成功拉取到行情的公司）
        # 刷新后重算依赖「市值 / 负债率 / 回撤」的衍生维度，使 composite 的
        # 「行业地位」与 rebound 的「财务稳定性 / 回撤」反映最新基本面，避免
        # 「市值已刷新、评分维度仍按种子值计算」的口径不一致（见 seed_data._recompute_derived）。
        seed_data._recompute_derived(metrics, ticker)
        scores = scoring.score_all_strategies(metrics, beijing_now(), new_source)
        # 标签仅在「未排除」时授予（与种子逻辑一致）
        tags = [k for k, v in scores.items() if v["total"] >= models.TAG_THRESHOLD and not v["excluded"]]
        _upsert(conn, {
            "id": r["id"], "ticker": ticker, "name": r["name"], "market": market,
            "main_business": r["main_business"], "industry": r["industry"],
            "market_cap": metrics.get("market_cap", r["market_cap"]),
            "ai_relevance": r["ai_relevance"], "tier1": r["tier1"], "tier2": r["tier2"],
            "tier3": r["tier3"], "strategy_tags": tags,
            "metrics": metrics, "scores": scores,
            "data_source": new_source, "strategy_version": config.STRATEGY_VERSION,
            "updated_at": beijing_now(),
        })
        # 价格序列落库（个股 K线/走势图）：仅有收盘价序列时写；未上市/失败无序列则跳过，
        # 保持「无实时行情不发图」与 price=null 一致。
        if price_pairs:
            db.save_price_history(conn, r["id"], price_pairs)
        # 评分历史追加快照（趋势线）：本次刷新即一个新时点，重算后的 scores 全量留存。
        db.append_score_history(conn, r["id"], scores, beijing_now(), new_source)
    conn.commit()
    return {"updated": updated, "failed": failed, "skipped": skipped,
            "fund_updated": fund_updated, "errors": errors[:10],
            "note": "未更新项为保留的原缓存（离线安全）；未上市公司（无实时行情）计入 skipped；"
                    "fund_updated 为基本面（估值/财务/成长）成功更新的公司数"}


def reset_to_seed(conn):
    rebuild_from_seed(conn)
    return db.count_companies(conn)
