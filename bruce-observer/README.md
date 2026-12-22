# Bruce Observer（布鲁斯观察法量化追踪系统）

基于 [布鲁斯观察法_方法论整理.md](file:///Volumes/External/code/analysis_A/布鲁斯观察法_方法论整理.md) 与同花顺 [Financial-API](file:///Volumes/External/code/analysis_A/Financial-API) 构建的**三层资金追踪、市场状态体检与实证研究系统**。

> **核心纪律**：**状态描述 ≠ 择时指令**。本系统不预测点位、不对结构层打分、不构成任何投资建议。

---

## 当前工程进展（截至 `2026-12-21`）

| 阶段 | 切片 | 状态 | 核心交付与验收 |
| :--- | :--- | :---: | :--- |
| **Phase 1 MVP** | Slice 1.1 ~ 1.6 | **已完成** | 工程脚手架 + 双库只读隔离 + 10 年 L3 微观结构（4,854 行 / 1.6s）+ L89 十年实证报告 + IF 年化基差率（贴水为正）+ 300/500 期权双口径 PCR（530/530 100% 覆盖）+ 零 CDN 单文件离线 HTML 看板 |
| **Phase 2 全框架** | **Slice 2.1** | **已完成** | `002_l1_l2_schema.sql` 迁移 + L1/L2 公开免费数据源适配器 + 人行官网 OMO 每日净投放直连解析（**19 / 19 序列实盘 PASS**，Fail-Closed 隔离）+ 2020–2026 央行政策利率锚版本表 [policy_rate_anchors.yaml](file:///Volumes/External/code/analysis_A/bruce-observer/config/policy_rate_anchors.yaml) |
| **Phase 2 全框架** | **Slice 2.2** | **已完成** | `engines/l1_environment.py` + `bruce calc --layer l1`：幂等装载 11 版政策利率锚（含 `2026-11-02` 隔夜 `1.25%` 锚切换）、沪深 300 PE 5Y/10Y 混频去偏分位、10Y 国债 60D 趋势、DR007 走廊触顶计数、CNH HIBOR Z-score 飙升与 `2025-04+` 汇率范式切换（实盘落盘 3,637 行，2.3s） |
| **Phase 2 全框架** | **Slice 2.3** | **已完成** | `003_l2_derived_tables.sql` + `engines/l2_structure.py` + `bruce calc --layer l2`：补齐锚一（总市值/GDP `published_at` 对齐+等权 PE）、锚二（`均值±2σ` 轨+盈利/利率双因子精确拆解）、锚三（汇金+证金同标的交集股数趋势）、验证二（19 只宽基 ETF 拆分/跳变清洗初版，实盘回补 45 交易日 597 行）与验证三（恒指/恒科中期趋势） |
| **Phase 2 全框架** | **Slice 2.4** | **已完成** | `engines/l2_checkup.py` + `bruce checkup [--commit-audit]` / `bruce audit list\|check` + 三层离线看板全面升级（L1 卡片+DR007 利率走廊 SVG+2025-04+ 汇率范式横幅、L2 全 6 项禁打分体检表+79 天截面跨度高亮+ERP ±2σ SVG+四句话审计状态机、L3 与 L89 面板，149.3 KB 零 CDN 零泄露） |
| **Phase 3 实证与自动化** | **Slice 3.1** | **已完成** | [etf_pool_19.yaml](file:///Volumes/External/code/analysis_A/bruce-observer/config/etf_pool_19.yaml)（7 大家族 19 只旗舰 ETF，以 `510100.SH` 替换原小规模 `510710.SH`）+ `engines/etf_calibration.py` + `bruce calibrate-etf`；实盘全量回补 2021–2026 六年官方日频份额（**24,150 行 / 1,445 交易日 / 0 失败日**）与 2015+ 沪深 300 基准，清洗拦截 33 起拆分/联接跳变后将 60D 逆向利差由 `-1.46%` 提升至 **`+2.28%`**（120D 利差 **`+6.70%`**），定稿 `calibrated_v1`（`family_balanced / 5D / ±2.0σ`） |
| **Phase 3 实证与自动化** | **Slice 3.2** | **已完成** | `004_research_views.sql`（Point-in-Time `ASOF JOIN` 严格按 `published_at`/`disclosure_deadline` 对齐零前视偏差）+ `engines/backtest.py` + `bruce backtest`；2016–2026 十年 2,663 日实证：`L1偏松+L2偏低` 严格 4/6 前瞻 60D **`+10.95%`**（胜率 100%，回撤 `-3.64%`）、十年零冲突共振 20 波段前瞻 60D **`+8.50%`**（胜率 `70.4%`，较单层 L1 偏松 `+1.15%` 提升 `+7.35pp`）；L3 极端假红 5D 额价差回归 `-12.05pp`、广度回归 `+24.92pp` |
| **Phase 3 实证与自动化** | **Slice 3.3** | **已完成** | `ops/scheduler.py`（`fcntl.flock` 互斥防重入、交易日守卫、脱敏 JSONL 审计日志、`ACTION_REQUIRED` 四句话失效提醒）+ `bruce health [--json]`（9 张派生表 SLA / 审计台账 / ETL 失败 / 看板与调度状态监控）+ `bruce run-pipeline`（日/周/双周分级执行）+ `bruce schedule export`（非侵入导出 3 份零密钥 macOS `launchd` XML 模板至 `scripts/launchd/`） |

> **测试回归**：`.venv/bin/pytest -v` **57 / 57 PASS**（Phase 1 ~ Phase 3 全部 **13 / 13** 垂直切片交付完成）；上游 `Financial-API/` 保持零修改。

---

## 文档导航

1. **架构、完整 DDL 与 14 指标契约**：[docs/ARCHITECTURE.md](file:///Volumes/External/code/analysis_A/bruce-observer/docs/ARCHITECTURE.md)
2. **分阶段垂直切片计划、验收清单与实盘避坑备忘**：[docs/IMPLEMENTATION_PLAN.md](file:///Volumes/External/code/analysis_A/bruce-observer/docs/IMPLEMENTATION_PLAN.md)
3. **央行政策利率锚与走廊版本表（2020–2026）**：[config/policy_rate_anchors.yaml](file:///Volumes/External/code/analysis_A/bruce-observer/config/policy_rate_anchors.yaml)

---

## 常用 CLI 命令

```bash
cd /Volumes/External/code/analysis_A/bruce-observer

# 1. 环境、只读库、迁移与凭据安全自检（零密钥泄露）
.venv/bin/bruce doctor

# 2. 同步数据（支持 l3 / futures / options / l1 / l2 / all，逗号分隔）
.venv/bin/bruce sync --scope futures,options --days 30
.venv/bin/bruce sync --scope l1,l2

# 3. 公开免费数据源 Fail-Closed 连通性探针（含人行 OMO / CFETS / 中债 / 新浪 / 东财数据中心 / 上深交所）
.venv/bin/bruce probe --layer all

# 4. 重算派生表（L1 环境层、L2 IF 年化基差率、L3 微观+PCR）
.venv/bin/bruce calc --layer l1
.venv/bin/bruce calc --layer l2
.venv/bin/bruce calc --layer l3

# 5. 运行 L2 禁打分体检表与四句话审计记录（可选签发 / 查看台账 / 失效校验）
.venv/bin/bruce checkup --commit-audit
.venv/bin/bruce audit list
.venv/bin/bruce audit check

# 6. 运行研究、标定与十年多层级回测命令
.venv/bin/bruce verify-l89 --universe sh_sz
.venv/bin/bruce calibrate-etf --start 2021-01-01 --apply
.venv/bin/bruce backtest --strategy all --start 2016-01-01

# 7. 发布只读展示库副本并启动 FastAPI + React/ECharts Web 看板
.venv/bin/bruce publish-web
.venv/bin/bruce serve --host 127.0.0.1 --port 8000

# 8. 系统可观测性健康检查、分级管线执行与非侵入 launchd 模板导出
.venv/bin/bruce health
.venv/bin/bruce run-pipeline --tier daily --dry-run
.venv/bin/bruce schedule export

# 9. 运行全套单元测试
.venv/bin/pytest -v
```

---

## 当前本地已就绪环境

* **工作区根目录**：`/Volumes/External/code/analysis_A`（`Financial-API/` 保持只读不修改）
* **同花顺本地 10 年全市场 DuckDB**（仅做 `ATTACH ... (READ_ONLY)`）：
  `/Users/zhangtc/Library/Application Support/hithink-finance/data/market.duckdb`（5,582 只 A 股，10,461,025 行，2016-12-19 ~ 2026-12-17）
* **同花顺 REST API 凭据**（权限 `0600`，严禁打印或提交）：
  `/Users/zhangtc/Library/Application Support/hithink-finance/credentials.env`
* **同花顺 Node 24 CLI**：`/Users/zhangtc/.nvm/versions/node/v24.22.2/bin/hithink-finance`（v0.2.10）
* **Python 3.11 & 独立虚拟环境**：`bruce-observer/.venv`（CPython 3.11.15，`akshare==1.20.81`，`duckdb==2.0.1`）

---

## 交付状态与运维入口

* **全阶段已完工（Phase 1 ~ Phase 3，13 / 13 切片 100% 交付）**：
  * 日常一键巡检：运行 `.venv/bin/bruce health` 查看 9 张核心派生表 SLA、四句话审计台账有效期、ETL 失败计数与看板新鲜度；
  * 分级定时调度：已导出非侵入模板至 [scripts/launchd/](file:///Volumes/External/code/analysis_A/bruce-observer/scripts/launchd)，可按需执行 `.venv/bin/bruce schedule export --install` 启用本机 macOS `launchd`（日频 16:30 / 周六 10:00 / 双周月末 10:30），或改用 `/schedule` 托管调度。
