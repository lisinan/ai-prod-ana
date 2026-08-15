# AI 产业链投研系统

聚焦 **AI 产业链** 的本地优先（local-first）投研工作台：产业链图谱、公司研究、多策略分类推荐、评分分析、多股对比、风险提示与可视化。

> 设计原则：聚焦主题 · 逻辑优先 · 可解释（每个评分可拆解）· 数据可追溯（每个结论可回溯到指标/规则）· **网络取数、离网可看**。

> 默认地址 http://127.0.0.1:8000 （可用环境变量 `PORT` 修改；`start.sh` 与 `run.py` 默认一致为 8000）。

---

## 一、特性

- **本地优先 / 离线可查**：所有关键数据缓存在本地 SQLite（`data/app.db`）。联网时可一键刷新真实行情；断网后仍可正常查看已缓存的全部内容。
- **6 大页面**：首页 Dashboard、产业链图谱、分类推荐中心、个股研究、多股对比、策略说明，外加「数据中心」。
- **5 大策略推荐**（权重严格来自产品方案）：综合评分 / 潜力挖掘 / 卡脖子受益 / 扩产利好 / 超跌修复。每条推荐含：总分、分项得分、排名、推荐等级（强关注·关注·观察·谨慎）、推荐理由、主要证据、风险提示、数据来源、更新时间、策略版本号。
- **可解释 / 可追溯**：推荐理由由规则基于真实指标生成（非黑盒），证据直接列出支撑指标数值。
- **数据更新激活（自动刷新）**：在「数据中心」可一键**激活/暂停**自动更新，设定刷新间隔（1/3/6/12/24 小时），系统按间隔在后台自动拉取在线行情；状态（激活中 / 运行中 / 下次更新倒计时 / 上次结果与时间）持久化展示。默认关闭，需显式激活；网络失败自动保留原缓存（离网安全）。
- **轻量栈**：后端 FastAPI + SQLite，前端静态 SPA（ECharts 已本地化，**无需 Node 构建**），在 MacBook 上高效便捷。

## 二、快速开始（conda env: pandaquant）

```bash
# 1. 进入项目目录
cd /path/to/AI\ 产业链投研工作台

# 2. 激活 pandaquant 环境并安装依赖（仅需 FastAPI + uvicorn）
conda activate pandaquant
pip install fastapi "uvicorn[standard]"

# 3. 启动（首次启动自动用内置种子库初始化缓存）
PORT=8000 python run.py

# 4. 浏览器打开
open http://127.0.0.1:8000
```

### 后端自测（pandaquant）

```bash
# 校验评分引擎 / 权重一致性 / 种子构建 / DB 往返 / 自动更新守卫（使用临时库，不污染缓存）
python -m backend.selftest
```

### 正式 pytest 测试套件（pandaquant）

```bash
# 评分引擎 / 数据接入(含港股市值换算、tushare/yfinance 基本面刷新) / API 冒烟（隔离临时库，不污染 data/app.db）
python -m pytest backend/tests -q
```

可选（在线刷新真实行情与基本面）。数据源按优先级自动回退（单一事实来源 `backend/config.py::SOURCE_PRIORITY`）：
- **A股**：`tushare`（需 token，行情+估值+基本面最完整）→ **`akshare`**（免费免 token，行情+估值/市值，基本面保留种子值）→ `yfinance`（覆盖差，仅兜底）：
  - tushare token（二选一，环境变量优先）：环境变量 `TUSHARE_TOKEN`；或在项目根目录新建 `.env` 文件写入 `TUSHARE_TOKEN=你的token`（已被 .gitignore，**刷新时热读取，无需重启服务**）；
  - `pip install akshare` 即可获得**免费、免 token** 的 A股 实时行情与估值/市值（**推荐**，无需注册任何 token）；
- **美股/港股**：`pip install yfinance`（行情 + info 基本面；带标的间限速、限流等待重试一次、连续限流 5 次提前中止的韧性守卫）；
- 均未安装 / 未配置时自动离线回退：保留内置种子缓存，刷新摘要计入失败项但不破坏缓存（离网安全）。
- 可用性总览：`GET /api/health` 返回 `data_sources`（tushare/akshare/yfinance 是否就绪），一眼判断当前在线刷新会走哪些来源。

## 三、目录结构

