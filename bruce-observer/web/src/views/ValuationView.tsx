import { useMemo, useState } from "react";
import type { EChartsCoreOption } from "echarts/core";
import type { RangeKey, ValuationChartsPayload } from "../api/types";
import {
  ChartHelpTip,
  SectionGroupHead,
  SubPageNav,
  type SubPageSection,
} from "../components/ChartChrome";
import {
  BASE_TOOLTIP,
  CHART_COLORS,
  EChartBox,
  HS300_RIGHT_AXIS,
  buildHs300OverlaySeries,
} from "../components/EChartBox";
import { EtfFlowReportCard } from "../components/EtfFlowReportCard";

interface ValuationViewProps {
  data: ValuationChartsPayload;
  range: RangeKey;
  hs300Overlay?: boolean;
  onRangeChange: (r: RangeKey) => void;
  onToggleHs300?: () => void;
  onBackOverview?: () => void;
}

const RANGES: { key: RangeKey; label: string }[] = [
  { key: "90d", label: "近3月" },
  { key: "1y", label: "近1年" },
  { key: "3y", label: "近3年" },
  { key: "all", label: "全部" },
];

const SECTIONS: SubPageSection[] = [
  { id: "sec-val-dispersion", label: "估值裂口" },
  { id: "sec-val-erp", label: "股债性价比" },
  { id: "sec-val-erp-decomp", label: "利率拆解" },
  { id: "sec-val-etf-flow", label: "宽基 ETF" },
  { id: "sec-val-etf-report", label: "19只ETF报表" },
  { id: "sec-val-national-team", label: "国家队" },
  { id: "sec-val-hk-trend", label: "港股风向" },
  { id: "sec-val-if-basis", label: "股指期货" },
];

/** 从交易日期数组中提取每年 5–8 月分红季连续区间，用于 IF 期货图浅色底纹标注。 */
function computeDividendSeasonAreas(dates: string[]): [{ xAxis: string }, { xAxis: string }][] {
  const bands: [{ xAxis: string }, { xAxis: string }][] = [];
  let start: string | null = null;
  let prev: string | null = null;
  for (const d of dates) {
    const m = Number(d.slice(5, 7));
    const inDiv = m >= 5 && m <= 8;
    if (inDiv) {
      if (start === null) start = d;
      prev = d;
    } else if (start !== null && prev !== null) {
      bands.push([{ xAxis: start }, { xAxis: prev }]);
      start = null;
      prev = null;
    }
  }
  if (start !== null && prev !== null) {
    bands.push([{ xAxis: start }, { xAxis: prev }]);
  }
  return bands;
}

