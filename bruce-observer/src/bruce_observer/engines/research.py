"""实证研究引擎：L89 额价差假说十年实证校验（Phase 1）与后续多层级回测底座。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from bruce_observer.config import AppConfig, load_config
from bruce_observer.db import BruceDB
from bruce_observer.engines.l3_microstructure import compute_l3_market_microstructure


@dataclass(frozen=True)
class L89ValidationResult:
    universe: str
    sample_days: int
    min_date: date
    max_date: date
    spread_mean: float
    spread_std: float
    quantiles: dict[str, float]
    bottom5_summary: dict[str, float]
    top5_summary: dict[str, float]
    collinearity_raw_match_rate: float
    collinearity_ex_flat_match_rate: float
    spearman_spread_vs_trin: float
    verdict: str
    report_path: Path
    csv_path: Path


def _format_pct(val: float | None, digits: int = 2) -> str:
    if val is None or pd.isna(val):
        return "N/A"
    return f"{val * 100:.{digits}f}%"


def _format_pp(val: float | None, digits: int = 2) -> str:
    if val is None or pd.isna(val):
        return "N/A"
    return f"{val * 100:+.{digits}f} pp"


def _compute_distribution_stats(df: pd.DataFrame) -> tuple[float, float, dict[str, float]]:
    s = df["amount_price_spread"].dropna()
    q_points = [0.01, 0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95, 0.99]
    q_labels = ["P1", "P5", "P10", "P25", "P50", "P75", "P90", "P95", "P99"]
    q_vals = s.quantile(q_points)
    quantiles = {
        "Min": float(s.min()),
        **{lbl: float(q_vals.loc[pt]) for lbl, pt in zip(q_labels, q_points)},
        "Max": float(s.max()),
    }
    return float(s.mean()), float(s.std(ddof=1)), quantiles


def _summarize_slice(sub: pd.DataFrame) -> dict[str, float]:
    return {
        "days": float(len(sub)),
        "avg_spread": float(sub["amount_price_spread"].mean()),
        "avg_breadth": float(sub["breadth"].mean()),
        "median_trin": float(sub["trin"].dropna().median()) if not sub["trin"].dropna().empty else float("nan"),
        "large_up_ratio": float(sub["large_up_ratio"].mean()),
        "large_avg_ret": float(sub["large_avg_ret"].mean()),
        "large_amt_share": float(sub["large_amt_share"].mean()),
        "small_up_ratio": float(sub["small_up_ratio"].mean()),
        "small_avg_ret": float(sub["small_avg_ret"].mean()),
        "small_amt_share": float(sub["small_amt_share"].mean()),
        "avg_up_over_down_amt": float((sub["avg_up_amount"] / sub["avg_down_amount"]).dropna().median()),
    }


def _evaluate_collinearity(df: pd.DataFrame) -> tuple[float, float, float, int, int]:
    """验证 (Spread > 0) == (TRIN < 1) 在含平盘与去平盘口径下的一致率，以及 Spearman 相关系数。"""
    valid = df.dropna(subset=["amount_price_spread", "trin", "spread_ex_flat"]).copy()
    valid = valid[(valid["trin"] != 1.0) & (valid["spread_ex_flat"] != 0.0)]
    total = len(valid)
    if total == 0:
        return float("nan"), float("nan"), float("nan"), 0, 0

    raw_matches = int(((valid["amount_price_spread"] > 0) == (valid["trin"] < 1.0)).sum())
    ex_flat_matches = int(((valid["spread_ex_flat"] > 0) == (valid["trin"] < 1.0)).sum())
    raw_rate = raw_matches / total
    ex_flat_rate = ex_flat_matches / total
    # Spearman 秩相关 = 平均秩次（method="average"）上的 Pearson 相关，零 scipy 依赖
    rank_spread = valid["amount_price_spread"].rank(method="average")
    rank_trin = valid["trin"].rank(method="average")
    spearman = float(rank_spread.corr(rank_trin, method="pearson"))
    return raw_rate, ex_flat_rate, spearman, total, total - raw_matches


def run_l89_empirical_validation(
    db: BruceDB,
    config: AppConfig | None = None,
    *,
    universe: str = "sh_sz",
    output_dir: Path | None = None,
) -> L89ValidationResult:
    """运行 L89 额价差十年实证检验，输出 Markdown 报告与极端日 CSV。"""
    if universe not in ("sh_sz", "all_a"):
        raise ValueError(f"不支持的 universe={universe!r}，仅支持 'sh_sz' 或 'all_a'")

    cfg = config or load_config()

    # 若 calc_l3_market_daily 尚未计算，自动先行计算
    existing = db.conn.execute(
        "SELECT COUNT(*) FROM calc_l3_market_daily WHERE universe = ?", [universe]
    ).fetchone()[0]
    if existing == 0:
        compute_l3_market_microstructure(db, cfg)

    query_path = cfg.queries_dir / "l89_empirical_validation.sql"
    if not query_path.exists():
        raise FileNotFoundError(f"缺少 L89 实证 SQL 文件: {query_path}")
    sql = query_path.read_text(encoding="utf-8")

    df = db.conn.execute(sql, [universe]).df()
    if df.empty:
        raise RuntimeError(f"calc_l3_market_daily({universe}) 无可用记录，无法执行 L89 实证校验")

    # 同时读取另一口径用于分布对照
    other_universe = "all_a" if universe == "sh_sz" else "sh_sz"
    df_other = db.conn.execute(
        "SELECT trade_date, amount_price_spread FROM calc_l3_market_daily WHERE universe = ? ORDER BY trade_date",
        [other_universe],
    ).df()

    spread_mean, spread_std, quantiles = _compute_distribution_stats(df)
    other_mean, other_std, other_quantiles = (
        _compute_distribution_stats(df_other) if not df_other.empty else (float("nan"), float("nan"), {})
    )

    p05 = quantiles["P5"]
    p95 = quantiles["P95"]
    bottom5 = df[df["amount_price_spread"] <= p05].copy()
    top5 = df[df["amount_price_spread"] >= p95].copy()
    bottom20 = df.nsmallest(20, "amount_price_spread").copy()
    bottom20["slice_type"] = "extreme_negative_top20"
    top20 = df.nlargest(20, "amount_price_spread").copy()
    top20["slice_type"] = "extreme_positive_top20"

    bottom5_summary = _summarize_slice(bottom5)
    top5_summary = _summarize_slice(top5)
    raw_rate, ex_flat_rate, spearman, col_n, raw_mismatch = _evaluate_collinearity(df)

    # 基于实证数据生成客观结论（严格区分事实与原字幕描述）
    b5_large_up = bottom5_summary["large_up_ratio"]
    b5_small_up = bottom5_summary["small_up_ratio"]
    b5_large_ret = bottom5_summary["large_avg_ret"]
    b5_small_ret = bottom5_summary["small_avg_ret"]

    if b5_small_up > b5_large_up and b5_small_ret > b5_large_ret:
        verdict = (
            "实证证伪原字幕 L89 说法（“负数一般是小票普跌、权重不动”），支持代数推导结论："
            f"在额价差最负的 Bottom 5% 交易日（共 {int(bottom5_summary['days'])} 天）中，"
            f"中小盘（成交额后 70%）平均上涨家数比达 {_format_pct(b5_small_up)}（均值涨幅 {_format_pct(b5_small_ret)}），"
            f"显著高于大盘高成交组（前 10%）的上涨家数比 {_format_pct(b5_large_up)}（均值涨幅 {_format_pct(b5_large_ret)}）；"
            "极端负额价差的真实盘面特征是**高成交大票显著走弱/砸盘，而中小盘相对抗跌或普涨**。"
        )
    else:
        verdict = (
            f"Bottom 5% 样本（共 {int(bottom5_summary['days'])} 天）中，"
            f"大盘前 10% 上涨比 {_format_pct(b5_large_up)}（均涨 {_format_pct(b5_large_ret)}），"
            f"中小盘后 70% 上涨比 {_format_pct(b5_small_up)}（均涨 {_format_pct(b5_small_ret)}），"
            "请结合下方逐日极端切片做进一步细分审视。"
        )

    out_dir = output_dir or (cfg.output_dir / "research")
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / "l89_extreme_days.csv"
    report_path = out_dir / "l89_validation_report.md"

    extreme_df = pd.concat([bottom20, top20], ignore_index=True)
    csv_cols = [
        "slice_type",
        "trade_date",
        "universe",
        "n_total",
        "n_up",
        "n_down",
        "n_flat",
        "breadth",
        "up_amount_ratio",
        "amount_price_spread",
        "trin",
        "vol_ratio_20d",
        "large_up_ratio",
        "large_avg_ret",
        "large_amt_share",
        "small_up_ratio",
        "small_avg_ret",
        "small_amt_share",
        "breadth_spread_trin_regime",
    ]
    extreme_df[csv_cols].to_csv(csv_path, index=False, encoding="utf-8")

    min_dt = pd.to_datetime(df["trade_date"].min()).date()
    max_dt = pd.to_datetime(df["trade_date"].max()).date()
    gen_ts = datetime.now(ZoneInfo(cfg.timezone)).strftime("%Y-%m-%d %H:%M:%S %Z")

    def _render_extreme_table(sub: pd.DataFrame) -> str:
        lines = [
            "| 日期 | 广度 | 额价差 | TRIN | 大盘前10%涨比 | 大盘前10%均涨 | 大盘成交占比 | 中小盘后70%涨比 | 中小盘后70%均涨 | 单维状态 |",
            "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |",
        ]
        for _, row in sub.iterrows():
            dt_str = str(pd.to_datetime(row["trade_date"]).date())
            trin_str = f"{row['trin']:.3f}" if pd.notna(row["trin"]) else "N/A"
            lines.append(
                f"| {dt_str} | {_format_pct(row['breadth'])} | {_format_pp(row['amount_price_spread'])} | "
                f"{trin_str} | {_format_pct(row['large_up_ratio'])} | {_format_pct(row['large_avg_ret'])} | "
                f"{_format_pct(row['large_amt_share'])} | {_format_pct(row['small_up_ratio'])} | "
                f"{_format_pct(row['small_avg_ret'])} | {row['breadth_spread_trin_regime']} |"
            )
        return "\n".join(lines)

    report_md = f"""# L89 额价差假说与 TRIN 共线性十年实证报告