```
AI 产业链投研工作台/
├── ai_prod_chain.md            # 产品方案（需求来源）
├── run.py                      # 启动入口
├── requirements.txt
├── backend/
│   ├── config.py               # 路径/版本/常量
│   ├── db.py                   # SQLite 数据层（本地缓存）
│   ├── models.py               # 产业链分类体系 + 5 大策略定义（权重）
│   ├── scoring.py              # 评分引擎（可解释/可追溯）
│   ├── seed_data.py            # 内置 AI 产业链公司库（离网可用）
│   ├── ingestion.py            # 数据接入：种子 + 在线刷新（A股→tushare 行情/估值/基本面；美/港股→yfinance）
│   ├── api.py                  # FastAPI 接口 + 静态前端托管
│   ├── selftest.py             # 后端自测（权重一致性/种子/DB/守卫），python -m backend.selftest
│   ├── tests/                  # 正式 pytest 套件（评分/数据接入/API 冒烟），python -m pytest backend/tests
│   └── static/                 # 前端 SPA（index.html / app.js / styles.css / echarts.min.js）
└── data/
    └── app.db                  # 本地缓存数据库（自动生成）
```

## 四、页面与接口

| 页面 | 路由 | 说明 |
|---|---|---|
| 首页 Dashboard | `#/dashboard` | 概览卡片、产业链热度、策略入口、最新信号、风险高亮 |
| 产业链图谱 | `#/chain` | 上中下游层级树 + 关系图，点节点看代表公司 |
| 推荐榜单 | `#/recommendations?strategy=composite` | 5 策略 Tab、按市场/一级环节/二级环节筛选、等级过滤、仅看未排除、分项得分、理由、风险 |
| 个股研究 | `#/stock/<id>` | 摘要、结论、产业链位置、行情/财务/估值、策略明细、来源 |
| 多股对比 | `#/compare?ids=NVDA,MSFT` | 表格 + 雷达图 + 维度柱状图 |
| 策略说明 | `#/strategy` | 策略定义/权重/排除条件/风险 |
| 数据中心 | `#/data` | 数据来源、更新时间、版本；在线刷新 / 重置 |

主要 REST 接口：`/api/health` `/api/meta` `/api/companies` `/api/companies/{id}` `/api/chain/tree` `/api/recommendations/{strategy}`（支持 `market` / `tier1` / `tier2` / `tier3` / `excluded` / `limit` / `level` 过滤；`tier3` 为三级标签（如 GPU/ASIC/光芯片），可下钻到具体子环节，与 `/api/companies` 同源；`level` 与 `/api/companies` 同源，取该策略推荐等级（强关注·关注·观察·谨慎），裁剪后重新连续编号；排除过滤为对称语义——`excluded=0`（或 `false`/`no`）返回「仅未排除项」，`excluded=1`（或 `true`/`yes`）返回「仅被排除项」，二者配合 `limit=N` 均返回「前 N 条」且排名连续；`sort_by=<维度>` + `order=asc|desc` 可按分项维度排序，便于在策略榜内做横向分析，如「综合评分榜内按估值维度降序找相对低估（估值合理性最高）标的」，缺省按总分降序）`/api/compare?ids=`（入参健壮性：空 id 或全为无效 id 时返回 `400` 并附带 `unknown_ids` 清单，前端友好提示而非空白图表；部分无效 id 仅对比有效项）`/api/strategies` `/api/dashboard`，以及数据更新相关 `POST /api/refresh`、`POST /api/reset`、`GET /api/update/status`、`POST /api/update/activate`、`POST /api/update/now`。

- `/api/companies` 额外支持 `sort`：`market_cap` / `name` / `market` / `level` / `ai_relevance` / `consensus`（按「被多少策略共同推荐」降序，即多策略共识度）；并支持 `tier1` / `tier2` / `tier3` 环节过滤（`tier3` 为三级标签，可下钻到具体子环节）。
- `/api/meta` 返回 `consensus_distribution`：各「被 N 个策略推荐」的公司数分布（N=0..5），用于观察跨策略共识强度；另返回 `consensus_max`（实际最大共识度）与 `levels` / `level_thresholds`（等级文案与阈值，单一事实来源来自 `models.LEVEL_THRESHOLDS`，前端图例与高亮动态读取，避免硬编码漂移）。
- 推荐等级阈值（强关注 ≥80 / 关注 ≥65 / 观察 ≥50 / 谨慎 <50）的**单一事实来源**为 `backend/models.py` 的 `LEVEL_THRESHOLDS`；`backend/config.py` 仅做导出镜像，`backend/api.py::level_from_score` 与前端晒图共用，改一处即全链路同步。
- `/api/meta` 与 `/api/strategies` 额外返回 `strategy_weights_hash`：由 5 大策略权重表确定性派生的内容指纹（10 位 hex）。权重任一调整都会使指纹变化，自动反映到接口，无需手工维护版本号即可在「权重变更」时触发可追溯性更新（与 `STRATEGY_VERSION` 人类可读版本互补）。
- 首页 Dashboard「最新信号」的「多策略共识」：仅当存在「被 ≥4 个策略共同推荐」的公司时才给出信号（去噪——种子库普遍 ≥3 策略共识，阈值过低则对全部公司恒成立、失去区分度）；并列时以 5 策略最高分（best_total）稳定二次排序，避免随列表顺序任意取值。