export function ValuationView({
  data,
  range,
  hs300Overlay = false,
  onRangeChange,
  onToggleHs300,
  onBackOverview,
}: ValuationViewProps) {
  const [etfWindow, setEtfWindow] = useState<"5d" | "20d">("5d");

  // 动态结论：大小盘估值裂口
  const valHeadline = useMemo(() => {
    const items = data.valuation_dispersion.items;
    const hs = items.find((i) => i.label.includes("沪深300"));
    const med = items.find((i) => i.label.includes("中位数"));
    const eq = items.find((i) => i.label.includes("平均市盈率"));
    if (hs?.pct_10y != null && med?.pct_10y != null) {
      const gap = hs.pct_10y - med.pct_10y;
      const hs5 = hs.pct_5y != null ? `（近5年 ${hs.pct_5y.toFixed(0)}%）` : "";
      if (gap >= 25) {
        return `大小盘明显撕裂：沪深300 近10年 ${hs.pct_10y.toFixed(0)}%${hs5}，普通股中位数仅 ${med.pct_10y.toFixed(0)}%`;
      }
      return `沪深300 近10年 ${hs.pct_10y.toFixed(0)}%${hs5} · 普通股中位数 ${med.pct_10y.toFixed(0)}%${eq?.pct_10y != null ? ` · 等权 ${eq.pct_10y.toFixed(0)}%` : ""}`;
    }
    return "对比大盘加权与全市场普通个股所处历史分位";
  }, [data.valuation_dispersion.items]);

  // 1. 大小盘估值位置对比图
  const dispersionOption = useMemo<EChartsCoreOption | null>(() => {
    const items = data.valuation_dispersion.items;
    if (!items.length) return null;
    const labels = items.map((i) => `{name|${i.label}}\n{val|当前 ${i.value_text}}`);
    return {
      tooltip: {
        ...BASE_TOOLTIP,
        trigger: "axis",
        axisPointer: { type: "shadow" },
        formatter: (params: unknown) => {
          const arr = Array.isArray(params) ? params : [params];
          const idx = (arr[0] as { dataIndex?: number })?.dataIndex ?? 0;
          const item = items[idx];
          if (!item) return "";
          const p10 = item.pct_10y !== null ? `${item.pct_10y.toFixed(1)}%` : "暂无";
          const p5 = item.pct_5y !== null ? `${item.pct_5y.toFixed(1)}%` : "暂无";
          return `
            <div style="font-weight:600;margin-bottom:4px">${item.label}</div>
            <div>当前数值：<b>${item.value_text}</b></div>
            <div>近 10 年历史位置：<b>${p10}</b></div>
            <div>近 5 年历史位置：<b>${p5}</b></div>
          `;
        },
      },
      legend: { type: "scroll", top: 0, right: 8, textStyle: { color: CHART_COLORS.slate, fontSize: 12 } },
      grid: { left: 12, right: 24, top: 44, bottom: 26, containLabel: true },
      xAxis: {
        type: "value",
        min: 0,
        max: 100,
        axisLabel: { formatter: "{value}%", color: CHART_COLORS.slate, fontSize: 11 },
        splitLine: { lineStyle: { color: CHART_COLORS.grid } },
      },
      yAxis: {
        type: "category",
        data: labels,
        inverse: true,
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: {
          margin: 10,
          rich: {
            name: { color: CHART_COLORS.ink, fontSize: 12, fontWeight: 600, lineHeight: 17 },
            val: { color: CHART_COLORS.slate, fontSize: 11, lineHeight: 15 },
          },
        },
      },
      series: [
        {
          name: "近10年位置",
          type: "bar",
          barGap: "24%",
          barWidth: 13,
          data: items.map((i) => ({
            value: i.pct_10y,
            itemStyle: {
              borderRadius: [0, 5, 5, 0],
              color:
                i.pct_10y !== null && i.pct_10y >= 70
                  ? CHART_COLORS.vermilion
                  : i.pct_10y !== null && i.pct_10y <= 30
                    ? CHART_COLORS.teal
                    : CHART_COLORS.cobalt,
            },
          })),
          markLine: {
            silent: true,
            symbol: "none",
            label: {
              position: "start",
              distance: 4,
              fontSize: 10,
              color: CHART_COLORS.slate,
              backgroundColor: "rgba(255, 254, 251, 0.92)",
              padding: [2, 4],
              borderRadius: 3,
            },
            data: [
              { xAxis: 30, label: { formatter: "30%便宜", color: CHART_COLORS.teal }, lineStyle: { color: CHART_COLORS.teal, type: "dashed" } },
              { xAxis: 70, label: { formatter: "70%偏贵", color: CHART_COLORS.vermilion }, lineStyle: { color: CHART_COLORS.vermilion, type: "dashed" } },
            ],
          },
        },
        {
          name: "近5年位置",
          type: "bar",
          barWidth: 13,
          data: items.map((i) => i.pct_5y),
          itemStyle: { color: "rgba(24, 27, 34, 0.25)", borderRadius: [0, 5, 5, 0] },
        },
      ],
    };
  }, [data.valuation_dispersion]);

  // 2. 买股票比买国债多赚多少？（与下方拆解图通过 group="erp-sync" 联动，支持叠加沪深300）
  const erpOption = useMemo<EChartsCoreOption | null>(() => {
    const {
      dates,
      erp_pct,
      mean_pct,
      upper_band,
      lower_band,
      earnings_yield_pct,
      cn_10y_cgb_pct,
      hs300_close,
      milestones,
    } = data.erp;
    if (dates.length < 2) return null;

    const hsSeries = hs300Overlay ? buildHs300OverlaySeries(hs300_close, 1, milestones) : null;
    const hasHs = Boolean(hsSeries);

    const seriesList: Record<string, unknown>[] = [
      {
        name: "股票比国债多赚（差值）",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        smooth: 0.12,
        data: erp_pct,
        z: 4,
        lineStyle: { color: CHART_COLORS.ink, width: 2.2 },
        itemStyle: { color: CHART_COLORS.ink },
      },
      {
        name: "股票很划算线（+2σ）",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        data: upper_band,
        z: 3,
        lineStyle: { color: CHART_COLORS.teal, width: 1.4, type: "dashed" },
        itemStyle: { color: CHART_COLORS.teal },
      },
      {
        name: "过去10年平均",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        data: mean_pct,
        z: 2,
        lineStyle: { color: CHART_COLORS.slate, width: 1.1, type: "dotted" },
        itemStyle: { color: CHART_COLORS.slate },
      },
      {
        name: "股票不划算线（-2σ）",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        data: lower_band,
        z: 3,
        lineStyle: { color: CHART_COLORS.vermilion, width: 1.4, type: "dashed" },
        itemStyle: { color: CHART_COLORS.vermilion },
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
          const ey = earnings_yield_pct[idx];
          const cgb = cn_10y_cgb_pct[idx];
          const erp = erp_pct[idx];
          const avg = mean_pct[idx];
          const hs = hs300_close?.[idx];
          return `
            <div style="font-weight:600;margin-bottom:4px">${dates[idx]}</div>
            <div>股票盈利回报（1÷市盈率）：<b>${ey !== null ? `${ey.toFixed(2)}%` : "—"}</b></div>
            <div>减去 10 年国债利率：<b>${cgb !== null ? `${cgb.toFixed(2)}%` : "—"}</b></div>
            <div style="margin-top:3px;padding-top:3px;border-top:1px solid rgba(24,27,34,0.08)">
              买股票比买国债多赚：<b>${erp !== null ? `${erp.toFixed(2)}%` : "—"}</b>
              ${avg !== null ? `（10年均值 ${avg.toFixed(2)}%）` : ""}
            </div>
            ${hasHs && hs !== null && hs !== undefined ? `<div>沪深 300 收盘：<b>${hs.toLocaleString("zh-CN", { maximumFractionDigits: 1 })}</b></div>` : ""}
          `;
        },
      },
      legend: { type: "scroll", top: 0, left: 0, right: 0, textStyle: { color: CHART_COLORS.slate, fontSize: 11.5 } },
      grid: { left: 48, right: hasHs ? 54 : 24, top: 42, bottom: 54 },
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
  }, [data.erp, hs300Overlay]);

  // 2b. 股债性价比双因子拆解（与上方 ERP 主图十字线同步）
  const erpDriversOption = useMemo<EChartsCoreOption | null>(() => {
    const { dates, ey_contrib, bond_contrib, erp_pct, mean_pct } = data.erp;
    if (dates.length < 2) return null;
    return {
      tooltip: {
        ...BASE_TOOLTIP,
        trigger: "axis",
        formatter: (params: unknown) => {
          const arr = Array.isArray(params) ? params : [params];
          const idx = (arr[0] as { dataIndex?: number })?.dataIndex ?? 0;
          const eyc = ey_contrib[idx];
          const bdc = bond_contrib[idx];
          const total =
            eyc !== null && bdc !== null
              ? eyc + bdc
              : erp_pct[idx] !== null && mean_pct[idx] !== null
                ? (erp_pct[idx] as number) - (mean_pct[idx] as number)
                : null;
          const fmt = (v: number | null) => (v !== null ? `${v >= 0 ? "+" : ""}${v.toFixed(2)}%` : "—");
          return `
            <div style="font-weight:600;margin-bottom:4px">${dates[idx]}（相对过去10年平均的拆解）</div>
            <div>蓝线 · 股票自身（盈利/估值）贡献：<b>${fmt(eyc)}</b></div>
            <div>琥珀线 · 国债利率下降撑出的贡献：<b>${fmt(bdc)}</b></div>
            <div style="margin-top:3px;padding-top:3px;border-top:1px solid rgba(24,27,34,0.08)">
              两者相加 = 相对10年均值偏离：<b>${fmt(total)}</b>
            </div>
          `;
        },
      },
      legend: { type: "scroll", top: 0, left: 0, right: 0, textStyle: { color: CHART_COLORS.slate, fontSize: 11.5 } },
      grid: { left: 48, right: hs300Overlay ? 54 : 24, top: 38, bottom: 26 },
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
          name: "股票自身（盈利/估值）贡献",
          type: "line",
          showSymbol: false,
          data: ey_contrib,
          lineStyle: { color: CHART_COLORS.cobalt, width: 2 },
          itemStyle: { color: CHART_COLORS.cobalt },
          areaStyle: { color: "rgba(34, 88, 140, 0.09)" },
          markLine: {
            silent: true,
            symbol: "none",
            lineStyle: { color: CHART_COLORS.slate, type: "dashed", width: 1 },
            label: {
              formatter: "0% 历史平均线",
              position: "insideStartTop",
              fontSize: 10,
              color: CHART_COLORS.slate,
              backgroundColor: "rgba(255, 254, 251, 0.92)",
              padding: [2, 5],
              borderRadius: 3,
            },
            data: [{ yAxis: 0 }],
          },
        },
        {
          name: "国债利率下降撑出的贡献",
          type: "line",
          showSymbol: false,
          data: bond_contrib,
          lineStyle: { color: CHART_COLORS.amber, width: 2 },
          itemStyle: { color: CHART_COLORS.amber },
          areaStyle: { color: "rgba(166, 104, 16, 0.11)" },
        },
      ],
    };
  }, [data.erp, hs300Overlay]);

  // 3. 19 只宽基 ETF 资金进出速度（支持叠加沪深300复盘线）
  const etfFlowOption = useMemo<EChartsCoreOption | null>(() => {
    const { dates, rate_5d, rate_20d, rate_20d_cum, upper_band, lower_band, hs300_close, milestones } =
      data.etf_flow;
    if (dates.length < 2) return null;
    const fmt = (v: number | null | undefined) =>
      v !== null && v !== undefined ? `${v >= 0 ? "+" : ""}${v.toFixed(2)}%` : "—";

    const hsSeries = hs300Overlay ? buildHs300OverlaySeries(hs300_close, 1, milestones) : null;
    const hasHs = Boolean(hsSeries);

    const seriesList: Record<string, unknown>[] = [
      {
        name: "近5日累计变动（1周）",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        data: rate_5d,
        z: 4,
        lineStyle: { color: CHART_COLORS.ink, width: 2.1 },
        itemStyle: { color: CHART_COLORS.ink },
      },
      {
        name: "近20日平滑节奏（折算每5日）",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        data: rate_20d,
        z: 3,
        lineStyle: { color: CHART_COLORS.cobalt, width: 2 },
        itemStyle: { color: CHART_COLORS.cobalt },
      },
      {
        name: "大幅抄底线（5日上限）",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        data: upper_band,
        z: 2,
        lineStyle: { color: CHART_COLORS.teal, width: 1.2, type: "dashed" },
        itemStyle: { color: CHART_COLORS.teal },
      },
      {
        name: "大幅撤离线（5日下限）",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        data: lower_band,
        z: 2,
        lineStyle: { color: CHART_COLORS.vermilion, width: 1.2, type: "dashed" },
        itemStyle: { color: CHART_COLORS.vermilion },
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
          const r5 = rate_5d[idx];
          const r20 = rate_20d[idx];
          const r20c = rate_20d_cum ? rate_20d_cum[idx] : null;
          const ub = upper_band[idx];
          const lb = lower_band[idx];
          const hs = hs300_close?.[idx];
          return `
            <div style="font-weight:600;margin-bottom:4px">${dates[idx]}</div>
            <div>近 5 日累计份额变动（1周）：<b>${fmt(r5)}</b></div>
            <div>近 20 日平滑节奏（折算每5日）：<b>${fmt(r20)}</b></div>
            <div>近 20 日累计份额变动（1月）：<b>${fmt(r20c)}</b></div>
            <div style="margin-top:3px;padding-top:3px;border-top:1px solid rgba(24,27,34,0.08);font-size:11.5px;color:#667080">
              5 日正常波动轨：${fmt(lb)} ~ ${fmt(ub)}
            </div>
            ${hasHs && hs !== null && hs !== undefined ? `<div>沪深 300 收盘：<b>${hs.toLocaleString("zh-CN", { maximumFractionDigits: 1 })}</b></div>` : ""}
          `;
        },
      },
      legend: { type: "scroll", top: 0, left: 0, right: 0, textStyle: { color: CHART_COLORS.slate, fontSize: 11.5 } },
      grid: { left: 50, right: hasHs ? 54 : 24, top: 42, bottom: 52 },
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
          axisLabel: { formatter: "{value}%", color: CHART_COLORS.slate, fontSize: 11 },
          splitLine: { lineStyle: { color: CHART_COLORS.grid } },
        },
        ...(hasHs ? [HS300_RIGHT_AXIS] : []),
      ],
      series: seriesList,
    };
  }, [data.etf_flow, hs300Overlay]);

  // 4. 7 大宽基 ETF 板块风格合力对比（大盘蓝筹组 vs 中小成长组）
  const etfStyleCompare = useMemo(() => {
    const fams = data.etf_flow.families;
    if (!fams.length) return null;
    const valOf = (r: (typeof fams)[number]) => (etfWindow === "5d" ? r.rate_5d : r.rate_20d);
    const largeSet = new Set(["hs300", "sse50", "a500"]);
    const smallSet = new Set(["csi500", "csi1000", "chinext", "star50"]);
    const lVals = fams.filter((r) => largeSet.has(r.family)).map(valOf).filter((v): v is number => v !== null);
    const sVals = fams.filter((r) => smallSet.has(r.family)).map(valOf).filter((v): v is number => v !== null);
    if (!lVals.length && !sVals.length) return null;
    const lAvg = lVals.length ? lVals.reduce((a, b) => a + b, 0) / lVals.length : null;
    const sAvg = sVals.length ? sVals.reduce((a, b) => a + b, 0) / sVals.length : null;
    const fmt = (v: number | null) => (v !== null ? `${v >= 0 ? "+" : ""}${v.toFixed(1)}%` : "—");
    const bias =
      lAvg !== null && sAvg !== null
        ? sAvg - lAvg >= 2
          ? "中小成长明显占优"
          : lAvg - sAvg >= 2
            ? "大盘蓝筹明显占优"
            : "大小盘相对均衡"
        : "";
    return { largeTxt: fmt(lAvg), smallTxt: fmt(sAvg), largeVal: lAvg, smallVal: sAvg, bias };
  }, [data.etf_flow.families, etfWindow]);

  const etfFamilyOption = useMemo<EChartsCoreOption | null>(() => {
    const fams = data.etf_flow.families;
    if (!fams.length) return null;
    const sorted = [...fams].sort((a, b) => {
      const av = etfWindow === "5d" ? (a.rate_5d ?? -999) : (a.rate_20d ?? -999);
      const bv = etfWindow === "5d" ? (b.rate_5d ?? -999) : (b.rate_20d ?? -999);
      return bv - av;
    });
    return {
      tooltip: {
        ...BASE_TOOLTIP,
        trigger: "axis",
        axisPointer: { type: "shadow" },
        formatter: (params: unknown) => {
          const arr = Array.isArray(params) ? params : [params];
          const idx = (arr[0] as { dataIndex?: number })?.dataIndex ?? 0;
          const row = sorted[idx];
          if (!row) return "";
          return `
            <div style="font-weight:600;margin-bottom:4px">${row.label}（${row.etf_count}只ETF · 权重${row.weight_pct}）</div>
            <div>近 5 日累计份额变动（较 5 个交易日前）：<b>${row.rate_5d_txt}</b></div>
            <div>近 20 日累计份额变动（较 20 个交易日前）：<b>${row.rate_20d_txt}</b></div>
            <div style="margin-top:3px;font-size:11.5px;color:#667080">统计口径：真实份额累计增减百分比（非成交额环比）</div>
          `;
        },
      },
      grid: { left: 12, right: 62, top: 14, bottom: 22, containLabel: true },
      xAxis: {
        type: "value",
        axisLabel: { formatter: "{value}%", color: CHART_COLORS.slate, fontSize: 11 },
        splitLine: { lineStyle: { color: CHART_COLORS.grid } },
      },
      yAxis: {
        type: "category",
        inverse: true,
        data: sorted.map((r) => r.label),
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: CHART_COLORS.ink, fontSize: 12.5, fontWeight: 500 },
      },
      series: [
        {
          type: "bar",
          barWidth: 18,
          data: sorted.map((r) => {
            const v = etfWindow === "5d" ? r.rate_5d : r.rate_20d;
            const pos = (v ?? 0) >= 0;
            return {
              value: v,
              itemStyle: {
                color: pos ? CHART_COLORS.vermilion : CHART_COLORS.teal,
                borderRadius: pos ? [0, 5, 5, 0] : [5, 0, 0, 5],
              },
              label: {
                show: true,
                position: pos ? "right" : "left",
                color: CHART_COLORS.ink,
                fontSize: 11.5,
                formatter: v !== null ? `${v >= 0 ? "+" : ""}${v.toFixed(1)}%` : "—",
              },
            };
          }),
        },
      ],
    };
  }, [data.etf_flow.families, etfWindow]);

  // 5. 港股趋势（恒指 & 恒科）
  const buildHkOption = (
    name: string,
    closeArr: (number | null)[],
    ma60Arr: (number | null)[],
    ma120Arr: (number | null)[],
    low60: number | null,
  ): EChartsCoreOption | null => {
    if (data.hk_trend.dates.length < 2) return null;
    return {
      tooltip: {
        ...BASE_TOOLTIP,
        trigger: "axis",
        valueFormatter: (v: unknown) =>
          typeof v === "number" ? v.toLocaleString("zh-CN", { maximumFractionDigits: 1 }) : "—",
      },
      legend: { type: "scroll", top: 0, left: 0, right: 0, textStyle: { color: CHART_COLORS.slate, fontSize: 11.5 } },
      grid: { left: 56, right: 28, top: 40, bottom: 28 },
      xAxis: {
        type: "category",
        data: data.hk_trend.dates,
        axisLabel: { color: CHART_COLORS.slate, fontSize: 11 },
        axisLine: { lineStyle: { color: CHART_COLORS.grid } },
      },
      yAxis: {
        type: "value",
        scale: true,
        axisLabel: { color: CHART_COLORS.slate, fontSize: 11 },
        splitLine: { lineStyle: { color: CHART_COLORS.grid } },
      },
      series: [
        {
          name: `${name}收盘`,
          type: "line",
          showSymbol: false,
          data: closeArr,
          lineStyle: { color: CHART_COLORS.ink, width: 2.1 },
          markLine:
            low60 !== null
              ? {
                  silent: true,
                  symbol: "none",
                  lineStyle: { color: CHART_COLORS.vermilion, type: "dashed", width: 1.2 },
                  label: {
                    formatter: `近3月低 ${low60.toFixed(0)}`,
                    position: "insideStartBottom",
                    color: CHART_COLORS.vermilion,
                    backgroundColor: "rgba(255, 254, 251, 0.9)",
                    padding: [2, 5],
                    borderRadius: 4,
                    fontSize: 10.5,
                  },
                  data: [{ yAxis: low60 }],
                }
              : undefined,
        },
        {
          name: "60日均线",
          type: "line",
          showSymbol: false,
          data: ma60Arr,
          lineStyle: { color: CHART_COLORS.cobalt, width: 1.5 },
        },
        {
          name: "120日均线",
          type: "line",
          showSymbol: false,
          data: ma120Arr,
          lineStyle: { color: CHART_COLORS.amber, width: 1.4, type: "dashed" },
        },
      ],
    };
  };

  const hsiOption = useMemo(
    () =>
      buildHkOption(
        "恒生指数",
        data.hk_trend.hsi_close,
        data.hk_trend.hsi_ma60,
        data.hk_trend.hsi_ma120,
        data.hk_trend.hsi_low60,
      ),
    [data.hk_trend],
  );
  const hstechOption = useMemo(
    () =>
      buildHkOption(
        "恒生科技",
        data.hk_trend.hstech_close,
        data.hk_trend.hstech_ma60,
        data.hk_trend.hstech_ma120,
        data.hk_trend.hstech_low60,
      ),
    [data.hk_trend],
  );

  const hkLatestMeta = useMemo(() => {
    const lk = data.hk_trend.latest;
    if (!lk) return null;
    const gap = (c: number | null, m: number | null) =>
      c !== null && m !== null && m > 0 ? ((c / m - 1) * 100) : null;
    const hg = gap(lk.hsi_close, lk.hsi_ma60);
    const tg = gap(lk.hstech_close, lk.hstech_ma60);
    const fmtGap = (g: number | null) =>
      g === null ? "—" : g >= 0 ? `高于60日线 +${g.toFixed(1)}%` : `低于60日线 ${g.toFixed(1)}%`;
    return { hsiGap: fmtGap(hg), hstechGap: fmtGap(tg), hg, tg };
  }, [data.hk_trend.latest]);

  // 6. 沪深 300 股指期货年化折溢价（修正偏冷钴蓝语义 + 5–8月分红季浅灰底纹 + 可选沪深300对照）
  const ifLatestPrimary = useMemo(() => {
    const rows = data.if_basis.latest_contracts;
    return (
      rows.find(
        (r) =>
          (r.contract_role === "near_2" || r.contract_role === "quarter_1") &&
          r.annualized_discount_rate !== null,
      ) ?? rows.find((r) => r.annualized_discount_rate !== null) ?? null
    );
  }, [data.if_basis.latest_contracts]);

  const ifBasisOption = useMemo<EChartsCoreOption | null>(() => {
    const { dates, near_2, quarter_1, near_1, hs300_close, milestones } = data.if_basis;
    if (dates.length < 2) return null;

    const divBands = computeDividendSeasonAreas(dates);
    const hsSeries = hs300Overlay ? buildHs300OverlaySeries(hs300_close, 1, milestones) : null;
    const hasHs = Boolean(hsSeries);

    const seriesList: Record<string, unknown>[] = [
      {
        name: "次月合约",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        data: near_2,
        z: 4,
        lineStyle: { color: CHART_COLORS.ink, width: 2.1 },
        itemStyle: { color: CHART_COLORS.ink },
        markArea:
          divBands.length > 0
            ? {
                silent: true,
                itemStyle: { color: "rgba(158, 99, 16, 0.065)" },
                label: {
                  show: true,
                  position: "insideTop",
                  formatter: "5–8月分红季",
                  fontSize: 9.5,
                  color: "rgba(158, 99, 16, 0.72)",
                },
                data: divBands,
              }
            : undefined,
        markLine: {
          silent: true,
          symbol: "none",
          data: [
            {
              yAxis: 8,
              lineStyle: { color: CHART_COLORS.cobalt, type: "dashed" },
              label: {
                formatter: "情绪偏冷线（深贴水 8%）",
                color: CHART_COLORS.cobalt,
                backgroundColor: "rgba(255, 254, 251, 0.92)",
                padding: [2, 5],
                borderRadius: 4,
                fontSize: 10,
                position: "insideStartTop",
              },
            },
            {
              yAxis: -2,
              lineStyle: { color: CHART_COLORS.vermilion, type: "dashed" },
              label: {
                formatter: "情绪偏热线（溢价 2%）",
                color: CHART_COLORS.vermilion,
                backgroundColor: "rgba(255, 254, 251, 0.92)",
                padding: [2, 5],
                borderRadius: 4,
                fontSize: 10,
                position: "insideStartBottom",
              },
            },
          ],
        },
      },
      {
        name: "当季合约",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        data: quarter_1,
        z: 3,
        lineStyle: { color: CHART_COLORS.cobalt, width: 1.7 },
        itemStyle: { color: CHART_COLORS.cobalt },
      },
      {
        name: "当月合约",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        data: near_1,
        z: 2,
        lineStyle: { color: CHART_COLORS.slate, width: 1.2, type: "dotted" },
        itemStyle: { color: CHART_COLORS.slate },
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
          const fmtBasis = (v: number | null) =>
            v !== null ? (v >= 0 ? `折价 ${v.toFixed(2)}%` : `溢价 ${Math.abs(v).toFixed(2)}%`) : "—";
          const hs = hs300_close?.[idx];
          return `
            <div style="font-weight:600;margin-bottom:4px">${dates[idx]}</div>
            <div>次月合约：<b>${fmtBasis(near_2[idx])}</b></div>
            <div>当季合约：<b>${fmtBasis(quarter_1[idx])}</b></div>
            <div>当月合约：<b>${fmtBasis(near_1[idx])}</b></div>
            ${hasHs && hs !== null && hs !== undefined ? `<div style="margin-top:3px;padding-top:3px;border-top:1px solid rgba(24,27,34,0.08)">沪深 300 收盘：<b>${hs.toLocaleString("zh-CN", { maximumFractionDigits: 1 })}</b></div>` : ""}
          `;
        },
      },
      legend: { type: "scroll", top: 0, left: 0, right: 0, textStyle: { color: CHART_COLORS.slate, fontSize: 11.5 } },
      grid: { left: 50, right: hasHs ? 54 : 26, top: 44, bottom: 28 },
      xAxis: {
        type: "category",
        data: dates,
        axisLabel: { color: CHART_COLORS.slate, fontSize: 11 },
        axisLine: { lineStyle: { color: CHART_COLORS.grid } },
      },
      yAxis: [
        {
          type: "value",
          name: "↑折价越深",
          nameGap: 8,
          nameTextStyle: { color: CHART_COLORS.slate, fontSize: 10 },
          axisLabel: { formatter: "{value}%", color: CHART_COLORS.slate, fontSize: 11 },
          splitLine: { lineStyle: { color: CHART_COLORS.grid } },
        },
        ...(hasHs ? [HS300_RIGHT_AXIS] : []),
      ],
      series: seriesList,
    };
  }, [data.if_basis, hs300Overlay]);

  // 7. 国家队季报持股：双轴组合图
  const ntOption = useMemo<EChartsCoreOption | null>(() => {
    const { periods, disclosure_deadlines, total_shares_yi, common_stock_count, qoq_pct, yoy_4q_pct } =
      data.national_team;
    if (!periods.length) return null;

    const validQoq = qoq_pct.filter((v): v is number => v !== null);
    const maxAbsQoq = Math.max(1.2, ...validQoq.map((v) => Math.abs(v) + 0.35));
    const qoqBound = Math.ceil(maxAbsQoq * 10) / 10;

    const validSh = total_shares_yi.filter((v): v is number => v !== null);
    const minSh = validSh.length ? Math.floor((Math.min(...validSh) - 80) / 50) * 50 : undefined;
    const maxSh = validSh.length ? Math.ceil((Math.max(...validSh) + 80) / 50) * 50 : undefined;

    const shortPeriods = periods.map((p) => {
      const m = p.slice(5, 7);
      const qMap: Record<string, string> = { "03": "Q1", "06": "Q2", "09": "Q3", "12": "Q4" };
      return `${p.slice(2, 4)}${qMap[m] ?? p.slice(4)}`;
    });

    return {
      tooltip: {
        ...BASE_TOOLTIP,
        trigger: "axis",
        formatter: (params: unknown) => {
          const arr = Array.isArray(params) ? params : [params];
          const idx = (arr[0] as { dataIndex?: number })?.dataIndex ?? 0;
          const sh = total_shares_yi[idx];
          const q = qoq_pct[idx];
          const y = yoy_4q_pct[idx];
          const dl = disclosure_deadlines?.[idx];
          const cnt = common_stock_count?.[idx];
          return `
            <div style="font-weight:600;margin-bottom:4px">${periods[idx]} 季报${dl ? `（披露截止 ${dl}）` : ""}</div>
            <div>单季同标的增减：<b>${q !== null ? `${q >= 0 ? "+" : ""}${q.toFixed(2)}%` : "首期无环比"}</b>${cnt ? `（可比 ${cnt} 只）` : ""}</div>
            <div>过去 4 季累计增减：<b>${y !== null ? `${y >= 0 ? "+" : ""}${y.toFixed(2)}%` : "—"}</b></div>
            <div>合计持股总量：<b>${sh !== null ? `${sh.toLocaleString()} 亿股` : "—"}</b></div>
          `;
        },
      },
      legend: { type: "scroll", top: 0, left: 0, right: 0, textStyle: { color: CHART_COLORS.slate, fontSize: 11.5 } },
      grid: { left: 12, right: 12, top: 58, bottom: 28, containLabel: true },
      xAxis: {
        type: "category",
        data: shortPeriods,
        axisLabel: { color: CHART_COLORS.slate, fontSize: 11 },
        axisLine: { lineStyle: { color: CHART_COLORS.grid } },
      },
      yAxis: [
        {
          type: "value",
          name: "单季变动",
          nameGap: 12,
          nameTextStyle: { color: CHART_COLORS.slate, fontSize: 10.5 },
          min: -qoqBound,
          max: qoqBound,
          axisLabel: {
            formatter: (v: number) => `${v >= 0 ? "+" : ""}${v.toFixed(1)}%`,
            color: CHART_COLORS.slate,
            fontSize: 10.5,
          },
          splitLine: { lineStyle: { color: CHART_COLORS.grid } },
        },
        {
          type: "value",
          name: "总持股(亿股)",
          nameGap: 12,
          nameTextStyle: { color: CHART_COLORS.ink, fontSize: 10.5 },
          scale: true,
          min: minSh,
          max: maxSh,
          axisLabel: { formatter: "{value}", color: CHART_COLORS.ink, fontSize: 10.5 },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: "单季同标的增减（左轴）",
          type: "bar",
          yAxisIndex: 0,
          barMaxWidth: 22,
          data: qoq_pct.map((v) => ({
            value: v,
            itemStyle: {
              color: v === null ? "transparent" : v >= 0 ? "rgba(184, 58, 42, 0.72)" : "rgba(26, 105, 80, 0.72)",
              borderRadius: (v ?? 0) >= 0 ? [4, 4, 0, 0] : [0, 0, 4, 4],
            },
            label: {
              show: v !== null && Math.abs(v) >= 0.08,
              position: (v ?? 0) >= 0 ? "top" : "bottom",
              fontSize: 10,
              color: CHART_COLORS.slate,
              formatter: v !== null ? `${v >= 0 ? "+" : ""}${v.toFixed(2)}%` : "",
            },
          })),
          markLine: {
            silent: true,
            symbol: "none",
            data: [
              {
                yAxis: 1.0,
                lineStyle: { color: CHART_COLORS.vermilion, type: "dashed", width: 1 },
                label: {
                  formatter: "+1% 明显加仓线",
                  position: "insideStartTop",
                  fontSize: 10,
                  color: CHART_COLORS.vermilion,
                  backgroundColor: "rgba(255, 254, 251, 0.92)",
                  padding: [1, 4],
                  borderRadius: 3,
                },
              },
              {
                yAxis: -1.0,
                lineStyle: { color: CHART_COLORS.teal, type: "dashed", width: 1 },
                label: {
                  formatter: "-1% 明显减仓线",
                  position: "insideStartBottom",
                  fontSize: 10,
                  color: CHART_COLORS.teal,
                  backgroundColor: "rgba(255, 254, 251, 0.92)",
                  padding: [1, 4],
                  borderRadius: 3,
                },
              },
            ],
          },
        },
        {
          name: "合计持股总量（右轴放大）",
          type: "line",
          yAxisIndex: 1,
          symbol: "circle",
          symbolSize: 6,
          smooth: 0.15,
          data: total_shares_yi,
          lineStyle: { color: CHART_COLORS.ink, width: 2.2 },
          itemStyle: { color: CHART_COLORS.ink, borderColor: "#FFFEFB", borderWidth: 1.5 },
        },
      ],
    };
  }, [data.national_team]);

  const etfLatest5d = data.etf_flow.latest?.rate_5d_smooth;
  const hasHs300Data = Boolean(
    data.erp.hs300_close?.some((v) => v !== null) ||
      data.etf_flow.hs300_close?.some((v) => v !== null) ||
      data.if_basis.hs300_close?.some((v) => v !== null),
  );

  return (
    <div className="view-stack">
      <div className="toolbar stagger stagger-1">
        <div>
          <h1 style={{ fontFamily: "var(--font-serif)", fontSize: 22 }}>市场贵不贵、大资金在干嘛？</h1>
          <p className="card-guide" style={{ marginTop: 2 }}>
            按「估值性价比 → 大资金流向 → 外部与期货验真」三组查证；时间范围作用于走势图，截面对比图按固定窗口计算
          </p>
        </div>
        <div className="seg-group" role="group" aria-label="时间范围切换">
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
        hs300Available={hasHs300Data}
        onToggleHs300={onToggleHs300}
      />

      {/* 第一组：估值与性价比 */}
      <SectionGroupHead step="01" title="估值与性价比" subtitle="看整体贵不贵、大小盘是否撕裂、以及股债性价比含金量" />

      <div className="grid-2 stagger stagger-2">
        <section className="card" id="sec-val-dispersion">
          <div className="card-header">
            <div>
              <div className="chart-title-row">
                <h2 className="card-title">大盘股 vs 普通个股：估值贵不贵？</h2>
                <ChartHelpTip text="柱子越靠右说明在过去 10 年（彩色）或 5 年（灰色）里越贵；超过 70% 为偏贵区，低于 30% 为便宜区。对比沪深 300（大盘加权）和全A中位数（普通个股）可一眼看穿大小盘割裂。" />
              </div>
              <p className="card-guide num">{valHeadline}</p>
            </div>
            {data.valuation_dispersion.as_of_date && (
              <span className="badge badge-na num">截面 {data.valuation_dispersion.as_of_date}</span>
            )}
          </div>
          <EChartBox option={dispersionOption} height={265} ariaLabel="大小盘估值位置对比图" />
        </section>

        <section className="card" id="sec-val-erp">
          <div className="card-header">
            <div>
              <div className="chart-title-row">
                <h2 className="card-title">买股票比买国债多赚多少？（股债性价比）</h2>
                <ChartHelpTip text="公式 = 股票盈利回报（1 ÷ 全市场加权市盈率）− 10 年期国债利率。黑线越高代表股票相对国债越划算；突破绿虚线(+2σ)为历史极端便宜区，跌破红虚线(-2σ)为股票偏贵区；上下轨之间为常态噪音区。本图与下方双因子拆解图十字线同步。" />
              </div>
              <p className="card-guide num">
                {data.erp.latest
                  ? `最新多赚 ${data.erp.latest.erp_pct}（盈利回报 ${data.erp.latest.ey_pct} − 国债 ${data.erp.latest.cgb_pct}），较 10 年均值 ${data.erp.latest.dev_pct ?? "—"}`
                  : "追踪股票相对 10 年期国债的超额风险溢价"}
              </p>
            </div>
            {data.erp.latest && (
              <span className="badge badge-neutral num">{data.erp.latest.erp_pct}</span>
            )}
          </div>
          <EChartBox option={erpOption} height={265} group="erp-sync" ariaLabel="股票相对国债性价比历史走势" />
        </section>
      </div>

      {/* 股债性价比驱动拆解（与上方 ERP 图联动） */}
      <section className="card stagger stagger-2" id="sec-val-erp-decomp">
        <div className="card-header">
          <div>
            <div className="chart-title-row">
              <h2 className="card-title">为什么现在“股票显得比国债划算”？拆开看两个原因</h2>
              <ChartHelpTip text="把相对过去 10 年均值的超额部分拆成两笔账：蓝线 = 股票自身跌便宜或盈利提升的贡献，琥珀线 = 10 年国债利率走低撑出来的贡献。与上方股债主图十字线联动。" />
            </div>
            <p className="card-guide">
              专门防“低利率伪便宜”错觉（与上方股债性价比走势图十字线联动）
            </p>
          </div>
          {data.erp.latest?.dominant_driver === "bond_yield" && (
            <span className="badge badge-neutral">低利率主导 · 防错觉</span>
          )}
        </div>
        {data.erp.latest && (
          <div className={`callout-note ${data.erp.latest.dominant_driver === "bond_yield" ? "warn" : ""}`}>
            <span className="num">
              <strong>当前读数拆解：</strong>股票比国债多赚 <strong>{data.erp.latest.erp_pct}</strong>（比过去 10 年均值{" "}
              {data.erp.latest.mean_pct ?? "—"} 高出 <strong>{data.erp.latest.dev_pct ?? "—"}</strong>）＝ 股票自身贡献{" "}
              <strong>{data.erp.latest.ey_contrib}</strong> ＋ 国债利率走低贡献 <strong>{data.erp.latest.bond_contrib}</strong>。
            </span>{" "}
            {data.erp.latest.dominant_driver === "bond_yield"
              ? "结论：目前显得“划算”主要靠国债利率降到低位撑着，股票本身只和历史平均差不多，别误以为股票已经很便宜。"
              : data.erp.latest.dominant_driver === "earnings_yield"
                ? "结论：当前性价比主要由股票自身盈利回报走高贡献，含金量更实。"
                : "结论：股票自身与国债利率变化共同影响当前性价比。"}
          </div>
        )}
        <EChartBox option={erpDriversOption} height={225} group="erp-sync" ariaLabel="股债性价比双因子拆解" />
      </section>

      {/* 第二组：大资金与宽基流向 */}
      <SectionGroupHead step="02" title="大资金与宽基流向" subtitle="剔除成交量对敲噪音，看 19 只主流宽基 ETF 真实申赎份额与国家队底仓" />

      <div className="grid-2 stagger stagger-3" id="sec-val-etf-flow">
        <section className="card">
          <div className="card-header">
            <div>
              <div className="chart-title-row">
                <h2 className="card-title">19 只宽基 ETF 资金进出速度</h2>
                <ChartHelpTip text="0 轴上方 = 大资金净申购（流入）。黑线为近 5 日脉冲，蓝线为近 20 日平均每周节奏（折算到同刻度便于对比）。A 股宽基 ETF 具鲜明逆向特征：黑线冲破绿虚上限往往对应低位托底，跌破红虚下限常见于高位派发。" />
              </div>
              <p className="card-guide num">
                {etfLatest5d != null
                  ? `近 5 日真实份额${etfLatest5d >= 0 ? "净流入" : "净流出"} ${(Math.abs(etfLatest5d) * 100).toFixed(2)}%（已剔除拆分跳变干扰）`
                  : "追踪 19 只主流宽基 ETF 标准化加权资金速率"}
              </p>
            </div>
            {data.etf_flow.latest?.trade_date && (
              <span className="badge badge-info num">
                {data.etf_flow.latest.active_etf_count}/{data.etf_flow.latest.pool_size} 只 ·{" "}
                {data.etf_flow.latest.trade_date}
              </span>
            )}
          </div>
          <EChartBox option={etfFlowOption} height={290} ariaLabel="宽基ETF资金进出速度" />
        </section>

        <section className="card">
          <div className="card-header">
            <div>
              <div className="chart-title-row">
                <h2 className="card-title">7 大主流宽基 ETF 板块：累计份额变动率</h2>
                <ChartHelpTip text="展示各指数板块 ETF 总份额相对 5 天前或 20 天前累计净增减的百分比（非成交额环比，已剔除拆分干扰）。红向右 = 净流入，青向左 = 净流出，专门识别大小盘风格轮动方向。" />
              </div>
              <p className="card-guide">
                按真实份额累计增减排序，看大资金在 7 大宽基间的风格偏好
              </p>
            </div>
            <div className="seg-group">
              <button
                type="button"
                className={`seg-btn ${etfWindow === "5d" ? "active" : ""}`}
                onClick={() => setEtfWindow("5d")}
              >
                近5日累计
              </button>
              <button
                type="button"
                className={`seg-btn ${etfWindow === "20d" ? "active" : ""}`}
                onClick={() => setEtfWindow("20d")}
              >
                近20日累计
              </button>
            </div>
          </div>
          {etfStyleCompare && (
            <div className="style-compare-bar num">
              <span>
                大盘蓝筹组（300/50/A500）均值{" "}
                <strong className={(etfStyleCompare.largeVal ?? 0) >= 0 ? "tone-up" : "tone-down"}>
                  {etfStyleCompare.largeTxt}
                </strong>
              </span>
              <span>
                中小成长组（500/1000/创/科）均值{" "}
                <strong className={(etfStyleCompare.smallVal ?? 0) >= 0 ? "tone-up" : "tone-down"}>
                  {etfStyleCompare.smallTxt}
                </strong>
              </span>
              {etfStyleCompare.bias && <span className="badge badge-info">{etfStyleCompare.bias}</span>}
            </div>
          )}
          <EChartBox option={etfFamilyOption} height={252} ariaLabel="7大宽基ETF板块资金流向" />
        </section>
      </div>

      {/* 19 只宽基 ETF 资金流向固定明细报表 */}
      {data.etf_flow.member_report && (
        <EtfFlowReportCard report={data.etf_flow.member_report} reportDate={data.report_date} />
      )}

      {/* 国家队季报持股 */}
      <section className="card stagger stagger-3" id="sec-val-national-team">
        <div className="card-header">
          <div>
            <div className="chart-title-row">
              <h2 className="card-title">国家队季报持股趋势（单季增减 + 总量走势）</h2>
              <ChartHelpTip text="红/青柱子（左轴）为每季对比“同一批股票”的持股数量增减幅（按股数而非市值统计，排除股价涨跌与进出前十大干扰，连续 2 季超 ±1% 才判方向变化）；黑折线（右轴放大）看总股数走势。" />
            </div>
            <p className="card-guide">
              追踪中央汇金 + 中证金融季报前十大股东持仓的跨季度趋势（大资金航母掉头视角）
            </p>
          </div>
          {data.national_team.latest && (
            <span className={`badge ${data.national_team.latest.coverage_drop_warning ? "badge-neutral" : "badge-na"} num`}>
              {data.national_team.latest.report_period} · {data.national_team.latest.total_shares_yi}
            </span>
          )}
        </div>
        {data.national_team.latest?.coverage_drop_warning && (
          <div className="callout-note warn">
            <strong>口径断层提醒：</strong>截至 {data.national_team.latest.report_period} 季报，前十大股东口径仅余{" "}
            <strong>{data.national_team.latest.total_stock_count ?? "少量"}</strong> 条记录（较近一年峰值骤降超半数，余下以四大行等长期控股仓为主），已暂不计入中长期体检有效项。近几年国家队托底主战场大量迁至宽基 ETF，当前请重点结合上方<strong>「19 只宽基 ETF 资金流向」</strong>交叉核实。
          </div>
        )}
        <EChartBox option={ntOption} height={295} ariaLabel="国家队季报持股趋势" />
      </section>

      {/* 第三组：外部风向与期货验真 */}
      <SectionGroupHead step="03" title="外部风向与期货验真" subtitle="用港股检验海外美元流动性与风险偏好，用 IF 股指期货测谎机构套保情绪" />

      <div className="grid-2 stagger stagger-4" id="sec-val-hk-trend">
        <section className="card">
          <div className="card-header">
            <div>
              <div className="chart-title-row">
                <h2 className="card-title">港股风向标：恒生指数走势</h2>
                <ChartHelpTip text="香港实行联系汇率制，美元流动性变化会借由港股率先向人民币风险资产传导。看中期 60 日/120 日均线与近 3 月低点是否破位，不盯单日涨跌；它是验证器而非次日涨跌因果。" />
              </div>
              <p className="card-guide num">
                {hkLatestMeta ? `当前 ${hkLatestMeta.hsiGap}` : "跟踪恒指相对 60 日与 120 日均线结构"}
              </p>
            </div>
            {data.hk_trend.latest?.hsi_close != null && (
              <span className={`badge ${(hkLatestMeta?.hg ?? 0) < 0 ? "badge-info" : "badge-ok"} num`}>
                {data.hk_trend.latest.hsi_close.toLocaleString()}
              </span>
            )}
          </div>
          <EChartBox option={hsiOption} height={260} ariaLabel="恒生指数走势" />
        </section>

        <section className="card">
          <div className="card-header">
            <div>
              <div className="chart-title-row">
                <h2 className="card-title">港股风向标：恒生科技走势</h2>
                <ChartHelpTip text="恒生科技对全球流动性与成长股风险偏好最敏感，短期与 A 股成长风格联动更紧；跌破 60 日均线或近 3 月低点代表外部成长风偏收缩。" />
              </div>
              <p className="card-guide num">
                {hkLatestMeta ? `当前 ${hkLatestMeta.hstechGap}` : "跟踪恒生科技相对 60 日与 120 日均线结构"}
              </p>
            </div>
            {data.hk_trend.latest?.hstech_close != null && (
              <span className={`badge ${(hkLatestMeta?.tg ?? 0) < 0 ? "badge-info" : "badge-ok"} num`}>
                {data.hk_trend.latest.hstech_close.toLocaleString()}
              </span>
            )}
          </div>
          <EChartBox option={hstechOption} height={260} ariaLabel="恒生科技走势" />
        </section>
      </div>

      {/* 股指期货情绪 */}
      <section className="card stagger stagger-4" id="sec-val-if-basis">
        <div className="card-header">
          <div>
            <div className="chart-title-row">
              <h2 className="card-title">沪深 300 股指期货年化折溢价（IF 基差测谎仪）</h2>
              <ChartHelpTip text="纵轴正数越大代表期货比现货打折越深（贴水/机构花更高成本买下跌保险），负数代表期货溢价。超过蓝虚线(折价 8%)代表机构对冲情绪偏冷，跌破红虚线(溢价 2%)代表看涨偏热。图中浅琥珀阴影带标出 5–8 月成分股集中分红季，夏天折价天然偏高属正常现象。" />
            </div>
            <p className="card-guide num">
              {ifLatestPrimary
                ? `主力参照 ${ifLatestPrimary.role_cn}（${ifLatestPrimary.dte_calendar_days ?? "—"} 天后到期）最新 ${ifLatestPrimary.annualized_txt}${ifLatestPrimary.annualized_discount_rate !== null && ifLatestPrimary.annualized_discount_rate >= 0 && ifLatestPrimary.annualized_discount_rate < 0.08 ? ` · 距情绪偏冷线（8%）差 ${(8 - ifLatestPrimary.annualized_discount_rate * 100).toFixed(2)}%` : ""}`
                : "用年化基差率剥离到期时间干扰，直察机构套保对冲意愿"}
            </p>
          </div>
          {ifLatestPrimary && (
            <span className="badge badge-neutral num">{ifLatestPrimary.annualized_txt}</span>
          )}
        </div>
        <EChartBox option={ifBasisOption} height={275} ariaLabel="沪深300股指期货折溢价" />
        {data.if_basis.latest_contracts.length > 0 && (
          <div className="table-wrap" style={{ marginTop: 12 }}>
            <table className="data-table">
              <thead>
                <tr>
                  <th>合约</th>
                  <th>剩余天数</th>
                  <th>期货点位</th>
                  <th>原始贴/升水</th>
                  <th>年化折溢价</th>
                </tr>
              </thead>
              <tbody>
                {data.if_basis.latest_contracts.map((c) => (
                  <tr key={c.thscode}>
                    <td>
                      <strong>{c.role_cn}</strong>{" "}
                      <span style={{ fontSize: 12, color: "var(--ink-muted)" }}>{c.thscode}</span>
                    </td>
                    <td className="num">{c.dte_calendar_days ?? "—"} 天</td>
                    <td className="num">{c.futures_close?.toFixed(1) ?? "—"}</td>
                    <td className="num">{c.raw_discount_txt}</td>
                    <td className="num" style={{ fontWeight: 600 }}>
                      {c.annualized_txt}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