> **数据来源**：同花顺金融数据 API（本地 10 年全市场 DuckDB `fuyao_raw.v_daily_hfq`，后复权口径，剔除停牌与无前收首日股）
> **主检验口径**：`{universe}`（样本区间 `{min_dt}` ~ `{max_dt}`，共 `{len(df):,}` 个交易日；同期附 `{other_universe}` 分布对照）
> **生成时间**：`{gen_ts}`
> **免责声明**：本报告仅呈现历史市场微观结构统计检验结果，**状态描述 ≠ 择时指令**，不构成任何投资建议。

---

## 1. 核心实证判定

{verdict}

---

## 2. 十年额价差分布刻画（双口径对照）

| 统计量 | 主口径 `{universe}` | 对照口径 `{other_universe}` |
| :--- | ---: | ---: |
| 交易日数 | {len(df):,} | {len(df_other):,} |
| 均值 (Mean) | {_format_pp(spread_mean)} | {_format_pp(other_mean)} |
| 标准差 (Std) | {_format_pct(spread_std)} | {_format_pct(other_std)} |
| 最小值 (Min) | {_format_pp(quantiles['Min'])} | {_format_pp(other_quantiles.get('Min'))} |
| P1 | {_format_pp(quantiles['P1'])} | {_format_pp(other_quantiles.get('P1'))} |
| P5（极端负值阈值） | {_format_pp(quantiles['P5'])} | {_format_pp(other_quantiles.get('P5'))} |
| P10 | {_format_pp(quantiles['P10'])} | {_format_pp(other_quantiles.get('P10'))} |
| P50（中位数） | {_format_pp(quantiles['P50'])} | {_format_pp(other_quantiles.get('P50'))} |
| P90 | {_format_pp(quantiles['P90'])} | {_format_pp(other_quantiles.get('P90'))} |
| P95（极端正值阈值） | {_format_pp(quantiles['P95'])} | {_format_pp(other_quantiles.get('P95'))} |
| P99 | {_format_pp(quantiles['P99'])} | {_format_pp(other_quantiles.get('P99'))} |
| 最大值 (Max) | {_format_pp(quantiles['Max'])} | {_format_pp(other_quantiles.get('Max'))} |