### 数据更新激活（自动刷新）

- **手动立即更新**：`POST /api/update/now`（或原 `POST /api/refresh`），在线拉取行情并覆盖缓存，返回 `updated / failed / skipped / errors`。`skipped` 为「未上市公司（无实时行情，如 Kimi/DeepSeek）」等预期无法取数的标的计数——它们直接跳过、不浪费网络 I/O、也不计入 `failed`/错误明细，避免自动更新摘要被预期内的「失败」误导。
- **激活 / 暂停**：`POST /api/update/activate`，body `{ "enabled": true, "interval_hours": 6, "limit": null }`（`interval_hours` 支持 1/3/6/12/24；`limit` 为 null 时刷新全部，或设为整数只刷前 N 家）。
- **状态查询**：`GET /api/update/status` 返回 `enabled / interval_hours / running / last_run_at / next_run_at / countdown_min / last_summary`，前端每 5 秒轮询刷新倒计时。
- **后台调度**：服务启动时拉起常驻调度任务（每 30s 检查），仅当「已激活且到达 next_run_at」时在独立线程执行刷新（不阻塞页面），刷新中 `running=true` 防止并发；重启后从 SQLite 恢复激活设置并复位残留 `running` 标志。

## 五、数据来源与「离网可看」

- **离线（默认）**：使用内置种子库（约 52 家覆盖上中下游的 AI 产业链公司，含基础面与策略维度），全部写入本地 SQLite，断网可读。
- **未上市公司**：Kimi（月之暗面）、DeepSeek 截至样本时点仍未上市，无实时行情（`price=null`），不合成「当日涨跌」（前端显示"—"），避免被首页涨跌家数 KPI 计入，与「无实时价格」标注保持一致。
- **在线刷新**：点击「数据中心 → 在线刷新行情」触发 `/api/refresh`，按市场路由数据源并覆盖缓存，评分自动重算：
  - **A股 → tushare**（需 `TUSHARE_TOKEN`）：`daily` 日线行情（价格/涨跌/动量/回撤）+ `daily_basic`（PE/PB/PS/市值）+ `fina_indicator`（ROE/毛利率/净利率/资产负债率/营收利润增速）；
  - **美股/港股 → yfinance**：`history` 行情 + `info` 基本面（PE/PB/PS、盈利、成长、总营收按汇率换算）；
  - 摘要含 `fund_updated`（基本面成功更新的公司数）；所有字段「取不到/非法值 → 保留种子值」，基本面失败不影响行情记账。
- **失败优雅回退**：网络不可用 / 限流时，保留原有缓存，保证「离网后可查看」。
- **可追溯**：每家公司记录 `data_source`、`strategy_version`、`updated_at`，前端「数据中心」与个股页均可查看。

## 六、5 大策略权重（来自产品方案）

- **综合评分**：成长性20 / 盈利20 / 财务安全15 / 估值15 / 行业地位15 / 市场表现10 / AI相关度5
- **潜力挖掘**：营收增速改善20 / 利润弹性15 / AI业务占比提升20 / 研发强度10 / 估值折价15 / 低关注10 / 未过热10
- **卡脖子受益**：技术壁垒20 / 国产替代空间20 / 政策15 / 研发15 / 客户验证15 / 海外限制敏感10 / 供应链稀缺5
- **扩产利好**：下游CAPEX景气20 / 订单增长20 / 产能扩张15 / 收入弹性15 / 毛利稳定10 / 客户结构10 / 交付能力10
- **超跌修复**：回撤20 / 估值分位20 / 财务稳定20 / 景气延续15 / 盈利预测稳定10 / 成交企稳10 / 相对超卖5

## 七、免责声明

本系统为**方法演示与投研工具**，内置数据为基础面近似的**样本值**，所有数字不构成任何投资建议。实盘决策请以权威数据源与自身判断为准。
