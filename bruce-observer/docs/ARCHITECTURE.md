# Bruce Observer（布鲁斯观察法量化追踪系统）架构与数据契约设计

> **文档定位**：本文件是 `bruce-observer` 项目的唯一架构事实源（Single Source of Truth），面向跨会话工程落地编写。设计严格基于两份上游基线：
> 1. 方法论基线：[布鲁斯观察法_方法论整理.md](file:///Volumes/External/code/analysis_A/布鲁斯观察法_方法论整理.md)（及其原始笔记 [布鲁斯观察法_学习笔记.md](file:///Volumes/External/code/analysis_A/布鲁斯观察法_学习笔记.md)）；
> 2. 数据底座基线：[Financial-API](file:///Volumes/External/code/analysis_A/Financial-API)（同花顺金融数据服务 CLI + REST API + 本地 10 年全市场 DuckDB）。
>
> **免责声明**：本系统仅提供基于公开金融数据的市场状态描述、统计检验与纪律化复盘记录，**不构成任何投资建议或买卖择时指令**。

---

## 1. 核心设计原则与红线

在编写任何一行代码前，所有模块必须无条件遵守以下 6 条硬约束：

1. **状态描述 ≠ 择时指令**：系统只输出各周期的市场状态枚举、分布分位与统计切片，严禁输出目标点位、买卖信号或仓位建议。
2. **结构层（L2）严禁打分制**：体检表只允许 4 个枚举状态（`偏高` / `中性` / `偏低` / `N/A`），严禁将 6 项加权汇总为任何数值分数；严格执行**覆盖率 `< 4/6` 仅观察**、**`>= 4/6` 同向才判多数一致**、**横截面日期并排展示**、**四句话审计记录与自动失效**。
3. **波动层（L3）严禁重复计数**：`广度 (Breadth)`、`额价差 (Amount-Price Spread)`、`阿姆士 (TRIN)` 底层仅含 $(B, V)$ 两个自由度（且 $\text{额价差} > 0 \iff \text{TRIN} < 1$），汇总维度时必须合并为 **1 个独立维度**；分母为 0 时 TRIN 必须写 `NULL`/`N/A`；300 与 500 期权 PCR、Volume PCR 与 OI PCR 严禁混算。
4. **上游仓库零入侵与双库隔离**：保持 `/Volumes/External/code/analysis_A/Financial-API` 原封不动；`bruce-observer` 通过 DuckDB `ATTACH ... (READ_ONLY)` 只读挂载 CLI 管理的 `market.duckdb`，所有新增原始表、派生表、配置表与审计表统一写入独立的 `bruce-observer/data/bruce.duckdb`。
5. **数据诚实与 Fail-Closed**：外部或远程数据源失败、缺失、停牌、除零时，一律记录 `NULL` / `N/A` 并标注缺失原因，**严禁填 0、严禁用模拟数据补齐、严禁静默降级**；所有输出必须标注数据来源（如 `同花顺金融数据 API`）、截点日期（`Asia/Shanghai`）、复权口径（`不复权`/`后复权`）与时间窗口。
6. **凭据零泄露**：同花顺 API Key 仅在运行时从用户级安全路径读取，**严禁硬编码、严禁写入代码/配置/日志/HTML/Git/CLI 参数**。
7. **新增指标必过全数据层联合回测准入**：任何拟新增到引擎、看板或策略规则中的指标、状态标签或阈值，必须先基于整体数据层方法论（`L1 环境 × L2 结构 × L3 波动 × L3.5 行业雷达`）完成零前视、`T+1` 真实成交、去重叠显著性、样本内外/分年度稳定性、参数高原与最差案例审计，确认站得住脚后再落地生产代码（细则同步固化于工作区根目录 [AGENTS.md](file:///Volumes/External/code/analysis_A/AGENTS.md)）。

---

## 2. 已就绪本地环境与运行时契约

新会话直接复用当前机器已验证通过的环境，无需重新初始化同花顺底座：

| 组件 | 已验证路径 / 版本 | 使用说明 |
| :--- | :--- | :--- |
| **工作区根目录** | `/Volumes/External/code/analysis_A` | `Financial-API/` 保持只读；新项目建在 `bruce-observer/` |
| **Node.js 24 & CLI** | `/Users/zhangtc/.nvm/versions/node/v24.22.2/bin/hithink-finance`（v0.2.10） | 系统默认 `node` 为 v20.19.5，调用 CLI 前必须将 Node 24 `bin` 置于 `PATH` 首位 |
| **Python 3.11 解释器** | `/Users/zhangtc/.local/bin/python3.11`（CPython 3.11.15）与 `/Users/zhangtc/.local/bin/uv` | 系统默认 `python3` 为 3.9.6；`bruce-observer` 建议用 `uv venv --python 3.11` 建独立 `.venv`（挂载外置盘设置 `UV_LINK_MODE=copy`） |
| **本地 10 年 A 股库** | `/Users/zhangtc/Library/Application Support/hithink-finance/data/market.duckdb` | 779 MB，5,582 只 A 股（SH 2,318 / SZ 2,905 / BJ 359），10,461,025 行，2016-12-19 ~ 2026-12-17，Schema v1 |
| **REST API 凭据** | `/Users/zhangtc/Library/Application Support/hithink-finance/credentials.env` | 权限 `0600`，含 `HITHINK_FINANCE_API_KEY=...`（无引号）；Python 直连 `https://fuyao.aicubes.cn` 读取此文件 |
| **CLI 共享凭据** | `/Users/zhangtc/.hithink-finance/auth/production/auth.json` | 仅由 `hithink-finance data sync` 等 CLI 命令内部使用 |

> **关键工程提醒（为何 CLI 与 Python `marketdb` 不能混写同一 DuckDB）**：
> 同花顺 CLI（[001-initial.sql](file:///Volumes/External/code/analysis_A/Financial-API/hithink-finance-cli/migrations/001-initial.sql)）与 Python 包 `marketdb` 的底层物理表列名不同（如 `amount` vs `turnover`、`rights_ratio` vs `allotment_ratio`）。本系统统一以 **CLI 维护的 `market.duckdb`** 为唯一 A 股日线底座：日线增量更新只调 `hithink-finance data sync`，Python 侧仅对其执行 `READ_ONLY` 查询。

---

## 3. 总体系统架构

### 3.1 分层数据流架构

```mermaid
flowchart TD
    subgraph S["数据源层（Sources）"]
        S1["本地 10Y A 股库<br/>market.duckdb (READ_ONLY)"]
        S2["同花顺 REST API<br/>fuyao.aicubes.cn (期货/期权/估值/指数/基金分红)"]
        S3["公开免费宏观与市场源<br/>AkShare / 中债 / 货币网 / FRED / 上深交所 / 巨潮"]
    end

    subgraph A["采集与缓存适配层（Adapters）"]
        A1["DuckDBReadOnlyBridge<br/>ATTACH market.duckdb AS fuyao_raw"]
        A2["HithinkRestAdapter<br/>credentials.env + 4001 退避限流 + 本地缓存"]
        A3["PublicMacroAdapter (Phase 2)<br/>L1 宏观 + L2 锚/港股/ETF份额/国家队"]
    end

    subgraph D["独立分析库（bruce-observer/data/bruce.duckdb）"]
        D1["raw_* / dim_* / ref_*<br/>外部原始数据、合约目录、政策锚版本、19只ETF池"]
        D2["calc_l1_* / calc_l2_* / calc_l3_*<br/>三层标准化日频/周频/季频派生指标"]
        D3["l2_checkup_snapshots & l2_audit_records<br/>禁打分体检表快照 + 四句话自动失效状态机"]
    end

    subgraph E["领域规则与研究引擎（Engines）"]
        E1["L1 Environment Engine<br/>估值×利率 / DR007走廊 / 汇率与范式切换"]
        E2["L2 Structure Engine<br/>3锚+3验证 / 4-of-6 门禁 / 横截面齐整体检"]
        E3["L3 Volatility Engine<br/>广度+额价差+TRIN(1维) / 量比 / 300&500 PCR"]
        E4["Research & Backtest Engine<br/>L89 十年实证 / 多层前瞻收益与回撤回测"]
    end

    subgraph P["呈现与交互层（Presentation）"]
        P1["CLI 命令行<br/>bruce doctor/sync/calc/checkup/audit/report/verify-l89/backtest"]
        P2["单文件离线 HTML 看板<br/>三层状态卡 + 体检表 + 图表 + 审计日志"]
    end

    S1 --> A1 --> D2
    S2 --> A2 --> D1
    S3 --> A3 --> D1
    D1 --> E1 & E2 & E3
    D2 --> E1 & E2 & E3 & E4
    E1 & E2 & E3 --> D2
    E2 --> D3
    D2 & D3 & E4 --> P1 & P2
```

### 3.2 目标目录结构

```text
/Volumes/External/code/analysis_A/bruce-observer/
├── README.md                          # 新会话快速启动与操作入口
├── pyproject.toml                     # Python 3.11 项目定义（uv 管理）
├── .gitignore                         # 忽略 .venv/、data/*.duckdb*、output/、.cache/
├── docs/
│   ├── ARCHITECTURE.md                # 本文档：架构、DDL、14 指标契约与规则引擎
│   └── IMPLEMENTATION_PLAN.md         # 分阶段垂直切片实施计划与验收标准
├── config/
│   ├── settings.toml                  # 非敏感默认配置（路径、滚动窗口、限流参数）
│   ├── policy_rate_anchors.yaml       # 央行政策利率锚与临时正逆回购走廊版本表
│   └── etf_pool_19.yaml               # 19 只宽基 ETF 代表池（Phase 3 标定）
├── data/                              # 运行时数据目录（不入 Git）
│   ├── bruce.duckdb                   # 本系统独立 DuckDB 数据库
│   └── cache/                         # 远程接口按日/按合约缓存（JSON/Parquet）
├── output/                            # 生成产物（不入 Git）
│   ├── reports/                       # 单文件离线 HTML 看板（bruce_dashboard_YYYY-MM-DD.html）
│   └── research/                      # L89 实证报告、回测结果 CSV/Markdown
├── sql/
│   ├── migrations/
│   │   ├── 001_init_core.sql          # 核心元数据、L3 派生表、期货/期权原始与派生表
│   │   ├── 002_l1_l2_schema.sql       # Phase 2: L1/L2 原始表、派生表、体检表、四句话审计表
│   │   └── 003_research_views.sql     # Phase 3: 回测与跨层分析视图
│   └── queries/
│       ├── l3_market_microstructure.sql  # L3 十年日频全市场广度/额价差/TRIN/量比 SQL
│       └── l89_empirical_validation.sql  # L89 额价差假说十年实证校验 SQL
├── src/bruce_observer/
│   ├── __init__.py
│   ├── config.py                      # 路径解析、安全加载 credentials.env（绝不打印 Key）
│   ├── db.py                          # bruce.duckdb 连接管理 + ATTACH READ_ONLY market.duckdb + 迁移
│   ├── adapters/
│   │   ├── hithink_cli.py             # 包装 `hithink-finance data sync/status/validate`（注入 Node 24 PATH）
│   │   ├── hithink_rest.py            # 直连 fuyao.aicubes.cn（分页、4001 退避重试、本地缓存）
│   │   ├── macro_public.py            # Phase 2: 中债/DR007/NCD/OMO/FRED/汇率/CNH HIBOR
│   │   ├── structure_public.py        # Phase 2: 全A估值/GDP/国家队持仓/ETF份额/恒指恒科
│   │   └── base.py                    # 统一 AdapterResult(status, as_of_date, source, rows, error)
│   ├── engines/
│   │   ├── l3_microstructure.py       # 广度/额价差/TRIN/量比计算 + 共线性合并 + 除零 N/A
│   │   ├── l3_options_pcr.py          # 300/500 隔离 + Volume/OI PCR 隔离 + 合约解析
│   │   ├── l2_futures_basis.py        # IF 年化基差率（贴水为正）+ 5-8 月分红失真标注
│   │   ├── l1_environment.py          # Phase 2: L1 三组环境定性 + 走廊偏离 + 汇率范式提醒
│   │   ├── l2_checkup.py              # Phase 2: 3锚+3验证枚举引擎 + 4/6门禁 + 截面体检 + 四句话状态机
│   │   └── research.py                # L89 十年实证 + Phase 3 多层回测与 19 ETF 标定
│   ├── reporting/
│   │   ├── html_dashboard.py          # 生成零外部 CDN 依赖的单文件离线 HTML 看板
│   │   └── templates/
│   │       └── dashboard.html.j2      # Jinja2 模板（内联轻量图表 SVG/Canvas）
│   └── cli.py                         # Typer + Rich 命令行入口（`bruce`）
└── tests/
    ├── test_l3_math.py                # 广度/额价差/TRIN 等价性、除零 N/A、平盘精度单测
    ├── test_futures_basis.py          # 5天贴水0.3% -> 21.9%、90天贴水0.9% -> 3.65% 验算单测
    ├── test_options_pcr.py            # Call/Put 解析、300/500 与 Volume/OI 隔离单测
    ├── test_l2_checkup.py             # Phase 2: 禁打分、覆盖率<4/6、4/6同向、四句话自动失效单测
    └── test_db_isolation.py           # 只读挂载 market.duckdb、不写入上游库验证
```

---

## 4. 已实测踩坑与关键技术契约

在落地方案前，已对真实本地 `market.duckdb` 与同花顺 REST/CLI 文档做了实测，以下 **7 条实测发现** 必须直接固化进代码实现：

1. **`v_daily.prev_close` 全量为空（致命坑）**
   - 实测结果：`market.duckdb` 共 `10,461,025` 行，`COUNT(prev_close) = 0`。
   - **正确做法**：L3 每日涨跌判定**禁止**使用 `v_daily.prev_close`，必须基于后复权视图 **`v_daily_hfq`** 计算同标的相邻交易日 `LAG(close) OVER (PARTITION BY thscode ORDER BY date)`。已在 `600519.SH` `2026-06-26` 分红日（每股分红 28.02423 元）实测验证：`v_daily` 原始跌幅 `-3.59%`，`v_daily_hfq` 复权跌幅 `-1.30%`，准确消除除权除息假跌。
   - **平盘浮点精度保护**：因 `v_daily_hfq.close = raw_close * backward_factor`，当复权因子不变且原价相等时偶有浮点尾差；判定平盘统一使用 `ABS(hfq_close - prev_hfq_close) <= 1e-9 * prev_hfq_close`，且剔除 IPO 首日（`prev_hfq_close IS NULL`）与停牌日（`volume <= 0 OR amount <= 0`）。
2. **北交所（`.BJ`）口径分叉**
   - 实测 `market.duckdb` 含 `SZ (2,905)`、`SH (2,318)`、`BJ (359)` 三市场。北交所 2021 年底才开市且 30% 涨跌幅、流动性和全 A 历史可比性不同。
   - **正确做法**：L3 日频派生表 `calc_l3_daily` 引入 `universe` 主键字段，同时计算并存储两套口径：`all_a`（含 SH/SZ/BJ，与当前全市场一致）与 `sh_sz`（仅 SH/SZ，保障 2016–2026 十年历史横截面可比性）。
3. **IF 期货基差符号方向相反（高危逻辑坑）**
   - 同花顺 `/api/futures/basis/main-continuous-latest` 与 `/api/futures/basis/historical` 返回的 `close_basis` 为 **`F - S`（期货 − 现货，贴水为负）**。
   - 布鲁斯方法论公式采用 **贴水为正**：$\text{年化基差率} = \frac{S - F}{S} \times \frac{365}{\text{DTE}}$（例：剩 5 天贴水 0.3% $\rightarrow$ `+21.9%`）。
   - **正确做法**：存储原始 `spot_price`、`futures_close`、`futures_settle` 及 `raw_basis_f_minus_s`，派生计算显式命名为 `annualized_discount_rate_close`（`((S - F)/S) * (365.0 / dte)`，贴水为正），并附带 `is_dividend_season`（5–8 月）与 `is_near_expiry`（`dte <= 5`）预警标记。
4. **期权合约列表接口不返回 `option_type` 与 `strike_price`**
   - `/api/options/contracts/list?limit=1000&offset=0` 仅返回 `thscode / ticker / name / exchange_code / variety_code / list_date / end_date / last_trade_date / last_delivery_date`（且不支持按品种过滤，需整页同步后在本地 `dim_options_contract` 过滤）。
   - **正确做法**：先用纯规则解析 `option_type`（中金所 `IO/HO/MO` 的 `ticker` 含 `-C-` / `-P-`；上深交所 ETF 期权 `name` 含 `购` / `沽`），仅对解析失败的少量合约调用 `/api/options/contracts/detail` 兜底并持久化缓存，避免触发 `4001` 限流。
5. **宽基 ETF 历史净流入接口为“端内专用”**
   - `GET /api/fund/etf-flow/net-inflow-historical` 明确为客户端专有接口，公开 API Key 不可用；`fund profile` 仅有最新截面份额/规模。
   - **正确做法**：Phase 2 从上交所/深交所官网（或 AkShare 封装的交易所公开份额表）获取 19 只宽基 ETF 日频原始份额，并结合同花顺 `GET /api/fund/corporate-actions/dividends` 清洗分红/拆分跳变。
6. **Python 直连 REST vs 调用 Node CLI 的职责边界**
   - 日线全市场同步：`hithink-finance data sync`（由 CLI 唯一负责写入 `market.duckdb`）。
   - 期货/期权/指数/估值/基金分红：Python `HithinkRestAdapter` **直接 HTTPS 请求 `https://fuyao.aicubes.cn/api/...`**（Header `X-api-key` 从 `credentials.env` 读取），避免每查一个期权合约都启一次 Node 子进程；内置每秒令牌桶限流、指数退避（处理 `code == 4001` 与偶发网络抖动）以及本地缓存。
7. **同花顺接口批量上限与日期时区**
   - 估值快照 `/api/a-share/valuations/snapshot` 每次最多 100 只代码；期货/期权目录 `limit` 最大 `1000`；日线时间戳为毫秒级 Unix 时间戳，业务日期统一按 `Asia/Shanghai` 解释。
8. **同花顺目录接口分页实盘省略 `total` 字段（Phase 1 实测）**
   - `/api/futures/contracts/list` 与 `/api/options/contracts/list` 实盘响应中 `data.total` 为 `null`；分页终止条件必须以 `len(items) < page_size` 为准，否则会截断在第 1 页（1,000 条）遗漏后续合约。
9. **期权目录品种代码 `IO` / `MO` 与商品期权同名碰撞（Phase 1 实测高危坑）**
   - 实盘全量 26,920 条期权目录中，大商所铁矿石期权（`DCE`，398 只）的 `variety_code` 也叫 `IO`，豆粕期权（`DCE`）也叫 `MO`。
   - **正确做法**：所有权益期权过滤与计算必须联合校验 `(variety_code, exchange_code, thscode 后缀)`（如 `IO` 限定 `CFFEX` + `.CFE`，`510300O`/`510500O` 限定 `SSE` + `.SH`），彻底阻断商品期权污染股指/ETF 期权 PCR。
10. **公开免费数据源实盘锁源与限流规避（Phase 2 Slice 2.1 实测）**
    - 东方财富 `push2his.eastmoney.com` 易触发 IP 限流（`Push2RateLimitError`）；全线改为无 `push2` 的高稳免费源：中债/美债 10Y 走 `bond_zh_us_yield_em`（备中债官网/FRED）、DR007 走 CFETS `interest_rate_repo_query_cm('银银间回购定盘利率')`（`FDR007`）、1Y AAA 商行债走中债官网 `bond_china_yield`、USDCNH 走新浪财经日 K `fx_susdcnh`、CNH HIBOR 走 `interest_rate_interbank_em`、港股恒指/恒科走 `index_hk_daily_sina`、国家队十大股东走 `datacenter-web` `RPT_F10_EH_HOLDERS`（联合汇金投资+汇金资管+证金）、OMO 净投放直连中国人民银行总行官网《公开市场业务交易公告》（`pbc.gov.cn/.../125475/`）按顺延工作日精确轧差。
    - `ak.stock_summary_szse()` 无参默认日期写死为历史旧日期 `'20240830'` 且总市值单位为**元**（上交所为**亿元**），必须先读取 `ak.stock_summary_sse()` 的 `报告时间` 传参给深交所并做 `÷ 1e8` 单位对齐。
11. **2026 年 11 月央行政策利率锚框架切换（Phase 2 一手公告核实）**
    - 依据《中国人民银行公开市场业务公告［2026］第13号》（2026-10-30 发布、**2026-11-02 生效**）：日常公开市场操作由 7 天期逆回购（1.40%）切换为**每个工作日开展隔夜逆回购（固定利率、数量招标，1.25%）**，临时正/逆回购加减点幅度不变（`-20bp / +50bp`）但基准同步切换为隔夜利率（新走廊 `[1.05%, 1.75%]`）。`ref_policy_rate_anchors.anchor_regime` 扩充 `omo_on_corridor` 并固化于 [config/policy_rate_anchors.yaml](file:///Volumes/External/code/analysis_A/bruce-observer/config/policy_rate_anchors.yaml)。

---

## 5. 双 DuckDB 数据模型与完整 DDL

### 5.1 连接与只读挂载模式

```sql
-- 在 Python 中打开独立业务库，只读挂载同花顺 CLI 维护的 10 年全市场库
ATTACH '/Users/zhangtc/Library/Application Support/hithink-finance/data/market.duckdb'
    AS fuyao_raw (READ_ONLY);
```

通过 `fuyao_raw.v_daily`、`fuyao_raw.v_daily_hfq`、`fuyao_raw.v_symbol`、`fuyao_raw.raw_adjustment_events` 读取 A 股全市场数据，**物理上杜绝任何误写上游库的风险**。

### 5.2 Phase 1 核心表 DDL（`sql/migrations/001_init_core.sql`）

```sql
-- 1. 系统迁移与采集批次追踪
CREATE TABLE IF NOT EXISTS _schema_migrations (
    version VARCHAR PRIMARY KEY,
    applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS etl_runs (
    run_id VARCHAR PRIMARY KEY,
    job_name VARCHAR NOT NULL,
    source VARCHAR NOT NULL,
    started_at TIMESTAMP NOT NULL,
    finished_at TIMESTAMP,
    status VARCHAR NOT NULL,             -- running | success | partial | failed
    rows_affected BIGINT DEFAULT 0,
    as_of_date DATE,
    error_message VARCHAR
);

-- 2. 期货合约目录与日频基差原始表（同花顺 REST）
CREATE TABLE IF NOT EXISTS dim_futures_contract (
    thscode VARCHAR PRIMARY KEY,         -- 如 IF2703.CFE
    ticker VARCHAR,
    name VARCHAR,
    exchange_code VARCHAR,
    variety_code VARCHAR NOT NULL,       -- IF / IH / IC / IM / T / TF / TL / TS
    list_date DATE,
    end_date DATE,
    last_trade_date DATE,
    last_delivery_date DATE,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS raw_futures_daily (
    thscode VARCHAR NOT NULL,
    trade_date DATE NOT NULL,
    open DOUBLE,
    high DOUBLE,
    low DOUBLE,
    close DOUBLE,
    settle DOUBLE,
    volume DOUBLE,
    amount DOUBLE,
    open_interest DOUBLE,
    source VARCHAR NOT NULL DEFAULT '同花顺金融数据 API',
    ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (thscode, trade_date)
);

CREATE TABLE IF NOT EXISTS raw_futures_basis (
    thscode VARCHAR NOT NULL,            -- 合约代码或主连代码（如 IFZL.CFE）
    trade_date DATE NOT NULL,
    spot_price DOUBLE,
    converted_spot_price DOUBLE,
    close_price DOUBLE,
    settle_price DOUBLE,
    raw_basis_f_minus_s DOUBLE,          -- 上游原始 close_basis = F - S
    settle_basis_f_minus_s DOUBLE,
    source VARCHAR NOT NULL DEFAULT '同花顺金融数据 API',
    ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (thscode, trade_date)
);

-- 3. 指数日线原始表（如 000300.SH / 000905.SH / 000852.SH，用于基差现货与回测基准）
CREATE TABLE IF NOT EXISTS raw_index_daily (
    thscode VARCHAR NOT NULL,
    trade_date DATE NOT NULL,
    open DOUBLE,
    high DOUBLE,
    low DOUBLE,
    close DOUBLE,
    volume DOUBLE,
    amount DOUBLE,
    source VARCHAR NOT NULL DEFAULT '同花顺金融数据 API',
    ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (thscode, trade_date)
);

-- 4. 期权合约目录与日频量仓表（同花顺 REST）
CREATE TABLE IF NOT EXISTS dim_options_contract (
    thscode VARCHAR PRIMARY KEY,
    ticker VARCHAR,
    name VARCHAR,
    exchange_code VARCHAR,
    variety_code VARCHAR NOT NULL,       -- IO / HO / MO / 510300O / 510500O / 159919O / 159922O
    underlying_group VARCHAR NOT NULL,   -- hs300_idx | hs300_etf | csi500_etf | sse50_etf | csi1000_idx | other
    option_type VARCHAR,                 -- call | put | NULL(待 detail 补全)
    strike_price DOUBLE,
    list_date DATE,
    end_date DATE,
    last_trade_date DATE,
    last_delivery_date DATE,
    parsed_by VARCHAR,                   -- rule | detail_api
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS raw_options_daily (
    thscode VARCHAR NOT NULL,
    trade_date DATE NOT NULL,
    close DOUBLE,
    settle DOUBLE,
    volume DOUBLE,
    amount DOUBLE,
    open_interest DOUBLE,
    source VARCHAR NOT NULL DEFAULT '同花顺金融数据 API',
    ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (thscode, trade_date)
);

-- 5. L3 派生表：全市场微观结构（支持 all_a 与 sh_sz 双口径）
CREATE TABLE IF NOT EXISTS calc_l3_market_daily (
    trade_date DATE NOT NULL,
    universe VARCHAR NOT NULL,           -- all_a | sh_sz
    n_total INTEGER NOT NULL,            -- 有效参与计算家数（剔除停牌与无前收 IPO 首日）
    n_up INTEGER NOT NULL,
    n_down INTEGER NOT NULL,
    n_flat INTEGER NOT NULL,
    total_amount DOUBLE NOT NULL,        -- 元
    up_amount DOUBLE NOT NULL,
    down_amount DOUBLE NOT NULL,
    flat_amount DOUBLE NOT NULL,
    breadth DOUBLE,                      -- N_up / N_total
    up_amount_ratio DOUBLE,              -- V_up / V_total
    amount_price_spread DOUBLE,          -- V_up/V_total - N_up/N_total
    trin DOUBLE,                         -- (N_up/N_down)/(V_up/V_down)，分母为 0 必须为 NULL
    trin_status VARCHAR NOT NULL,        -- ok | na_zero_denom
    vol_ratio_5d DOUBLE,                 -- V_t / Mean(V_{t-5..t-1})
    vol_ratio_20d DOUBLE,                -- V_t / Mean(V_{t-20..t-1})
    vol_ratio_60d DOUBLE,                -- V_t / Mean(V_{t-60..t-1})
    breadth_spread_trin_regime VARCHAR,  -- 合并后的单一独立维度标签（禁止计为 3 维）
    calc_version VARCHAR NOT NULL DEFAULT 'v1',
    calculated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (trade_date, universe)
);

-- 6. L2 验证一派生表：IF 年化基差率（贴水为正）
CREATE TABLE IF NOT EXISTS calc_l2_if_basis_daily (
    trade_date DATE NOT NULL,
    thscode VARCHAR NOT NULL,            -- 具体合约代码（当月/次月/季月）
    contract_role VARCHAR NOT NULL,      -- near_1 | near_2 | quarter_1 | quarter_2 | main_continuous
    spot_close DOUBLE NOT NULL,
    futures_close DOUBLE NOT NULL,
    futures_settle DOUBLE,
    last_trade_date DATE,
    dte_calendar_days INTEGER,           -- 剩余到期自然日 = last_trade_date - trade_date
    raw_discount_rate DOUBLE,            -- (S - F) / S，贴水为正
    annualized_discount_rate DOUBLE,     -- ((S - F) / S) * (365.0 / dte)，dte <= 0 时为 NULL
    is_dividend_season BOOLEAN NOT NULL, -- MONTH(trade_date) IN (5, 6, 7, 8)
    is_near_expiry BOOLEAN NOT NULL,     -- dte_calendar_days <= 5
    data_quality_note VARCHAR,
    calculated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (trade_date, thscode)
);

-- 7. L3 指标五派生表：期权 PCR（品种隔离 + Volume/OI 严格隔离）
CREATE TABLE IF NOT EXISTS calc_l3_options_pcr_daily (
    trade_date DATE NOT NULL,
    variety_code VARCHAR NOT NULL,       -- IO | 510300O | 510500O | 159919O | 159922O | MO | HO
    underlying_group VARCHAR NOT NULL,   -- hs300_idx | hs300_etf | csi500_etf ...
    active_contracts_total INTEGER NOT NULL,
    active_contracts_fetched INTEGER NOT NULL,
    coverage_ratio DOUBLE NOT NULL,      -- fetched / total，低于 0.95 需告警
    call_volume DOUBLE,
    put_volume DOUBLE,
    volume_pcr DOUBLE,                   -- put_volume / call_volume，call_volume<=0 为 NULL
    call_oi DOUBLE,
    put_oi DOUBLE,
    oi_pcr DOUBLE,                       -- put_oi / call_oi，call_oi<=0 为 NULL
    volume_pcr_ma5 DOUBLE,
    oi_pcr_ma5 DOUBLE,
    is_expiry_week BOOLEAN NOT NULL,     -- 距当月主力到期日 <= 5 个自然日
    calculated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (trade_date, variety_code)
);
```

### 5.3 Phase 2 扩展表 DDL（`sql/migrations/002_l1_l2_schema.sql`）

```sql
-- 1. 央行政策利率锚与临时正逆回购走廊版本表（防跨年拿错基准）
CREATE TABLE IF NOT EXISTS ref_policy_rate_anchors (
    effective_date DATE PRIMARY KEY,
    omo_7d_rate DOUBLE NOT NULL,         -- 主要政策利率：7天逆回购利率（%）
    corridor_floor_bp DOUBLE,            -- 2024-07 起为 -20bp（临时正回购）
    corridor_ceiling_bp DOUBLE,          -- 2024-07 起为 +50bp（临时逆回购）
    corridor_floor_rate DOUBLE,          -- omo_7d_rate + floor_bp / 100
    corridor_ceiling_rate DOUBLE,        -- omo_7d_rate + ceiling_bp / 100
    anchor_regime VARCHAR NOT NULL,      -- mlf_dual | omo_7d_corridor | omo_on_corridor
    note VARCHAR
);

-- 2. 统一宏观与结构层时间序列原始表（EAV + 严格溯源）
CREATE TABLE IF NOT EXISTS raw_macro_series (
    series_id VARCHAR NOT NULL,          -- 如 cn_10y_cgb, us_10y_ust, dr007, ncd_1y_aaa,
                                         -- omo_net_injection, usdcnh, cnh_hibor_on, cnh_hibor_1w,
                                         -- hs300_pe_ttm, full_a_pe_equal, full_a_pe_cap,
                                         -- full_a_total_mktcap_yi, cn_gdp_ttm_yi, hsi_close, hstech_close
    obs_date DATE NOT NULL,
    value DOUBLE,
    unit VARCHAR NOT NULL,               -- pct | bp | ratio | cny_yi | points | multiple
    source VARCHAR NOT NULL,
    published_at TIMESTAMP,              -- 记录真实发布时间，避免回测前视偏差
    ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (series_id, obs_date)
);

-- 3. 国家队季度持仓表（按股数与占总股本比例，严禁按市值或家数判增减）
CREATE TABLE IF NOT EXISTS raw_national_team_holdings (
    report_period DATE NOT NULL,         -- 季度末日期：03-31 / 06-30 / 09-30 / 12-31
    disclosure_deadline DATE NOT NULL,   -- 04-30 / 08-31 / 10-31 / 次年 04-30
    holder_group VARCHAR NOT NULL,       -- huijin | csf (中央汇金 / 中证金融)
    thscode VARCHAR NOT NULL,
    shares_held BIGINT NOT NULL,         -- 持股数量（股）
    pct_total_shares DOUBLE,             -- 占总股本比例（%）
    market_value_cny DOUBLE,             -- 仅作参考，不作增减仓判据
    source VARCHAR NOT NULL,
    ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (report_period, holder_group, thscode)
);

-- 4. 19 只宽基 ETF 池配置与清洗后日频份额表
CREATE TABLE IF NOT EXISTS ref_etf_pool (
    thscode VARCHAR PRIMARY KEY,         -- 如 510300.SH
    name VARCHAR NOT NULL,
    index_family VARCHAR NOT NULL,       -- hs300 | csi500 | csi1000 | sse50 | chinext | star50 | a500
    weight DOUBLE NOT NULL DEFAULT 1.0,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    calibrated_version VARCHAR DEFAULT 'draft_v0'
);

CREATE TABLE IF NOT EXISTS raw_etf_shares_daily (
    thscode VARCHAR NOT NULL,
    trade_date DATE NOT NULL,
    raw_shares DOUBLE,                   -- 交易所公布原始份额（份）
    split_adj_factor DOUBLE DEFAULT 1.0, -- 基于同花顺 fund dividends / 拆分公告构建
    adjusted_shares DOUBLE,              -- 剔除拆分/合并后的可比份额
    nav DOUBLE,
    is_anomaly_flagged BOOLEAN DEFAULT FALSE,
    anomaly_reason VARCHAR,              -- 如 split_event | feeder_conversion
    source VARCHAR NOT NULL,
    ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (thscode, trade_date)
);

-- 5. L1 环境层日/周频派生定性表
CREATE TABLE IF NOT EXISTS calc_l1_environment (
    as_of_date DATE PRIMARY KEY,
    hs300_pe DOUBLE,
    hs300_pe_pct_5y DOUBLE,
    hs300_pe_pct_10y DOUBLE,
    cn_10y_cgb DOUBLE,
    cn_10y_trend_60d VARCHAR,            -- down | flat | up | na
    dr007 DOUBLE,
    dr007_20d_avg DOUBLE,
    omo_7d_anchor DOUBLE,
    dr007_spread_bp DOUBLE,              -- (dr007 - omo_7d_anchor) * 100
    corridor_ceiling_touch_20d INTEGER,  -- 近20日触及/逼近临时逆回购上限天数
    ncd_1y_aaa DOUBLE,
    cn_us_10y_spread_bp DOUBLE,
    usdcnh DOUBLE,
    cnh_hibor_1w DOUBLE,
    fx_regime_shift_flag BOOLEAN,        -- 倒挂加深但汇率走强且 HIBOR 宽松（2025-04+ 范式）
    overall_regime VARCHAR NOT NULL,     -- 偏松 | 紧平衡 | 偏紧 | 数据不足
    rationale VARCHAR NOT NULL,
    calculated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 6. L2 结构层禁打分体检表快照（严禁出现任何 score 字段）
CREATE TABLE IF NOT EXISTS l2_checkup_snapshots (
    snapshot_id VARCHAR PRIMARY KEY,
    checkup_date DATE NOT NULL,
    window_label VARCHAR NOT NULL DEFAULT '2-3个月',
    valid_count INTEGER NOT NULL,        -- 有效项数（0..6）
    high_count INTEGER NOT NULL,
    neutral_count INTEGER NOT NULL,
    low_count INTEGER NOT NULL,
    na_count INTEGER NOT NULL,
    min_item_as_of_date DATE,            -- 6 项中最老数据日期
    max_item_as_of_date DATE,            -- 6 项中最新数据日期
    cross_section_span_days INTEGER,     -- 横截面最大日期跨度（自然日）
    consensus_status VARCHAR NOT NULL,   -- 仅观察(覆盖不足) | 多数一致(偏高) | 多数一致(中性) | 多数一致(偏低) | 分歧
    items_json VARCHAR NOT NULL,         -- 6 项明细 JSON：[{key, role, rating, as_of_date, summary, metric_value, window}]
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 7. L2 四句话标准审计记录与自动失效状态机
CREATE TABLE IF NOT EXISTS l2_audit_records (
    record_id VARCHAR PRIMARY KEY,
    snapshot_id VARCHAR NOT NULL REFERENCES l2_checkup_snapshots(snapshot_id),
    created_date DATE NOT NULL,
    horizon_days_min INTEGER NOT NULL DEFAULT 60,
    horizon_days_max INTEGER NOT NULL DEFAULT 180,
    sentence_1_status VARCHAR NOT NULL,       -- 【状态】
    sentence_2_horizon VARCHAR NOT NULL,      -- 【期限】
    sentence_3_evidence VARCHAR NOT NULL,     -- 【依据】含各项评级与截面日期跨度
    sentence_4_invalidation VARCHAR NOT NULL, -- 【失效条件】结构化触发条件
    lifecycle_state VARCHAR NOT NULL DEFAULT 'active', -- active | invalidated | expired
    invalidated_at TIMESTAMP,
    invalidation_reason VARCHAR,
    superseded_by_record_id VARCHAR
);
```

---

## 6. 14 项核心指标完整工程契约

### 6.1 第一层：环境层（慢变量，周频更新，季度—跨年周期）

| # | 指标 | 精确计算 / 判读口径 | 主数据源（Phase 2） | 关键防坑点 |
| :-: | :--- | :--- | :--- | :--- |
| 1 | **沪深 300 PE 历史分位** | 同步输出近 5 年 & 近 10 年滚动分位 `PERCENT_RANK()`；严禁只看绝对值 | AkShare / 中证指数官网历史 PE + 同花顺指数日线 | 急涨后分位迅速钝化（9·24 一周飙至 72%），属极度左侧指标，不报启动日 |
| 2 | **10Y 国债收益率** | 关注 60 日/120 日趋势方向（下行/走平/上行）而非绝对水平 | 中债官网 / AkShare `bond_zh_us_rate` | 与指标 1 联合定性：低分位+利率下行=宽裕，高分位+利率上行=双紧 |
| 3 | **DR007 / 1Y NCD / OMO** | `DR007 - 7D OMO 政策利率`（bp）+ 相对临时正逆回购走廊位置（`-20bp` 下限 / `+50bp` 上限） | 中国货币网（CFETS）/ AkShare | **必须挂接 `ref_policy_rate_anchors` 版本表**，禁止跨年硬编码固定基准利率；明确临时**逆**回购是上限 |
| 4 | **中美国债利差 & USDCNH & CNH HIBOR** | `CN10Y - US10Y`（bp）；USDCNH 趋势；CNH HIBOR 突发飙升检测（Z-score > 2.5） | FRED `DGS10` + 东方财富/新浪汇率 + TMA/AkShare | **2025-04 范式切换提示**：若深度倒挂 + HIBOR 宽松 + 人民币走强，标记“顺差结汇驱动”，禁止机械看空人民币 |

### 6.2 第二层：结构层（中变量，双周/月频体检，2–6 个月周期）

| # | 角色与指标 | 精确计算 / 判读口径 | 数据源与落地阶段 | 关键防坑点 |
| :-: | :--- | :--- | :--- | :--- |
| 5 | **【锚一】全市场估值位置** | ① `总市值 / TTM 年化 GDP`；② `全市场等权 PE（剔除负值或倒数中位数法）` 近 5Y/10Y 分位 | Phase 2：AkShare/理杏仁公开历史 + 统计局滚动 GDP + 同花顺 `valuation snapshot`（100 只/批）日增 | 必须标明滚动窗口（5Y vs 10Y）；用等权修正大权重失真 |
| 6 | **【锚二】股债利差（ERP）** | $\text{ERP} = \frac{1}{\text{全市场市值加权 PE}} - Y_{10Y}$，计算滚动历史 `均值 ± 2σ` 轨道；仅上穿 `+2σ` 判 `偏低`（股票便宜），下穿 `-2σ` 判 `偏高`（股票贵），轨内判 `中性` | Phase 2：DuckDB 派生（基于全 A 加权 PE 与 CN10Y） | **必须输出双因子拆解**（分子盈利收益率贡献 vs 分母国债利率贡献），警惕低利率环境下的分母失真；轨内严禁下结论 |
| 7 | **【锚三】稳定资金持仓（国家队）** | 汇总中央汇金 + 中证金融季报前十大股东**持股总数与占总股本加权比例**的连续多季趋势 | Phase 2：巨潮资讯/东方财富季报十大股东（AkShare） | **绝不看持仓市值，绝不看持股家数**（挤出前十大假减少）；标注季报披露截止日滞后 |
| 8 | **【验证一】IF 股指期货年化基差率** | $\text{年化基差率} = \frac{S - F}{S} \times \frac{365}{\text{DTE}}$（**贴水为正**）；同时追踪当月/次月/季月合约，优先以次月/下季为主观测，避开临近交割日噪声 | **Phase 1 原生就绪**：同花顺 `/api/futures/contracts/list` + `/api/futures/basis/historical` + `/api/futures/prices/daily` + `/api/index/prices/daily`（`000300.SH`） | API 原始 `close_basis` 是 `F - S`，必须取反；5–8 月集中分红期必须打 `is_dividend_season=TRUE` 标记并标注潜在分红贴水；`DTE <= 5` 标 `is_near_expiry=TRUE` |
| 9 | **【验证二】19 只宽基 ETF 份额变化速率** | 选定 19 只代表池（覆盖 300/500/1000/50/创业板/科创50/A500），清洗分红拆分后计算加权标准化份额变化速率与上下轨；破上轨=流入（接近低位区），破下轨=流出（接近高位区） | Phase 2 采集 + Phase 3 标定：上深交所官网 ETF 每日份额 + 同花顺 `fund dividends` 清洗 | **坚决不看成交量**；严禁使用端内专用的 `etf-flow/net-inflow-historical`；文案严格区分“接近区间”≠“已见底/顶” |
| 10 | **【验证三】恒生指数 & 恒生科技** | 中期趋势结构（60/120 日均线与关键前高低点破位状态），不看单日涨跌 | Phase 2：AkShare / 恒指公司 / 东方财富 | **只看香港，不看美日韩**；仅作外部风险偏好**验证器而非因果** |

### 6.3 第三层：波动层（快变量，日频更新，数日—两周周期）

| # | 指标 | 精确计算公式（基于 `fuyao_raw.v_daily_hfq`） | 数据源与落地阶段 | 关键防坑点 |
| :-: | :--- | :--- | :--- | :--- |
| 11 | **广度（Breadth）** | $B = \dfrac{N_{\text{涨}}}{N_{\text{有效}}}$（剔除停牌 `volume<=0 OR amount<=0` 及无前收首日股）；`>80%` 普涨、`<20%` 普跌 | **Phase 1 原生就绪**：本地 `market.duckdb`（10 年毫秒级计算） | 用 `v_daily_hfq` 的 `LAG(close)` 替代全空的 `prev_close`；双口径 `all_a` / `sh_sz` |
| 12 | **额价差（Spread）** | $\text{Spread} = \dfrac{V_{\text{涨}}}{V_{\text{总}}} - \dfrac{N_{\text{涨}}}{N_{\text{总}}}$（百分点）；大正数=资金向少数上涨大票集中（假红） | **Phase 1 原生就绪**：本地 `market.duckdb` | **L89 假说待实证**：数学上 $\text{Spread} < 0 \iff \bar{v}_{\text{涨}} < \bar{v}_{\text{全}}$，Phase 1 必跑十年实证检验 |
| 13 | **阿姆士（TRIN）** | $\text{TRIN} = \dfrac{N_{\text{涨}} / N_{\text{跌}}}{V_{\text{涨}} / V_{\text{跌}}}$；`=1` 正常，`<1` 上涨侧吸金，`>1` 下跌侧占额 | **Phase 1 原生就绪**：本地 `market.duckdb` | **$N_{\text{跌}}=0$ 或 $V_{\text{涨}}=0$ 或 $V_{\text{跌}}=0$ 时必须为 `NULL`/`N/A`**；与指标 11/12 **合并计为 1 个独立维度** |
| 14 | **成交额量比（Volume Ratio）** | $\text{VR}_N = \dfrac{V_t}{\text{Mean}(V_{t-N \dots t-1})}$，默认输出 $N \in \{5, 20, 60\}$（固定滚动窗口，不含当日） | **Phase 1 原生就绪**：本地 `market.duckdb` | **放量不含方向**；必须结合广度解构（放量+窄广度=权重局部换手，放量+高广度=全市场真参与）；严禁跨年比绝对额 |
| 15 | **期权 PCR（Volume & OI）** | $\text{VolPCR} = \dfrac{\sum \text{Vol}_{\text{Put}}}{\sum \text{Vol}_{\text{Call}}}$；$\text{OIPCR} = \dfrac{\sum \text{OI}_{\text{Put}}}{\sum \text{OI}_{\text{Call}}}$；另附 5 日平滑趋势 | **Phase 1 原生就绪**：同花顺 `/api/options/contracts/list` + `/api/options/prices/daily`（含 `open_interest`） | **300（`IO`/`510300O`/`159919O`）与 500（`510500O`/`159922O`）严格隔离**；**Volume 与 OI 严格隔离**；标注交割周与合约覆盖率 |

> 注：方法论总计 14 项独立口径（L1 4 组/项、L2 6 项、L3 5 项但广度+额价差+TRIN 实为 1 维共线性指标，工程上拆为 15 行契约以防遗漏）。

---

## 7. 核心计算 SQL 与规则状态机设计

### 7.1 L3 十年日频全市场核心 SQL（已验证契约）

```sql
WITH base AS (
    SELECT
        thscode,
        split_part(thscode, '.', 2) AS exchange,
        date AS trade_date,
        close AS hfq_close,
        LAG(close) OVER (PARTITION BY thscode ORDER BY date) AS prev_hfq_close,
        volume,
        amount
    FROM fuyao_raw.v_daily_hfq
    WHERE volume > 0 AND amount > 0
),
classified AS (
    SELECT
        trade_date,
        exchange,
        amount,
        CASE
            WHEN ABS(hfq_close - prev_hfq_close) <= 1e-9 * prev_hfq_close THEN 'flat'
            WHEN hfq_close > prev_hfq_close THEN 'up'
            ELSE 'down'
        END AS dir
    FROM base
    WHERE prev_hfq_close IS NOT NULL AND prev_hfq_close > 0
),
universes AS (
    SELECT 'all_a' AS universe, trade_date, amount, dir FROM classified
    UNION ALL
    SELECT 'sh_sz' AS universe, trade_date, amount, dir FROM classified WHERE exchange IN ('SH', 'SZ')
),
daily_agg AS (
    SELECT
        trade_date,
        universe,
        COUNT(*)::INTEGER AS n_total,
        COUNT(*) FILTER (WHERE dir = 'up')::INTEGER AS n_up,
        COUNT(*) FILTER (WHERE dir = 'down')::INTEGER AS n_down,
        COUNT(*) FILTER (WHERE dir = 'flat')::INTEGER AS n_flat,
        SUM(amount) AS total_amount,
        COALESCE(SUM(amount) FILTER (WHERE dir = 'up'), 0.0) AS up_amount,
        COALESCE(SUM(amount) FILTER (WHERE dir = 'down'), 0.0) AS down_amount,
        COALESCE(SUM(amount) FILTER (WHERE dir = 'flat'), 0.0) AS flat_amount
    FROM universes
    GROUP BY trade_date, universe
)
SELECT
    trade_date,
    universe,
    n_total, n_up, n_down, n_flat,
    total_amount, up_amount, down_amount, flat_amount,
    n_up::DOUBLE / NULLIF(n_total, 0) AS breadth,
    up_amount / NULLIF(total_amount, 0) AS up_amount_ratio,
    (up_amount / NULLIF(total_amount, 0)) - (n_up::DOUBLE / NULLIF(n_total, 0)) AS amount_price_spread,
    CASE
        WHEN n_down = 0 OR up_amount <= 0 OR down_amount <= 0 THEN NULL
        ELSE (n_up::DOUBLE / n_down::DOUBLE) / (up_amount / down_amount)
    END AS trin,
    CASE
        WHEN n_down = 0 OR up_amount <= 0 OR down_amount <= 0 THEN 'na_zero_denom'
        ELSE 'ok'
    END AS trin_status,
    total_amount / AVG(total_amount) OVER (
        PARTITION BY universe ORDER BY trade_date ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING
    ) AS vol_ratio_5d,
    total_amount / AVG(total_amount) OVER (
        PARTITION BY universe ORDER BY trade_date ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING
    ) AS vol_ratio_20d,
    total_amount / AVG(total_amount) OVER (
        PARTITION BY universe ORDER BY trade_date ROWS BETWEEN 60 PRECEDING AND 1 PRECEDING
    ) AS vol_ratio_60d
FROM daily_agg
ORDER BY universe, trade_date;
```

### 7.2 L2 体检表判定规则与四句话自动失效状态机

```mermaid
stateDiagram-v2
    [*] --> CheckCoverage: 生成 L2 体检快照
    CheckCoverage --> ObserveOnly: valid_count < 4 (覆盖率不足)
    CheckCoverage --> MajorityConsensus: valid_count >= 4 且某单一方向 >= 4
    CheckCoverage --> Divergent: valid_count >= 4 且无任一方向 >= 4

    ObserveOnly --> ActiveAudit: 写入四句话审计记录 (lifecycle=active)
    MajorityConsensus --> ActiveAudit: 写入四句话审计记录 (lifecycle=active)
    Divergent --> ActiveAudit: 写入四句话审计记录 (lifecycle=active)

    ActiveAudit --> Invalidated: 触发自动失效条件
    ActiveAudit --> Expired: 超过 horizon_days_max (180天)
    Invalidated --> [*]: 必须生成新快照并重做记录
    Expired --> [*]: 到期归档
```

**自动失效触发器（每次 `bruce checkup` 或 `bruce sync` 后自动评估现有 `active` 记录）**：
1. 原状态为 `分歧` 或 `仅观察`，但新快照补齐数据后出现 `>= 4` 项同向（转为 `多数一致`）；
2. 原状态为 `多数一致(X)`，但新快照的同向项数跌破 4 项（转为 `分歧`）或反转为另一方向；
3. 原快照某项关键数据 `as_of_date` 更新导致其枚举评级发生跳变（如 `偏低` $\rightarrow$ `中性`/`偏高`）；
4. 当前日期超过记录的 `horizon_days_max`（最长半年）。

### 7.3 L89 额价差十年实证检验方案（Phase 1 内置命令 `bruce verify-l89`）

针对方法论审校批注 #6（原字幕 L89 称“额价差为负一般是小票普跌、权重不动”，而代数上 $\text{Spread} = B(\bar{v}_{\text{涨}}/\bar{v}-1) < 0 \iff \bar{v}_{\text{涨}} < \bar{v}$），Phase 1 直接在 10 年全 A 数据上输出可复现的统计报告：
1. **分布刻画**：输出 2016–2026 年 `amount_price_spread` 的均值、标准差、P1/P5/P10/P50/P90/P95/P99 分位（`all_a` 与 `sh_sz` 双口径）；
2. **极端负值切片（Bottom 5% & Bottom 20 交易日）**：统计当日大盘股（成交额前 10% 或前 300 只）与中小盘股（后 70%）的涨跌家数比、平均涨跌幅与成交额占比，直接验证极端负值究竟是“大票砸盘/小票普涨”还是“小票普跌、权重不动”；
3. **极端正值切片（Top 5% & Top 20 交易日）**：验证“权重拉抬/少数大票吸金的假红日”；
4. **共线性严密验证**：统计全样本中 `(amount_price_spread > 0) == (trin < 1)` 的一致率（剔除平盘后的理论一致率为 100%，含平盘时的微小偏差率）以及两者的 Spearman 秩相关系数。

---

## 8. CLI 命令面与单文件离线 HTML 看板设计

### 8.1 CLI 命令清单（`bruce`）

| 命令 | 阶段 | 职责 |
| :--- | :---: | :--- |
| `bruce doctor` | P1 | 检查 Python 3.11、Node 24 CLI、`market.duckdb` 只读可读、`bruce.duckdb` 迁移状态、`credentials.env` 权限（绝不打印 Key） |
| `bruce sync --scope <l3\|futures\|options\|l1\|l2\|all>` | P1/P2 | 分层同步数据：`l3` 调用 `hithink-finance data sync`；`futures`/`options` 调用 `HithinkRestAdapter`；`l1`/`l2` 调用公开宏观测源 |
| `bruce calc --layer <l1\|l2\|l3\|all>` | P1/P2 | 从原始表与只读挂载的 `fuyao_raw` 重算/增量计算派生指标表 |
| `bruce verify-l89 [--universe sh_sz\|all_a]` | P1 | 执行 L89 额价差十年实证分析，导出 Markdown 报告与极端切片 CSV 到 `output/research/` |
| `bruce checkup [--date YYYY-MM-DD] [--commit-audit]` | P2 | 生成 L2 禁打分体检表（终端彩色表格），校验活跃审计记录是否失效，可选写入新四句话记录 |
| `bruce audit list\|check` | P2 | 查看历史四句话审计记录及失效状态变化 |
| `bruce report [--date YYYY-MM-DD] [--open]` | P1/P2 | 生成零外部 CDN 依赖的单文件离线 HTML 看板至 `output/reports/` |
| `bruce backtest --strategy <preset>` | P3 | 运行多层级历史前瞻收益/最大回撤回测与 19 只 ETF 池标定 |

### 8.2 单文件离线 HTML 看板规范

- **零外部网络依赖**：样式与图表（纯内联 SVG / 轻量 Canvas）全部内嵌单文件，双击即可离线打开。
- **三层视觉分区**：
  1. **顶栏全局元信息**：生成时间（`Asia/Shanghai`）、数据来源署名（`同花顺金融数据 API` + 各公开源）、最新交易日、免责声明（“状态描述 ≠ 择时指令，非投资建议”）。
  2. **第一层（环境层）卡片（Phase 2 激活，Phase 1 占位标 `Phase 2`）**：估值×利率、DR007 vs 政策锚走廊、中美利差与汇率范式切换警告条。
  3. **第二层（结构层）禁打分体检表**：严格 4 列（`观察点` | `区间枚举`（红/黄/蓝/灰） | `一句话依据` | `数据截点日期`），显式展示**覆盖率 `X/6`**、**横截面跨度 `N 天`**、**一致性状态**、以及底部固定**四句话审计区块**（Phase 1 优先点亮验证一 `IF 年化基差率`）。
  4. **第三层（波动层）微观结构区（Phase 1 全量就绪）**：
     - 显式将 `广度 + 额价差 + TRIN` 归组在同一个“**价格-资金结构（计 1 个独立维度）**”卡片中，防止视觉误导重复计数；
     - 独立卡片展示 `量比（5/20/60日）` 与 `放量×广度` 四象限解读；
     - 独立分组展示 `300 期权 PCR` vs `500 期权 PCR`，各自严格拆分为 `Volume PCR` 与 `OI PCR` 两条独立曲线，标注交割周阴影；
     - 附 `L89 额价差十年分布与极端切片` 折叠研究面板。