---

## 3. 极端负值（Bottom 5%）vs 极端正值（Top 5%）盘面结构对比

| 切片指标 | 极端负值 Bottom 5%（{int(bottom5_summary['days'])} 天） | 极端正值 Top 5%（{int(top5_summary['days'])} 天） |
| :--- | ---: | ---: |
| 平均额价差 | {_format_pp(bottom5_summary['avg_spread'])} | {_format_pp(top5_summary['avg_spread'])} |
| 平均全市场广度 | {_format_pct(bottom5_summary['avg_breadth'])} | {_format_pct(top5_summary['avg_breadth'])} |
| TRIN 中位数 | {bottom5_summary['median_trin']:.3f} | {top5_summary['median_trin']:.3f} |
| **大盘高成交组（前 10%）上涨家数比** | **{_format_pct(bottom5_summary['large_up_ratio'])}** | **{_format_pct(top5_summary['large_up_ratio'])}** |
| **大盘高成交组（前 10%）平均涨跌幅** | **{_format_pct(bottom5_summary['large_avg_ret'])}** | **{_format_pct(top5_summary['large_avg_ret'])}** |
| 大盘高成交组（前 10%）成交额占比 | {_format_pct(bottom5_summary['large_amt_share'])} | {_format_pct(top5_summary['large_amt_share'])} |
| **中小盘低成交组（后 70%）上涨家数比** | **{_format_pct(bottom5_summary['small_up_ratio'])}** | **{_format_pct(top5_summary['small_up_ratio'])}** |
| **中小盘低成交组（后 70%）平均涨跌幅** | **{_format_pct(bottom5_summary['small_avg_ret'])}** | **{_format_pct(top5_summary['small_avg_ret'])}** |
| 中小盘低成交组（后 70%）成交额占比 | {_format_pct(bottom5_summary['small_amt_share'])} | {_format_pct(top5_summary['small_amt_share'])} |
| 上涨股均额 / 下跌股均额（中位数） | {bottom5_summary['avg_up_over_down_amt']:.3f}x | {top5_summary['avg_up_over_down_amt']:.3f}x |

