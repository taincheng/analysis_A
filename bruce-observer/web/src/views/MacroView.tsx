import { useMemo, useState } from "react";
import type { EChartsCoreOption } from "echarts/core";
import type { MacroChartsPayload, RangeKey } from "../api/types";
import { ChartHelpTip, SubPageNav, type SubPageSection } from "../components/ChartChrome";
import {
  BASE_TOOLTIP,
  CHART_COLORS,
  EChartBox,
  HS300_RIGHT_AXIS,
  buildHs300OverlaySeries,
} from "../components/EChartBox";

interface MacroViewProps {
  data: MacroChartsPayload;
  range: RangeKey;
  hs300Overlay?: boolean;
  onRangeChange: (r: RangeKey) => void;
  onToggleHs300?: () => void;
  onBackOverview?: () => void;
}

const RANGES: { key: RangeKey; label: string }[] = [
  { key: "6m", label: "近6月" },
  { key: "1y", label: "近1年" },
  { key: "3y", label: "近3年" },
  { key: "all", label: "全部" },
];

const SECTIONS: SubPageSection[] = [
  { id: "sec-macro-corridor", label: "资金状态带与利率走廊" },
  { id: "sec-macro-fx", label: "中美利差与离岸汇率" },
];

export function MacroView({
  data,
  range,
  hs300Overlay = false,
  onRangeChange,
  onToggleHs300,
  onBackOverview,
}: MacroViewProps) {
  const [showHibor, setShowHibor] = useState(false);
  const [invertFxAxis, setInvertFxAxis] = useState(false);
  const l1 = data.summary.latest;

  const bankPoint = data.summary.points.find((p) => p.title.includes("银行"));
  const fxPoint = data.summary.points.find((p) => p.title.includes("汇率"));
  const valRatePoint = data.summary.points.find((p) => p.title.includes("估值"));

  // 1. 资金松紧历史状态带（与下方 DR007 利率走廊共享时间轴与联动十字线）
  const ribbonOption = useMemo<EChartsCoreOption | null>(() => {
    const { dates, regimes, plain_regimes, dr007, anchor } = data.corridor;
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
          const d = dr007[idx];
          const a = anchor[idx];
          return `
            <div style="font-weight:600;margin-bottom:3px">${dates[idx]}</div>
            <div>资金面状态：<b>${plain_regimes[idx] ?? "—"}</b></div>
            <div style="font-size:11.5px;color:#5A6270">DR007 ${d !== null ? `${d.toFixed(2)}%` : "—"} · 政策基准 ${a !== null ? `${a.toFixed(2)}%` : "—"}</div>
          `;
        },
      },
      grid: { left: 48, right: hs300Overlay ? 54 : 24, top: 8, bottom: 20 },
      xAxis: {
        type: "category",
        data: dates,
        axisLabel: { color: CHART_COLORS.slate, fontSize: 10 },
        axisLine: { show: false },
        axisTick: { show: false },
      },
      yAxis: { type: "value", show: false, max: 1 },
      series: [
        {
          name: "资金松紧状态",
          type: "bar",
          barCategoryGap: "0%",
          data: regimes.map((r) => ({
            value: 1,
            itemStyle: { color: colorMap[r] ?? "#D1CFC7" },
          })),
        },
      ],
    };
  }, [data.corridor, hs300Overlay]);

  // 2. 银行间利率 DR007 与央行政策走廊（默认降噪：主线只留 DR007/基准/1年存单 + 淡走廊上下限；支持叠加沪深300）
  const corridorOption = useMemo<EChartsCoreOption | null>(() => {
    const { dates, dr007, dr007_20d, anchor, floor, ceiling, ncd_1y_aaa, hs300_close, milestones } =
      data.corridor;
    if (dates.length < 2) return null;

    const hsSeries = hs300Overlay ? buildHs300OverlaySeries(hs300_close, 1, milestones) : null;
    const hasHs = Boolean(hsSeries);

    const seriesList: Record<string, unknown>[] = [
      {
        name: "银行间7天利率 (DR007)",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        data: dr007,
        z: 4,
        lineStyle: { color: CHART_COLORS.ink, width: 2.1 },
        itemStyle: { color: CHART_COLORS.ink },
      },
      {
        name: "央行政策基准",
        type: "line",
        yAxisIndex: 0,
        step: "end",
        showSymbol: false,
        data: anchor,
        z: 3,
        lineStyle: { color: CHART_COLORS.amber, width: 1.6, type: "dashed" },
        itemStyle: { color: CHART_COLORS.amber },
      },
      {
        name: "1年期银行存单利率",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        data: ncd_1y_aaa,
        z: 3,
        lineStyle: { color: CHART_COLORS.plum, width: 1.5 },
        itemStyle: { color: CHART_COLORS.plum },
      },
      {
        name: "近20日均值",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        data: dr007_20d,
        z: 2,
        lineStyle: { color: CHART_COLORS.cobalt, width: 1.4 },
        itemStyle: { color: CHART_COLORS.cobalt },
      },
      {
        name: "走廊上限(收紧警戒)",
        type: "line",
        yAxisIndex: 0,
        step: "end",
        showSymbol: false,
        data: ceiling,
        z: 2,
        lineStyle: { color: "rgba(184, 58, 42, 0.48)", width: 1.1, type: "dotted" },
        itemStyle: { color: CHART_COLORS.vermilion },
      },
      {
        name: "走廊下限",
        type: "line",
        yAxisIndex: 0,
        step: "end",
        showSymbol: false,
        data: floor,
        z: 2,
        lineStyle: { color: "rgba(26, 105, 80, 0.48)", width: 1.1, type: "dotted" },
        itemStyle: { color: CHART_COLORS.teal },
      },
    ];
    if (hsSeries) seriesList.push(hsSeries);

    return {
      tooltip: {
        ...BASE_TOOLTIP,
        trigger: "axis",
        formatter: (params: unknown) => {
          const arr = Array.isArray(params) ? params : [params];
          const idx = (arr[0] as { dataIndex?: number })?.dataIndex ?? 0;
          const d = dr007[idx];
          const a = anchor[idx];
          const ncd = ncd_1y_aaa[idx];
          const hs = hs300_close?.[idx];
          const sp = d !== null && a !== null ? d - a : null;
          return `
            <div style="font-weight:600;margin-bottom:4px">${dates[idx]} · ${data.corridor.plain_regimes[idx] ?? ""}</div>
            <div>银行间 7 天利率 (DR007)：<b>${d !== null ? `${d.toFixed(2)}%` : "—"}</b>${sp !== null ? `（较基准 ${sp >= 0 ? "+" : ""}${sp.toFixed(2)}%）` : ""}</div>
            <div>央行政策基准：<b>${a !== null ? `${a.toFixed(2)}%` : "—"}</b></div>
            <div>1 年期同业存单利率：<b>${ncd !== null ? `${ncd.toFixed(2)}%` : "—"}</b></div>
            ${hasHs && hs !== null && hs !== undefined ? `<div style="margin-top:3px;padding-top:3px;border-top:1px solid rgba(24,27,34,0.08)">沪深 300 收盘：<b>${hs.toLocaleString("zh-CN", { maximumFractionDigits: 1 })}</b></div>` : ""}
          `;
        },
      },
      legend: {
        type: "scroll",
        top: 0,
        left: 0,
        right: 0,
        selected: { 近20日均值: false },
        textStyle: { color: CHART_COLORS.slate, fontSize: 11.5 },
      },
      grid: { left: 48, right: hasHs ? 54 : 24, top: 40, bottom: 52 },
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
      yAxis: [
        {
          type: "value",
          scale: true,
          axisLabel: { formatter: "{value}%", color: CHART_COLORS.slate, fontSize: 11 },
          splitLine: { lineStyle: { color: CHART_COLORS.grid } },
        },
        ...(hasHs ? [HS300_RIGHT_AXIS] : []),
      ],
      series: seriesList,
    };
  }, [data.corridor, hs300Overlay]);

  // 3. 中美 10 年利差与离岸人民币汇率（补全中文 Tooltip + 7.0 心理线 + 可选反转右轴 + HIBOR 5% 警戒线）
  const fxOption = useMemo<EChartsCoreOption | null>(() => {
    const { dates, cn_us_spread_pct, usdcnh, cnh_hibor_1w } = data.fx;
    if (dates.length < 2) return null;
    const validFx = usdcnh.filter((v): v is number => v !== null);
    const show7Line = validFx.length > 0 && Math.min(...validFx) <= 7.25 && Math.max(...validFx) >= 6.8;

    const seriesList: Record<string, unknown>[] = [
      {
        name: "中美10年国债利差(左轴)",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        data: cn_us_spread_pct,
        lineStyle: { color: CHART_COLORS.cobalt, width: 2 },
        itemStyle: { color: CHART_COLORS.cobalt },
        areaStyle: { color: "rgba(34, 88, 140, 0.08)" },
      },
      {
        name: invertFxAxis ? "离岸人民币(向上=升值)" : "离岸人民币 USDCNH(向下=升值)",
        type: "line",
        yAxisIndex: 1,
        showSymbol: false,
        data: usdcnh,
        lineStyle: { color: CHART_COLORS.vermilion, width: 2 },
        itemStyle: { color: CHART_COLORS.vermilion },
        markLine: show7Line
          ? {
              silent: true,
              symbol: "none",
              lineStyle: { color: "rgba(184, 58, 42, 0.45)", type: "dashed", width: 1.1 },
              label: {
                formatter: "7.00 关键关口",
                position: "insideEndTop",
                fontSize: 10,
                color: CHART_COLORS.vermilion,
                backgroundColor: "rgba(255, 254, 251, 0.9)",
                padding: [1, 4],
                borderRadius: 3,
              },
              data: [{ yAxis: 7.0 }],
            }
          : undefined,
      },
    ];
    if (showHibor) {
      seriesList.push({
        name: "香港离岸1周拆借利率(左轴)",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        data: cnh_hibor_1w,
        lineStyle: { color: CHART_COLORS.amber, width: 1.6, type: "dashed" },
        itemStyle: { color: CHART_COLORS.amber },
        markLine: {
          silent: true,
          symbol: "none",
          lineStyle: { color: CHART_COLORS.amber, type: "dotted", width: 1.2 },
          label: {
            formatter: "5% 离岸抽水警戒",
            position: "insideStartTop",
            fontSize: 10,
            color: CHART_COLORS.amber,
            backgroundColor: "rgba(255, 254, 251, 0.9)",
            padding: [1, 4],
            borderRadius: 3,
          },
          data: [{ yAxis: 5.0 }],
        },
      });
    }
    return {
      tooltip: {
        ...BASE_TOOLTIP,
        trigger: "axis",
        formatter: (params: unknown) => {
          const arr = Array.isArray(params) ? params : [params];
          const idx = (arr[0] as { dataIndex?: number })?.dataIndex ?? 0;
          const sp = cn_us_spread_pct[idx];
          const fx = usdcnh[idx];
          const hb = cnh_hibor_1w[idx];
          const fxHint = fx !== null ? (fx < 7.0 ? "（破 7 偏强）" : fx >= 7.3 ? "（偏弱承压）" : "") : "";
          return `
            <div style="font-weight:600;margin-bottom:4px">${dates[idx]}</div>
            <div>中美 10 年国债利差：<b>${sp !== null ? `${sp >= 0 ? "+" : ""}${sp.toFixed(2)}%` : "—"}</b></div>
            <div>离岸人民币汇率：<b>${fx !== null ? fx.toFixed(4) : "—"}</b>${fxHint}</div>
            ${showHibor ? `<div>香港离岸 1 周拆借利率：<b>${hb !== null ? `${hb.toFixed(2)}%` : "—"}</b>${hb !== null && hb >= 5 ? "（偏紧干预）" : ""}</div>` : ""}
          `;
        },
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
          inverse: invertFxAxis,
          name: invertFxAxis ? "↑升值" : "↓升值",
          nameGap: 8,
          nameTextStyle: { color: CHART_COLORS.vermilion, fontSize: 10 },
          axisLabel: { color: CHART_COLORS.vermilion, fontSize: 11 },
          splitLine: { show: false },
        },
      ],
      series: seriesList,
    };
  }, [data.fx, showHibor, invertFxAxis]);

  return (
    <div className="view-stack">
      <div className="toolbar stagger stagger-1">
        <div>
          <h1 style={{ fontFamily: "var(--font-serif)", fontSize: 22 }}>钱松不松？资金面、利率与汇率环境</h1>
          <p className="card-guide" style={{ marginTop: 2 }}>
            {valRatePoint ? valRatePoint.text : "决定股市估值分母与宏观容错率：银行借钱松不松、无风险国债利率高不高、汇率稳不稳"}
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

      <SubPageNav
        sections={SECTIONS}
        onBackOverview={onBackOverview}
        hs300Overlay={hs300Overlay}
        hs300Available={Boolean(data.corridor.hs300_close?.some((v) => v !== null))}
        onToggleHs300={onToggleHs300}
      />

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

      {/* 联动大卡：资金松紧状态带 + DR007 利率走廊（首屏直接露出主图） */}
      <section className="card stagger stagger-2" id="sec-macro-corridor">
        <div className="card-header">
          <div>
            <div className="chart-title-row">
              <h2 className="card-title">资金松紧状态带与银行间利率走廊</h2>
              <ChartHelpTip text="上方色带：青绿=偏松、琥珀=紧平衡、砖红=偏紧；下方主图黑线（DR007）贴近基准或下限说明银行间钱多，频繁顶到红虚上限说明资金吃紧。上下两图鼠标联动对齐日期，可点图例按需展开“近20日均值”。" />
            </div>
            <p className="card-guide">
              {bankPoint ? bankPoint.text : "上下两图时间轴联动，鼠标滑动可同步核对每天资金松紧与利率偏离"}
            </p>
          </div>
          {l1 && (
            <span className={`badge ${l1.overall_regime_class} num`}>
              {l1.overall_regime_plain} · DR007 {l1.dr007}
            </span>
          )}
        </div>
        <div className="sync-ribbon-wrap">
          <div className="sync-ribbon-legend">
            <span>
              <i className="dot-teal" /> 偏松
            </span>
            <span>
              <i className="dot-amber" /> 不松不紧
            </span>
            <span>
              <i className="dot-red" /> 偏紧
            </span>
            <span className="sync-hint">上下十字线联动</span>
          </div>
          <EChartBox option={ribbonOption} height={66} group="macro-sync" ariaLabel="资金松紧历史状态带" />
        </div>
        <EChartBox option={corridorOption} height={315} group="macro-sync" ariaLabel="银行间利率与政策走廊" />
      </section>

      {/* 中美利差与离岸人民币汇率 */}
      <section className="card stagger stagger-3" id="sec-macro-fx">
        <div className="card-header">
          <div>
            <div className="chart-title-row">
              <h2 className="card-title">中美 10 年国债利差与离岸人民币汇率</h2>
              <ChartHelpTip text="中美利差倒挂越深，外部稳汇率约束越强；USDCNH 数值越低代表人民币越升值（可点右上角按钮反转右轴方向）。叠加香港离岸 1 周拆借利率（CNH HIBOR）若飙升至 5% 以上，通常代表央行收紧离岸池子、抬高做空成本。" />
            </div>
            <p className="card-guide">
              {fxPoint ? fxPoint.text : "外部汇率与利差处于常规联动区间"}
            </p>
          </div>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            <button
              type="button"
              className={`pill-btn ${invertFxAxis ? "primary" : ""}`}
              style={{ minHeight: 34, padding: "0 11px", fontSize: 12 }}
              onClick={() => setInvertFxAxis((v) => !v)}
            >
              {invertFxAxis ? "汇率轴：向上=升值" : "反转汇率轴（向上=升值）"}
            </button>
            <button
              type="button"
              className={`pill-btn ${showHibor ? "primary" : ""}`}
              style={{ minHeight: 34, padding: "0 11px", fontSize: 12 }}
              onClick={() => setShowHibor((v) => !v)}
            >
              {showHibor ? "隐藏离岸拆借利率" : "叠加离岸拆借利率"}
            </button>
          </div>
        </div>
        {l1?.fx_regime_shift && (
          <div className="callout-note warn">
            <strong>汇率老范式提示：</strong>当前中美利差仍倒挂 <strong>{l1.cn_us_spread_pct}</strong>，但离岸人民币稳在{" "}
            <strong>{l1.usdcnh}</strong>（离岸 1 周拆借 {l1.cnh_hibor_1w} 宽松）——出口顺差与结汇支撑下，切忌看到利差倒挂就条件反射看空汇率。
          </div>
        )}
        <EChartBox option={fxOption} height={315} ariaLabel="中美利差与离岸人民币汇率" />
      </section>
    </div>
  );
}
