# Bruce Observer 分阶段实施路线与垂直切片验收清单

> **配套文档**：架构与完整 DDL 见 [ARCHITECTURE.md](file:///Volumes/External/code/analysis_A/bruce-observer/docs/ARCHITECTURE.md)；新会话启动入口见 [README.md](file:///Volumes/External/code/analysis_A/bruce-observer/README.md)。
> **拆分原则**：按垂直切片（Tracer Bullets）逐片交付，每个切片完成后均需通过独立单测与实盘数据端到端验收，避免一次性铺摊子。

---

## 阶段总览

| 阶段 | 核心交付物 | 外部依赖 | 预计工作量 | 里程碑出口 |
| :--- | :--- | :--- | :--- | :--- |
| **Phase 1（MVP）** | 工程脚手架 + 双库只读隔离 + 10 年 L3 微观结构 + L89 十年实证 + IF 年化基差率 + 300/500 期权 PCR + 离线 HTML 看板 | **零外部数据源**（100% 复用本地 `market.duckdb` + 已登录同花顺 API） | 6 个切片 | `bruce report` 产出完整可用看板，`bruce verify-l89` 给出十年实证结论 |
| **Phase 2（全框架）** | 公开宏观/港股/ETF 份额/国家队采集器 + L1 环境层引擎 + L2 禁打分体检表 + 四句话自动失效状态机 + 三层看板升级 | 公开免费数据源（AkShare / 中债 / 货币网 / FRED / 上深交所 / 巨潮） | 4 个切片 | `bruce checkup --commit-audit` 生成标准四句话体检报告并支持自动失效 |
| **Phase 3（实证与自动化）** | 19 只宽基 ETF 池与速率公式标定 + 10 年多层级前瞻回测 + 分层定时调度（日/周/双周） | 无新增 | 3 个切片 | 产出 10 年多层级胜率/赔率/回撤报告，建立无人值守分级更新 |

---

## Phase 1：MVP（零外部依赖，已完成 ✅）

### [x] Slice 1.1：工程脚手架、安全配置与 `bruce doctor`
* **目标**：建立独立的 Python 3.11 项目环境，完成非敏感配置解析、`credentials.env` 安全读取与系统自检命令。
* **创建文件**：
  * `pyproject.toml`（依赖：`duckdb`, `pandas`, `pyarrow`, `requests`, `typer`, `rich`, `jinja2`, `pyyaml`, `pytest`；入口脚本 `bruce = "bruce_observer.cli:app"`）
  * `.gitignore`（严格忽略 `.venv/`, `data/*.duckdb*`, `data/cache/`, `output/`, `.env*`）
  * `config/settings.toml`（默认配置：`market.duckdb` 路径、Node 24 CLI 路径、`fuyao.aicubes.cn` 基址、限流 QPS/重试参数）
  * `src/bruce_observer/config.py`（从 `~/Library/Application Support/hithink-finance/credentials.env` 加载 API Key；对象 `repr`/`str`/日志中**脱敏绝不输出明文**）
  * `src/bruce_observer/adapters/hithink_cli.py`（在子进程 env 中将 `/Users/zhangtc/.nvm/versions/node/v24.22.2/bin` 置于 `PATH` 首位，封装 `data status` / `data validate` / `data sync`）
  * `src/bruce_observer/cli.py`（注册 `bruce doctor`）
* **验收命令**：
  ```bash
  cd /Volumes/External/code/analysis_A/bruce-observer
  UV_LINK_MODE=copy /Users/zhangtc/.local/bin/uv venv --python /Users/zhangtc/.local/bin/python3.11 .venv
  UV_LINK_MODE=copy /Users/zhangtc/.local/bin/uv pip install --python .venv/bin/python -e ".[dev]"
  .venv/bin/bruce doctor
  ```
* **完成标准**：`bruce doctor` 全部绿灯（Python 3.11、Node 24 CLI 可执行、`market.duckdb` 只读连通且返回 5,582 只标的、`credentials.env` 权限为 `0600` 且输出中零泄露任何 Key 片段）。

---

### [x] Slice 1.2：双 DuckDB 架构初始化与只读隔离
* **目标**：落地 `sql/migrations/001_init_core.sql` 与自动迁移引擎，确保 `bruce.duckdb` 可安全只读挂载 `market.duckdb`。
* **创建文件**：
  * `sql/migrations/001_init_core.sql`（按 [ARCHITECTURE.md 第 5.2 节](file:///Volumes/External/code/analysis_A/bruce-observer/docs/ARCHITECTURE.md#L189-L365) 建表）
  * `src/bruce_observer/db.py`（`BruceDB` 上下文管理器：打开 `data/bruce.duckdb`、`ATTACH ... AS fuyao_raw (READ_ONLY)`、按序幂等执行 `sql/migrations/*.sql`）
  * `tests/test_db_isolation.py`（测试对 `fuyao_raw` 的写操作被 DuckDB 拒绝、迁移可重复执行不报错）
* **验收命令**：
  ```bash
  .venv/bin/pytest tests/test_db_isolation.py -v
  ```
* **完成标准**：`bruce.duckdb` 创建成功，迁移幂等，尝试 `INSERT INTO fuyao_raw.raw_kline_daily` 必抛出只读异常。

---

### [x] Slice 1.3：L3 十年全市场微观结构引擎 + L89 实证校验
* **目标**：基于 `fuyao_raw.v_daily_hfq` 毫秒级算出 2016–2026 十年日频 L3 四项指标（广度、额价差、TRIN、5/20/60 日量比），并运行 L89 实证报告。
* **创建文件**：
  * `sql/queries/l3_market_microstructure.sql`（按 [ARCHITECTURE.md 第 7.1 节](file:///Volumes/External/code/analysis_A/bruce-observer/docs/ARCHITECTURE.md#L534-L609) 实现 `all_a` / `sh_sz` 双口径）
  * `sql/queries/l89_empirical_validation.sql`（统计十年额价差分布、极端正/负 Top 20 日的大盘前 10% vs 中小盘后 70% 涨跌与成交结构、`(Spread > 0) == (TRIN < 1)` 一致率与 Spearman 相关系数）
  * `src/bruce_observer/engines/l3_microstructure.py`（写入 `calc_l3_market_daily`，合并广度/额价差/TRIN 为单维度标签 `breadth_spread_trin_regime`，并强制 TRIN 零分母为 `NULL`）
  * `src/bruce_observer/engines/research.py`（生成 `output/research/l89_validation_report.md` 与 `l89_extreme_days.csv`）
  * `tests/test_l3_math.py`（合成测试集验证：① 除权日不产生假跌；② 忽略平盘时 `Spread > 0 <=> TRIN < 1` 严格成立；③ 全涨/全跌日 `trin is None` 且 `trin_status == 'na_zero_denom'`；④ 平盘浮点精度容差）
* **验收命令**：
  ```bash
  .venv/bin/pytest tests/test_l3_math.py -v
  .venv/bin/bruce calc --layer l3
  .venv/bin/bruce verify-l89 --universe sh_sz
  ```
* **完成标准**：`calc_l3_market_daily` 落盘约 `2,427 * 2` 行（首日无前收自然跳过），计算耗时 `< 5 秒`；`output/research/l89_validation_report.md` 清晰给出 L89 假说的十年实证判定。

---

### [x] Slice 1.4：`HithinkRestAdapter` 与 IF 股指期货年化基差率模块
* **目标**：实现带限流退避与本地缓存的同花顺 REST 客户端，打通 L2 验证一（IF 年化基差率，含近月/次月/季月合约）。
* **创建文件**：
  * `src/bruce_observer/adapters/base.py`（统一 `AdapterResult` 数据类）
  * `src/bruce_observer/adapters/hithink_rest.py`（直连 `https://fuyao.aicubes.cn`，Header `X-api-key`，令牌桶限流 + `code == 4001` / HTTP 429/5xx 指数退避重试 + `data/cache/` 落盘缓存；实现分页 `list_futures_contracts`、`get_futures_basis_latest`、`get_futures_basis_history`、`get_futures_daily`、`get_index_daily`、`list_options_contracts`、`get_options_contract_detail`、`get_options_daily`）
  * `src/bruce_observer/engines/l2_futures_basis.py`（同步 `IF` 合约目录 + `000300.SH` 指数日线 + `IF` 活跃合约日线与基差；按 `((S - F)/S) * (365.0 / dte)` 计算**贴水为正**的年化基差率；标记 `is_dividend_season`（5–8 月）与 `is_near_expiry`（`dte <= 5`））
  * `tests/test_futures_basis.py`（覆盖方法论原文两道验算例题：`DTE=5, 贴水 0.3% -> 21.9%`、`DTE=90, 贴水 0.9% -> 3.65%`；覆盖 `DTE <= 0 -> NULL` 与 5–8 月分红标记）
* **验收命令**：
  ```bash
  .venv/bin/pytest tests/test_futures_basis.py -v
  .venv/bin/bruce sync --scope futures
  .venv/bin/bruce calc --layer l2
  ```
* **完成标准**：`calc_l2_if_basis_daily` 成功落盘近月/次月/季月 IF 合约的年化基差率，符号与方法论完全一致，API 错误或限流时自动退避且不中断已落盘缓存。

---

### [x] Slice 1.5：300 / 500 期权 PCR 模块（品种隔离 + Volume/OI 隔离）
* **目标**：同步活跃期权合约并计算 300 体系（`IO` 中金所沪深 300 股指期权、`510300O` 上交所 300ETF 期权）与 500 体系（`510500O` 上交所 500ETF 期权）的日频 Volume PCR 与 OI PCR。
* **创建文件**：
  * `src/bruce_observer/engines/l3_options_pcr.py`：
    * 合约目录整页同步后本地过滤目标品种（默认 `IO`、`510300O`、`510500O`）及当期未到期活跃合约（`list_date <= trade_date <= last_trade_date`）；
    * 规则解析 `option_type`（`-C-`/`-P-` 或 `购`/`沽`），仅对未知合约调 `detail` API 兜底并缓存；
    * 按合约批量拉取近 N 日 `options daily`（利用 `open_interest` 字段），已缓存历史日期不重复请求；
    * 按 `(trade_date, variety_code)` 汇总输出 `volume_pcr`、`oi_pcr`、5 日均线、`coverage_ratio` 与 `is_expiry_week`。
  * `tests/test_options_pcr.py`（验证 300 与 500 绝不混算、Volume 与 OI 绝不混算、Call/Put 规则解析覆盖中金所与上深交所命名、`call_volume == 0 -> NULL`）
* **验收命令**：
  ```bash
  .venv/bin/pytest tests/test_options_pcr.py -v
  .venv/bin/bruce sync --scope options --days 30
  .venv/bin/bruce calc --layer l3
  ```
* **完成标准**：`calc_l3_options_pcr_daily` 成功落盘近 30 日 `IO`、`510300O`、`510500O` 的双口径 PCR，覆盖率 `>= 0.95`，全程未触发未恢复的 `4001` 限流错误。

---

### [x] Slice 1.6：Phase 1 单文件离线 HTML 看板与端到端冒烟
* **目标**：输出零外部 CDN 依赖、可直接浏览器打开的 Phase 1 离线看板，完整展示 L3 全部 5 项指标（含共线性单维分组）、IF 年化基差率与 L89 十年实证结果。
* **创建文件**：
  * `src/bruce_observer/reporting/html_dashboard.py`
  * `src/bruce_observer/reporting/templates/dashboard.html.j2`
* **验收命令**：
  ```bash
  .venv/bin/bruce report --open
  ```
* **完成标准**：生成 `output/reports/bruce_dashboard_YYYY-MM-DD.html`（离线可开、无外链 CDN、无明文 API Key、标注“同花顺金融数据 API”与“非投资建议”），视觉上 L3 广度/额价差/TRIN 合并为 1 维卡片、300/500 与 Volume/OI PCR 分图呈现、L1/L2 未接入项明确标灰为 `N/A（Phase 2 待接入）`。

---

## Phase 2：公开免费数据源 + L1 环境层 + L2 禁打分体检表与审计日志（已完成 ✅）

### [x] Slice 2.1：公开免费数据源连通性探针与适配器基座
* **验收结果（2026-12-18 实盘通过）**：`002_l1_l2_schema.sql` 迁移生效，`bruce probe --layer all` 对 L1 8 条 + L2 11 条共 **19 / 19 序列全部 PASS**（含央行官网 `125475` 一手每日 OMO 公告解析与顺延工作日轧差），`test_public_adapters.py` 6/6 PASS，全库单测 25/25 PASS；同时完成 `config/policy_rate_anchors.yaml` 11 个 2020–2026 央行官方政策锚版本建档。
* **目标**：在 `.venv` 中引入 `akshare` 等免费公开源，编写带超时/重试/Fail-Closed 的健康探针，实测并锁死每条宏观/结构序列的可用接口与字段映射。
* **涉及数据源**：
  * 中债 10Y & 美债 10Y（中债官网 / AkShare `bond_zh_us_rate` / FRED `DGS10`）
  * DR007、1Y AAA NCD、央行 OMO 净投放（中国货币网 / AkShare）
  * USDCNH & 香港 CNH HIBOR（东方财富 / TMA / AkShare）
  * 沪深 300 PE、全市场等权/加权 PE、总市值/TTM GDP（中证指数 / 国家统计局 / AkShare + 同花顺 `valuation snapshot` 日增）
  * 国家队季报十大股东持仓（巨潮资讯 / 东方财富季报汇总）
  * 宽基 ETF 每日原始份额（上交所/深交所官网公开表）+ 同花顺 `fund dividends`
  * 恒生指数 & 恒生科技日线（AkShare / 东方财富）
* **验收标准**：建立 `sql/migrations/002_l1_l2_schema.sql`，对所有 10+ 序列完成一次真实拉取验证，任一接口失败时写入 `etl_runs(status='failed')` 且保持 `NULL`，不阻断其他序列。

### [x] Slice 2.2：L1 环境层引擎与政策利率锚版本表
* **验收结果（2026-12-21 实盘通过）**：落地 [l1_environment.py](file:///Volumes/External/code/analysis_A/bruce-observer/src/bruce_observer/engines/l1_environment.py)、[test_l1_environment.py](file:///Volumes/External/code/analysis_A/bruce-observer/tests/test_l1_environment.py)（8/8 PASS，全库 33/33 PASS）与 `bruce calc --layer l1`；幂等装载 11 版政策锚至 `ref_policy_rate_anchors`，`calc_l1_environment` 实盘落盘 3,637 行（`2013-03-22 ~ 2026-12-18`，2.31s），并处理了 `hs300_pe_ttm` 历史月频+近期日频混频去偏与 `2026-11-02` 隔夜 `1.25%` 锚切换。
* **目标**：维护 `config/policy_rate_anchors.yaml`（精确记录 7D OMO 调整日及 2024-07 起临时正逆回购 `-20bp/+50bp` 走廊），实现 `engines/l1_environment.py`。
* **核心产出**：`calc_l1_environment` 表（含沪深 300 5Y/10Y PE 分位、10Y 国债 60D 趋势、DR007 相对政策锚 bp 与触及走廊上限天数、中美利差与 `fx_regime_shift_flag` 2025-04 范式切换提醒、最终环境定性 `偏松 / 紧平衡 / 偏紧 / 数据不足`）。

### [x] Slice 2.3：L2 三锚 + 三验证数据管线与双因子 ERP 拆解
* **验收结果（2026-12-21 实盘通过）**：落地迁移 [003_l2_derived_tables.sql](file:///Volumes/External/code/analysis_A/bruce-observer/sql/migrations/003_l2_derived_tables.sql)、[l2_structure.py](file:///Volumes/External/code/analysis_A/bruce-observer/src/bruce_observer/engines/l2_structure.py) 与 [test_l2_structure.py](file:///Volumes/External/code/analysis_A/bruce-observer/tests/test_l2_structure.py)（8/8 PASS，全库 41/41 PASS）；上交所 13 只旗舰 ETF 增量回补至 45 交易日（共 597 行，19/19 池最新覆盖 100%），`bruce calc --layer l2` 实盘 1.98s 完成全部六项计算（锚一估值 352 行、锚二 ERP 150 行、锚三国家队 15 季、验证一 IF 基差 227 行、验证二 ETF 速率 45 行、验证三港股趋势 3,282 行），三项核心防坑单测全部锁死。
* **目标**：补齐 L2 剩余 5 项（锚一总市值/GDP+等权 PE、锚二 ERP 及盈利/利率双因子拆解与 `均值±2σ` 轨、锚三汇金+证金持股数量与占总股本比例、验证二 ETF 清洗份额初版、验证三恒指/恒科中期趋势）。
* **核心防坑验收**：
  * 国家队单测验证“股价翻倍但持股不变 $\rightarrow$ 变动为 0”；
  * ERP 单测验证“轨内（$-2\sigma \le \text{ERP} \le +2\sigma$）强制输出 `中性`”；
  * ETF 份额清洗单测验证“1 拆 2 拆分日份额翻倍不产生虚假净流入”。

### [x] Slice 2.4：L2 禁打分体检表引擎、四句话审计状态机与看板升级
* **验收结果（2026-12-21 实盘通过）**：落地 [l2_checkup.py](file:///Volumes/External/code/analysis_A/bruce-observer/src/bruce_observer/engines/l2_checkup.py)、[test_l2_checkup.py](file:///Volumes/External/code/analysis_A/bruce-observer/tests/test_l2_checkup.py)（5/5 PASS，全库 47/47 PASS）、`bruce checkup [--commit-audit]` / `bruce audit list|check` 与三层离线看板升级（[html_dashboard.py](file:///Volumes/External/code/analysis_A/bruce-observer/src/bruce_observer/reporting/html_dashboard.py) + [dashboard.html.j2](file:///Volumes/External/code/analysis_A/bruce-observer/src/bruce_observer/reporting/templates/dashboard.html.j2)）；实盘生成 `6/6` 体检快照（`多数一致(中性)`、横截面跨度 `79 天`）、签发首条 `active` 四句话审计记录，并产出 149.3 KB 零 CDN 零泄露三层离线 HTML 看板。
* **目标**：实现 `engines/l2_checkup.py` 与 `bruce checkup` / `bruce audit` 命令，升级 HTML 看板为完整三层视图。
* **核心单测（`tests/test_l2_checkup.py`）**：
  1. 校验数据结构中不存在任何 `score` / 数值打分字段；
  2. 覆盖率 `3/6` 时强制输出 `仅观察(覆盖不足)`；
  3. 6 项为 `3 偏低 / 2 中性 / 1 偏高` 时强制输出 `分歧`（复现方法论 11 月中旬案例）；
  4. 补齐数据变为 `4 偏低 / 1 中性 / 1 偏高` 时自动将旧 `active` 四句话记录置为 `invalidated` 并写入原因；
  5. 正确计算并高亮 `cross_section_span_days`（横截面日期跨度）。

---

## Phase 3：参数标定、十年多层级回测与分级自动化（已完成 ✅）

### [x] Slice 3.1：19 只宽基 ETF 代表池与份额变化速率公式标定
* **验收结果（2026-12-21 实盘通过）**：落地 [etf_pool_19.yaml](file:///Volumes/External/code/analysis_A/bruce-observer/config/etf_pool_19.yaml)（19 只旗舰宽基覆盖 7 大家族，以 8.98 亿份 `510100.SH` 替换 1.02 亿份 `510710.SH`）、[etf_calibration.py](file:///Volumes/External/code/analysis_A/bruce-observer/src/bruce_observer/engines/etf_calibration.py)、[test_etf_calibration.py](file:///Volumes/External/code/analysis_A/bruce-observer/tests/test_etf_calibration.py)（4/4 PASS，全库 51/51 PASS）及 `bruce calibrate-etf`；实盘增量回补 2021–2026 上深交所官方日频份额（**24,150 行 / 1,445 交易日 / 0 失败日**）及 2015+ 沪深 300 基准（2,907 行），在 36 组网格上证实数据清洗（拦截 33 起拆分/联接跳变，最大原始跳变 150.8%）使推荐参数（`family_balanced / 5D / ±2.0σ`）的 60D 逆向利差由 `-1.46%` 跃升至 **`+2.28%`**（120D 逆向利差 **`+6.70%`**），并落盘 `output/research/etf_pool_19_calibration_report.md` 与 `calibrated_v1` 配置。
* **目标**：按规模与流动性构建覆盖沪深 300 / 中证 500 / 中证 1000 / 上证 50 / 创业板 / 科创 50 / 中证 A500 的 19 只代表池（`config/etf_pool_19.yaml`），在 2021–2026 历史数据上对比清洗拆分/联接转换前后的逆向指示效度，确定最优平滑窗口与上下轨参数。

### [x] Slice 3.2：十年多层级前瞻收益与回撤实证回测
* **验收结果（2026-12-21 实盘通过）**：落地迁移 [004_research_views.sql](file:///Volumes/External/code/analysis_A/bruce-observer/sql/migrations/004_research_views.sql)（基于 `ASOF LEFT JOIN` 严格按 `published_at` / `disclosure_deadline` 对齐）、[backtest.py](file:///Volumes/External/code/analysis_A/bruce-observer/src/bruce_observer/engines/backtest.py)、[test_backtest.py](file:///Volumes/External/code/analysis_A/bruce-observer/tests/test_backtest.py)（3/3 PASS，全库 54/54 PASS）与 `bruce backtest`；在 2016-01-04 ~ 2026-12-18 共 2,663 个交易日实盘回测（耗时 `0.05s`）产出 [multilayer_backtest_report.md](file:///Volumes/External/code/analysis_A/bruce-observer/output/research/multilayer_backtest_report.md) 与两张明细 CSV：`L1 偏松 + L2 偏低` 严格 4/6 前瞻 60D **`+10.95%`**（胜率 100% / 均回撤 `-3.64%`）、十年零冲突共振 20 波段前瞻 60D **`+8.50%`**（胜率 `70.4%`，较仅 L1 偏松单层基线 `+1.15%` 提升 `+7.35pp`）；L3 极端假红 122 日/85 事件在 5D 内额价差回归 `-12.05pp`、广度回升 `+24.92pp`，且在 L1 偏松 vs 非偏松相位下表现分化显著。
* **目标**：实现 `bruce backtest`，严格按 `published_at` / `disclosure_deadline` 对齐（杜绝财报前视偏差），统计以下组合在过去 10 年的前瞻 60 交易日（3M）与 120 交易日（6M）收益分布、胜率与最大回撤：
  * `L1 偏松 + L2 多数一致(偏低)`
  * `L1 偏紧 + L2 多数一致(偏高)`
  * `L3 极端假红（高额价差 + 窄广度 + 放量）` 在 5–10 交易日内的均值回归特征

### [x] Slice 3.3：分级定时调度与可观测性
* **验收结果（2026-12-21 实盘通过）**：落地 [ops/scheduler.py](file:///Volumes/External/code/analysis_A/bruce-observer/src/bruce_observer/ops/scheduler.py)、[test_ops_scheduler.py](file:///Volumes/External/code/analysis_A/bruce-observer/tests/test_ops_scheduler.py)（3/3 PASS，全库 **57 / 57 PASS**）与 `bruce health [--json]` / `bruce run-pipeline --tier daily|weekly|biweekly [--dry-run] [--force]` / `bruce schedule export [--install]`；实现 `fcntl.flock` 进程互斥防重入、周末交易日守卫、脱敏 JSONL 审计日志（`data/logs/pipeline_runs.jsonl`）与 L2 四句话自动失效 `ACTION_REQUIRED` 告警；非侵入导出 3 份零密钥 macOS `launchd` 模板至 `scripts/launchd/com.bruceobserver.{daily,weekly,biweekly}.plist`；`bruce health` 实盘验收 `OVERALL STATUS: HEALTHY`（9/9 派生表均在 SLA 内、活跃审计 `l2aud_20261218_adc9f2d1`、0 条近期 ETL 失败），`bruce doctor` 5/5 PASS。
* **目标**：按三层周期配置非侵入定时运行脚本（macOS `launchd` 或 `/schedule` 自动化）：
  * **日频（每个交易日 16:30）**：`bruce sync --scope l3,futures,options && bruce calc --layer l3 && bruce report`
  * **周频（每周六 10:00）**：`bruce sync --scope l1 && bruce calc --layer l1`
  * **双周/月末**：`bruce sync --scope l2 && bruce calc --layer l2 && bruce checkup`（若触发旧审计记录失效则高亮提醒人工复核并签发新四句话记录）。

---

## 工程风险与避坑备忘录（新会话必读）

| # | 风险 / 已实测雷区 | 预防措施 |
| :-: | :--- | :--- |
| 1 | `market.duckdb` 的 `v_daily.prev_close` 100% 为 NULL | L3 涨跌一律用 `v_daily_hfq` + `LAG(close)` + `1e-9` 平盘容差，严禁读 `prev_close` |
| 2 | `market.duckdb` 与 Python `marketdb` 物理 schema 不一致 | 永远只读挂载 CLI 的 `market.duckdb`，写入只走 `bruce.duckdb`；日线同步只调 `hithink-finance data sync` |
| 3 | 同花顺期货基差 `close_basis = F - S` 与布鲁斯公式 `S - F` 反号 | 派生层统一显式以 `(S - F)/S * 365 / dte` 计算，贴水为正，单测锁死 21.9% 与 3.65% 案例 |
| 4 | 期权合约列表不返回 `option_type`，逐个调 `detail` 易触发 `4001` 限流 | 先规则解析 `ticker`/`name`（`-C-`/`-P-`、`购`/`沽`），仅未知合约兜底调 `detail` 并持久化到 `dim_options_contract` |
| 5 | `etf-flow/net-inflow-historical` 属端内专用不可用 | Phase 2 改采上深交所官网 ETF 每日公开份额 + 同花顺 `fund dividends` 清洗 |
| 6 | 默认 Shell 的 `node` 是 v20、`python3` 是 3.9 | CLI 包装器强制前置 `/Users/zhangtc/.nvm/versions/node/v24.22.2/bin`；Python 统一用 `.venv/bin/python`（3.11.15） |
| 7 | 跨会话误把 API Key 打印到终端、日志或 HTML | `config.py` 只读 `credentials.env`，严禁 `print`/日志输出 key；HTML 生成前做 regex 防泄露断言（禁止出现 `sk-fuyao-`） |
| 8 | 同花顺 `contracts/list` 实盘省略 `total` 字段导致翻页截断 | 分页必须按 `len(items) < page_size` 终止，并按 `thscode` 去重（已覆盖期货 1,167 条、期权 26,920 条） |
| 9 | 期权目录中大商所铁矿石/豆粕的 `variety_code` 也叫 `IO` / `MO` | `l3_options_pcr.py` 强制联合白名单校验 `(variety_code, exchange_code, thscode后缀)`，彻底拦截商品期权 |
| 10 | 东方财富 `push2` 易触发 IP 限流（`Push2RateLimitError`） | 避开 `push2`，改用 `datacenter-web` / 新浪财经（USDCNH、恒指/恒科）/ CFETS / 中债官网 / 上深交所 / 人行官网直连 |
| 11 | `ak.stock_summary_szse()` 无参默认日期写死为 `'20240830'` 且单位为元 | 提取 `stock_summary_sse()` 的 `报告时间` 传参给深交所并 `÷ 1e8` 换算为亿元，保证沪深 100% 同日同单位对齐 |
| 12 | `2026-11-02` 央行日常逆回购政策锚由 7 天 `1.40%` 切换为隔夜 `1.25%` | 固化于 `config/policy_rate_anchors.yaml`（［2026］第13号），临时正逆回购走廊同步移至 `[1.05%, 1.75%]`，严禁沿用旧 1.40% 基准 |
| 13 | `hs300_pe_ttm` 实盘为“历史月频（乐咕）+ 近期日频（中证）”混频序列 | `compute_rolling_pe_percentile` 当窗口中位间隔 `> 5` 天时按自然月归并（每月取最新观测），避免近期日频样本获得 ~20x 权重扭曲分位 |
| 14 | DuckDB 2.0 `ON CONFLICT DO UPDATE SET` 中不能直接写 `CURRENT_TIMESTAMP` | 统一使用 `EXCLUDED.ingested_at`，避免 DuckDB 将 `CURRENT_TIMESTAMP` 误绑定为表列名 |
| 15 | 国家队十大股东源表存在跨季披露家数骤降（“挤出前十大”或源表截口差异） | `calc_l2_national_team_quarterly` 以同标的交集持股数量环比与 4 季变动为主判据，绝不使用市值或家数，家数骤降 >40% 时自动触发 `coverage_drop_warning` |