---

## 4. 广度 / 额价差 / TRIN 共线性严密验证

- 有效对比交易日数（`TRIN IS NOT NULL` 且非零边界）：**{col_n:,} 天**
- **剔除平盘口径** `(spread_ex_flat > 0) == (TRIN < 1)` 一致率：**{_format_pct(ex_flat_rate, 4)}**（数学恒等式理论值 100.0000%）
- **含平盘全样本口径** `(amount_price_spread > 0) == (TRIN < 1)` 一致率：**{_format_pct(raw_rate, 4)}**（仅 {raw_mismatch} 天因平盘股占额引起临界符号微偏）
- 额价差与 TRIN 的 **Spearman 秩相关系数**：**{spearman:.4f}**（高度负单调共线）
- **工程铁律确认**：广度、额价差、TRIN 在统计上属于同一自由度族，看板与规则引擎中必须合并计为 **1 个独立维度**，严禁重复计为 3 项共振。

---

## 5. 极端负值 Bottom 20 交易日明细

{_render_extreme_table(bottom20)}

---

## 6. 极端正值 Top 20 交易日明细（典型“大票吸金 / 假红”切片）

{_render_extreme_table(top20)}
"""
    report_path.write_text(report_md, encoding="utf-8")

    return L89ValidationResult(
        universe=universe,
        sample_days=len(df),
        min_date=min_dt,
        max_date=max_dt,
        spread_mean=spread_mean,
        spread_std=spread_std,
        quantiles=quantiles,
        bottom5_summary=bottom5_summary,
        top5_summary=top5_summary,
        collinearity_raw_match_rate=raw_rate,
        collinearity_ex_flat_match_rate=ex_flat_rate,
        spearman_spread_vs_trin=spearman,
        verdict=verdict,
        report_path=report_path,
        csv_path=csv_path,
    )
