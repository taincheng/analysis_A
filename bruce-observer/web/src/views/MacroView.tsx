import { useMemo, useState } from "react";
import type { EChartsCoreOption } from "echarts/core";
import type { MacroChartsPayload, RangeKey } from "../api/types";
import { BASE_TOOLTIP, CHART_COLORS, EChartBox } from "../components/EChartBox";

interface MacroViewProps {
  data: MacroChartsPayload;
  range: RangeKey;
  onRangeChange: (r: RangeKey) => void;
}

const RANGES: { key: RangeKey; label: string }[] = [
  { key: "6m", label: "近6月" },
  { key: "1y", label: "近1年" },
  { key: "3y", label: "近3年" },
  { key: "all", label: "全部" },
];

export function MacroView({ data, range, onRangeChange }: MacroViewProps) {
  const [showHibor, setShowHibor] = useState(false);
  const l1 = data.summary.latest;

  // 1. 银行间利率 DR007 与央行政策走廊
  const corridorOption = useMemo<EChartsCoreOption | null>(() => {
    const { dates, dr007, dr007_20d, anchor, floor, ceiling, ncd_1y_aaa } = data.corridor;
    if (dates.length < 2) return null;
    return {
      tooltip: {
        ...BASE_TOOLTIP,
        trigger: "axis",
        valueFormatter: (v: unknown) => (typeof v === "number" ? `${v.toFixed(2)}%` : "—"),
      },
      legend: { type: "scroll", top: 0, left: 0, right: 0, textStyle: { color: CHART_COLORS.slate, fontSize: 11.5 } },
      grid: { left: 48, right: 24, top: 44, bottom: 54 },
      dataZoom: [
        { type: "inside" },
        { type: "slider", height: 20, bottom: 8, borderColor: "transparent", backgroundColor: "#EFECE4" },
      ],
      xAxis: {
        type: "category",
        data: dates,
        axisLabel: { color: CHART_COLORS.slate, fontSize: 11 },
        axisLine: { lineStyle: { color: CHART_COLORS.grid } },
      },
      yAxis: {
        type: "value",
        scale: true,
        axisLabel: { formatter: "{value}%", color: CHART_COLORS.slate, fontSize: 11 },
        splitLine: { lineStyle: { color: CHART_COLORS.grid } },
      },
      series: [
        {
          name: "银行间7天利率 (DR007)",
          type: "line",
          showSymbol: false,
          data: dr007,
          lineStyle: { color: CHART_COLORS.ink, width: 2.1 },
          itemStyle: { color: CHART_COLORS.ink },
        },
        {
          name: "近20日均值",
          type: "line",
          showSymbol: false,
          data: dr007_20d,
          lineStyle: { color: CHART_COLORS.cobalt, width: 1.7 },
          itemStyle: { color: CHART_COLORS.cobalt },
        },
        {
          name: "央行政策基准",
          type: "line",
          step: "end",
          showSymbol: false,
          data: anchor,
          lineStyle: { color: CHART_COLORS.amber, width: 1.5, type: "dashed" },
        },
        {
          name: "利率走廊上限",
          type: "line",
          step: "end",
          showSymbol: false,
          data: ceiling,
          lineStyle: { color: CHART_COLORS.vermilion, width: 1.1, type: "dotted" },
        },
        {
          name: "利率走廊下限",
          type: "line",
          step: "end",
          showSymbol: false,
          data: floor,
          lineStyle: { color: CHART_COLORS.teal, width: 1.1, type: "dotted" },
        },
        {
          name: "1年期银行存单利率",
          type: "line",
          showSymbol: false,
          data: ncd_1y_aaa,
          lineStyle: { color: CHART_COLORS.plum, width: 1.4 },
        },
      ],
    };
  }, [data.corridor]);

  // 2. 资金松紧历史状态带
  const ribbonOption = useMemo<EChartsCoreOption | null>(() => {
    const { dates, regimes, plain_regimes } = data.corridor;
    if (dates.length < 2) return null;
    const colorMap: Record<string, string> = {
      偏松: CHART_COLORS.teal,
      紧平衡: CHART_COLORS.ochre,
      偏紧: CHART_COLORS.vermilion,
      数据不足: "#D1CFC7",
    };
    return {
      tooltip: {
        ...BASE_TOOLTIP,
        trigger: "axis",
        formatter: (params: unknown) => {
          const arr = Array.isArray(params) ? params : [params];
          const idx = (arr[0] as { dataIndex?: number })?.dataIndex ?? 0;
          return `<div><b>${dates[idx]}</b></div><div>资金面状态：<b>${plain_regimes[idx] ?? "—"}</b></div>`;
        },
      },
      grid: { left: 16, right: 16, top: 10, bottom: 26 },
      xAxis: {
        type: "category",
        data: dates,
        axisLabel: { color: CHART_COLORS.slate, fontSize: 11 },
        axisLine: { show: false },
        axisTick: { show: false },
      },
      yAxis: { type: "value", show: false, max: 1 },
      series: [
        {
          type: "bar",
          barCategoryGap: "0%",
          data: regimes.map((r) => ({
            value: 1,
            itemStyle: { color: colorMap[r] ?? "#D1CFC7" },
          })),
        },
      ],
    };
  }, [data.corridor]);

  // 3. 中美 10 年利差与离岸人民币汇率
  const fxOption = useMemo<EChartsCoreOption | null>(() => {
    const { dates, cn_us_spread_pct, usdcnh, cnh_hibor_1w } = data.fx;
    if (dates.length < 2) return null;
    const seriesList: Record<string, unknown>[] = [
      {
        name: "中美10年国债利差",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        data: cn_us_spread_pct,
        lineStyle: { color: CHART_COLORS.cobalt, width: 2 },
        areaStyle: { color: "rgba(34, 88, 140, 0.08)" },
      },
      {
        name: "离岸人民币汇率 (USDCNH)",
        type: "line",
        yAxisIndex: 1,
        showSymbol: false,
        data: usdcnh,
        lineStyle: { color: CHART_COLORS.vermilion, width: 2 },
      },
    ];
    if (showHibor) {
      seriesList.push({
        name: "离岸人民币1周拆借利率",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        data: cnh_hibor_1w,
        lineStyle: { color: CHART_COLORS.amber, width: 1.5, type: "dashed" },
      });
    }
    return {
      tooltip: {
        ...BASE_TOOLTIP,
        trigger: "axis",
      },
      legend: { type: "scroll", top: 0, left: 0, right: 0, textStyle: { color: CHART_COLORS.slate, fontSize: 11.5 } },
      grid: { left: 52, right: 56, top: 42, bottom: 28 },
      xAxis: {
        type: "category",
        data: dates,
        axisLabel: { color: CHART_COLORS.slate, fontSize: 11 },
        axisLine: { lineStyle: { color: CHART_COLORS.grid } },
      },
      yAxis: [
        {
          type: "value",
          scale: true,
          axisLabel: { formatter: "{value}%", color: CHART_COLORS.cobalt, fontSize: 11 },
          splitLine: { lineStyle: { color: CHART_COLORS.grid } },
        },
        {
          type: "value",
          scale: true,
          axisLabel: { color: CHART_COLORS.vermilion, fontSize: 11 },
          splitLine: { show: false },
        },
      ],
      series: seriesList,
    };
  }, [data.fx, showHibor]);

  return (
    <div className="view-stack">
      <div className="toolbar stagger stagger-1">
        <div>
          <h1 style={{ fontFamily: "var(--font-serif)", fontSize: 22 }}>钱松不松？资金面、利率与汇率环境</h1>
          <p className="card-guide" style={{ marginTop: 2 }}>
            股市的大背景看三件事：银行间借钱松不松、无风险国债利率高不高、人民币汇率稳不稳
          </p>
        </div>
        <div className="seg-group" role="group" aria-label="宏观时间范围">
          {RANGES.map((r) => (
            <button
              key={r.key}
              type="button"
              className={`seg-btn ${range === r.key ? "active" : ""}`}
              onClick={() => onRangeChange(r.key)}
            >
              {r.label}
            </button>
          ))}
        </div>
      </div>

      {/* 宏观核心数字条 */}
      {l1 && (
        <section className="grid-4 stagger stagger-1">
          <div className="kpi-tile">
            <span className="kpi-label">当前资金松紧状态</span>
            <div style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 2 }}>
              <span className={`badge ${l1.overall_regime_class}`}>{l1.overall_regime_plain}</span>
              <span className="kpi-sub num">已持续 {l1.regime_streak_days} 天</span>
            </div>
            <span className="kpi-sub num">近5日央行净投放 {l1.omo_net_5d}</span>
          </div>
          <div className="kpi-tile">
            <span className="kpi-label">银行间7天利率 (DR007)</span>
            <span className="kpi-value num">{l1.dr007}</span>
            <span className="kpi-sub num">
              基准 {l1.omo_anchor}（偏离 {l1.dr007_spread_pct} · 区间 {l1.corridor_range}）
            </span>
          </div>
          <div className="kpi-tile">
            <span className="kpi-label">10年国债利率 & 1年银行存单</span>
            <span className="kpi-value num">
              {l1.cn_10y_cgb} <span style={{ fontSize: 14, color: "var(--ink-muted)" }}>/ {l1.ncd_1y_aaa}</span>
            </span>
            <span className="kpi-sub">
              {l1.cn_10y_trend_60d}（近1月 {l1.cn10y_d20}）
            </span>
          </div>
          <div className="kpi-tile">
            <span className="kpi-label">离岸人民币 & 中美利差</span>
            <span className="kpi-value num">{l1.usdcnh}</span>
            <span className="kpi-sub num">
              中美利差 {l1.cn_us_spread_pct} · 离岸1周利率 {l1.cnh_hibor_1w}
            </span>
          </div>
        </section>
      )}

      {/* 大白话宏观要点卡片 */}
      {data.summary.points.length > 0 && (
        <section className="grid-3 stagger stagger-2">
          {data.summary.points.map((pt) => (
            <article className="card" key={pt.title} style={{ padding: "16px 18px" }}>
              <div style={{ fontWeight: 650, fontSize: 14.5, color: "var(--ink)", marginBottom: 8 }}>{pt.title}</div>
              <p style={{ fontSize: 13.5, color: "var(--ink-secondary)", lineHeight: 1.68 }}>{pt.text}</p>
            </article>
          ))}
        </section>
      )}

      {/* 资金松紧状态带 */}
      <section className="card stagger stagger-2">
        <div className="card-header">
          <div>
            <h2 className="card-title">资金松紧历史状态带</h2>
            <p className="card-guide">
              怎么看：青绿色 = 资金宽松，琥珀色 = 不松不紧，砖红色 = 资金偏紧；鼠标移动可查看任意一天状态
            </p>
          </div>
        </div>
        <EChartBox option={ribbonOption} height={92} ariaLabel="资金松紧变化条" />
      </section>

      {/* DR007 利率走廊 + 汇率 */}
      <div className="grid-2 stagger stagger-3">
        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">银行间借款利率与央行政策区间</h2>
              <p className="card-guide">怎么看：黑线贴近下限或基准附近代表资金宽裕，频繁触碰上限红虚线代表资金吃紧</p>
            </div>
          </div>
          <EChartBox option={corridorOption} height={310} ariaLabel="银行间利率与政策走廊" />
        </section>

        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">中美 10 年国债利差与离岸人民币汇率</h2>
              <p className="card-guide">
                怎么看：红线数值越低代表人民币越强势升值；出口结汇强时，即便中美利差倒挂汇率也可能偏强
              </p>
            </div>
            <button
              type="button"
              className={`pill-btn ${showHibor ? "primary" : ""}`}
              style={{ minHeight: 34, padding: "0 11px", fontSize: 12 }}
              onClick={() => setShowHibor((v) => !v)}
            >
              {showHibor ? "隐藏离岸拆借利率" : "叠加离岸拆借利率"}
            </button>
          </div>
          <EChartBox option={fxOption} height={310} ariaLabel="中美利差与离岸人民币汇率" />
        </section>
      </div>
    </div>
  );
}
