import { useMemo, useState } from "react";
import type { EChartsCoreOption } from "echarts/core";
import type { RangeKey, ValuationChartsPayload } from "../api/types";
import { BASE_TOOLTIP, CHART_COLORS, EChartBox } from "../components/EChartBox";

interface ValuationViewProps {
  data: ValuationChartsPayload;
  range: RangeKey;
  onRangeChange: (r: RangeKey) => void;
}

const RANGES: { key: RangeKey; label: string }[] = [
  { key: "90d", label: "近3月" },
  { key: "1y", label: "近1年" },
  { key: "3y", label: "近3年" },
  { key: "all", label: "全部" },
];

export function ValuationView({ data, range, onRangeChange }: ValuationViewProps) {
  const [etfWindow, setEtfWindow] = useState<"5d" | "20d">("5d");

  // 1. 大小盘估值位置对比图（containLabel: true 确保长标签完整显示绝不截断）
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
              { xAxis: 30, label: { formatter: "30%偏低", color: CHART_COLORS.teal }, lineStyle: { color: CHART_COLORS.teal, type: "dashed" } },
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

  // 2. 买股票比买国债多赚多少？（股票盈利回报 − 10年国债利率）
  const erpOption = useMemo<EChartsCoreOption | null>(() => {
    const { dates, erp_pct, mean_pct, upper_band, lower_band, earnings_yield_pct, cn_10y_cgb_pct } = data.erp;
    if (dates.length < 2) return null;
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
          return `
            <div style="font-weight:600;margin-bottom:4px">${dates[idx]}</div>
            <div>股票盈利回报（1÷市盈率）：<b>${ey !== null ? `${ey.toFixed(2)}%` : "—"}</b></div>
            <div>减去 10 年国债利率：<b>${cgb !== null ? `${cgb.toFixed(2)}%` : "—"}</b></div>
            <div style="margin-top:3px;padding-top:3px;border-top:1px solid rgba(24,27,34,0.08)">
              买股票比买国债多赚：<b>${erp !== null ? `${erp.toFixed(2)}%` : "—"}</b>
              ${avg !== null ? `（10年均值 ${avg.toFixed(2)}%）` : ""}
            </div>
          `;
        },
      },
      legend: { type: "scroll", top: 0, left: 0, right: 0, textStyle: { color: CHART_COLORS.slate, fontSize: 11.5 } },
      grid: { left: 48, right: 24, top: 42, bottom: 54 },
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
          name: "股票比国债多赚（差值）",
          type: "line",
          showSymbol: false,
          smooth: 0.12,
          data: erp_pct,
          lineStyle: { color: CHART_COLORS.ink, width: 2.2 },
          itemStyle: { color: CHART_COLORS.ink },
        },
        {
          name: "股票很划算线（偏低）",
          type: "line",
          showSymbol: false,
          data: upper_band,
          lineStyle: { color: CHART_COLORS.teal, width: 1.4, type: "dashed" },
          itemStyle: { color: CHART_COLORS.teal },
        },
        {
          name: "过去10年平均",
          type: "line",
          showSymbol: false,
          data: mean_pct,
          lineStyle: { color: CHART_COLORS.slate, width: 1.1, type: "dotted" },
          itemStyle: { color: CHART_COLORS.slate },
        },
        {
          name: "股票不划算线（偏贵）",
          type: "line",
          showSymbol: false,
          data: lower_band,
          lineStyle: { color: CHART_COLORS.vermilion, width: 1.4, type: "dashed" },
          itemStyle: { color: CHART_COLORS.vermilion },
        },
      ],
    };
  }, [data.erp]);

  // 2b. 为什么显得比国债划算？双因子拆解（股票自身 vs 国债降息）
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
      grid: { left: 50, right: 20, top: 38, bottom: 26 },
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
  }, [data.erp]);

  // 3. 19 只宽基 ETF 资金进出速度（5日真实脉冲 vs 20日平滑每周节奏，彻底区分不重叠）
  const etfFlowOption = useMemo<EChartsCoreOption | null>(() => {
    const { dates, rate_5d, rate_20d, rate_20d_cum, upper_band, lower_band } = data.etf_flow;
    if (dates.length < 2) return null;
    const fmt = (v: number | null | undefined) => (v !== null && v !== undefined ? `${v >= 0 ? "+" : ""}${v.toFixed(2)}%` : "—");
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
          return `
            <div style="font-weight:600;margin-bottom:4px">${dates[idx]}</div>
            <div>近 5 日累计份额变动（1周）：<b>${fmt(r5)}</b></div>
            <div>近 20 日平滑节奏（折算每5日）：<b>${fmt(r20)}</b></div>
            <div>近 20 日累计份额变动（1月）：<b>${fmt(r20c)}</b></div>
            <div style="margin-top:3px;padding-top:3px;border-top:1px solid rgba(24,27,34,0.08);font-size:11.5px;color:#667080">
              5 日正常波动轨：${fmt(lb)} ~ ${fmt(ub)}
            </div>
          `;
        },
      },
      legend: { type: "scroll", top: 0, left: 0, right: 0, textStyle: { color: CHART_COLORS.slate, fontSize: 11.5 } },
      grid: { left: 50, right: 24, top: 42, bottom: 52 },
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
        axisLabel: { formatter: "{value}%", color: CHART_COLORS.slate, fontSize: 11 },
        splitLine: { lineStyle: { color: CHART_COLORS.grid } },
      },
      series: [
        {
          name: "近5日累计变动（1周）",
          type: "line",
          showSymbol: false,
          data: rate_5d,
          lineStyle: { color: CHART_COLORS.ink, width: 2.1 },
          itemStyle: { color: CHART_COLORS.ink },
        },
        {
          name: "近20日平滑节奏（折算每5日）",
          type: "line",
          showSymbol: false,
          data: rate_20d,
          lineStyle: { color: CHART_COLORS.cobalt, width: 2 },
          itemStyle: { color: CHART_COLORS.cobalt },
        },
        {
          name: "大幅抄底线（5日上限）",
          type: "line",
          showSymbol: false,
          data: upper_band,
          lineStyle: { color: CHART_COLORS.teal, width: 1.2, type: "dashed" },
          itemStyle: { color: CHART_COLORS.teal },
        },
        {
          name: "大幅撤离线（5日下限）",
          type: "line",
          showSymbol: false,
          data: lower_band,
          lineStyle: { color: CHART_COLORS.vermilion, width: 1.2, type: "dashed" },
          itemStyle: { color: CHART_COLORS.vermilion },
        },
      ],
    };
  }, [data.etf_flow]);

  // 4. 7 大宽基 ETF 板块累计份额变动柱图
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
      grid: { left: 12, right: 62, top: 18, bottom: 24, containLabel: true },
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
        valueFormatter: (v: unknown) => (typeof v === "number" ? v.toLocaleString("zh-CN", { maximumFractionDigits: 1 }) : "—"),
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

  // 6. 沪深 300 股指期货年化折溢价
  const ifBasisOption = useMemo<EChartsCoreOption | null>(() => {
    const { dates, near_2, quarter_1, near_1 } = data.if_basis;
    if (dates.length < 2) return null;
    return {
      tooltip: {
        ...BASE_TOOLTIP,
        trigger: "axis",
        valueFormatter: (v: unknown) =>
          typeof v === "number" ? (v >= 0 ? `折价 ${v.toFixed(2)}%` : `溢价 ${Math.abs(v).toFixed(2)}%`) : "—",
      },
      legend: { type: "scroll", top: 0, left: 0, right: 0, textStyle: { color: CHART_COLORS.slate, fontSize: 11.5 } },
      grid: { left: 48, right: 28, top: 40, bottom: 28 },
      xAxis: {
        type: "category",
        data: dates,
        axisLabel: { color: CHART_COLORS.slate, fontSize: 11 },
        axisLine: { lineStyle: { color: CHART_COLORS.grid } },
      },
      yAxis: {
        type: "value",
        axisLabel: { formatter: "{value}%", color: CHART_COLORS.slate, fontSize: 11 },
        splitLine: { lineStyle: { color: CHART_COLORS.grid } },
      },
      series: [
        {
          name: "次月合约",
          type: "line",
          showSymbol: false,
          data: near_2,
          lineStyle: { color: CHART_COLORS.ink, width: 2.1 },
          markLine: {
            silent: true,
            symbol: "none",
            data: [
              {
                yAxis: 8,
                lineStyle: { color: CHART_COLORS.teal, type: "dashed" },
                label: {
                  formatter: "偏低门槛(折价8%)",
                  color: CHART_COLORS.teal,
                  backgroundColor: "rgba(255, 254, 251, 0.9)",
                  padding: [2, 5],
                  borderRadius: 4,
                  fontSize: 10.5,
                  position: "insideStartTop",
                },
              },
              {
                yAxis: -2,
                lineStyle: { color: CHART_COLORS.vermilion, type: "dashed" },
                label: {
                  formatter: "偏高门槛(溢价2%)",
                  color: CHART_COLORS.vermilion,
                  backgroundColor: "rgba(255, 254, 251, 0.9)",
                  padding: [2, 5],
                  borderRadius: 4,
                  fontSize: 10.5,
                  position: "insideStartBottom",
                },
              },
            ],
          },
        },
        {
          name: "当季合约",
          type: "line",
          showSymbol: false,
          data: quarter_1,
          lineStyle: { color: CHART_COLORS.cobalt, width: 1.7 },
        },
        {
          name: "当月合约",
          type: "line",
          showSymbol: false,
          data: near_1,
          lineStyle: { color: CHART_COLORS.slate, width: 1.2, type: "dotted" },
        },
      ],
    };
  }, [data.if_basis]);

  // 7. 国家队季报持股：双轴组合图（左轴=同标的环比增减柱图，右轴=持股总量放大折线，变化一目了然）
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
          axisLabel: { formatter: (v: number) => `${v >= 0 ? "+" : ""}${v.toFixed(1)}%`, color: CHART_COLORS.slate, fontSize: 10.5 },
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

  return (
    <div className="view-stack">
      <div className="toolbar stagger stagger-1">
        <div>
          <h1 style={{ fontFamily: "var(--font-serif)", fontSize: 22 }}>市场贵不贵、大资金在干嘛？</h1>
          <p className="card-guide" style={{ marginTop: 2 }}>
            所有图表支持鼠标悬停看精确日期数值，部分长周期图支持滚轮/滑块缩放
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

      {/* 估值对比 + 股债性价比 */}
      <div className="grid-2 stagger stagger-2">
        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">大盘股 vs 普通个股：估值贵不贵？</h2>
              <p className="card-guide">
                怎么看：越靠右说明在过去 5 年 / 10 年里越贵；超过 70% 偏贵，低于 30% 偏便宜
              </p>
            </div>
            {data.valuation_dispersion.as_of_date && (
              <span className="badge badge-na num">截至 {data.valuation_dispersion.as_of_date}</span>
            )}
          </div>
          <EChartBox option={dispersionOption} height={260} ariaLabel="大小盘估值位置对比图" />
        </section>

        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">买股票比买国债多赚多少？（股票回报 − 10年国债）</h2>
              <p className="card-guide">
                <strong>什么是“股债”？</strong>“股”= A股整体盈利回报（1 ÷ 市盈率，最新 {data.erp.latest?.ey_pct ?? "—"}），“债”= 10年期国债年化利率（最新{" "}
                {data.erp.latest?.cgb_pct ?? "—"}）。这条黑线是<strong>两者相减的差值</strong>（最新 {data.erp.latest?.erp_pct ?? "—"}），线越高说明买股票比买国债更划算。
              </p>
            </div>
          </div>
          <EChartBox option={erpOption} height={260} ariaLabel="股票相对国债性价比历史走势" />
        </section>
      </div>

      {/* 股债性价比驱动拆解 */}
      <section className="card stagger stagger-2">
        <div className="card-header">
          <div>
            <h2 className="card-title">为什么现在“股票显得比国债划算”？拆开看两个原因</h2>
            <p className="card-guide">
              把上图“当前比过去 10 年平均高出的部分”拆成两笔账：<strong>蓝线</strong> = 股票自身变便宜或盈利提升的贡献，
              <strong>琥珀线</strong> = 10年国债利率下降撑出来的贡献（两条线相加，就等于当前比 10 年平均高出的总幅度）
            </p>
          </div>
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
        <EChartBox option={erpDriversOption} height={220} ariaLabel="股债性价比双因子拆解" />
      </section>

      {/* 宽基 ETF 资金进出 + 7 大板块流向 */}
      <div className="grid-2 stagger stagger-3">
        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">19 只宽基 ETF 资金进出速度</h2>
              <p className="card-guide">
                怎么看：0 轴上方 = 大资金净申购（流入）。黑线看<strong>近 5 日（1周）</strong>脉冲，蓝线是<strong>近 20 日（1月）</strong>平均每周节奏（折算到同刻度便于对比）；黑线冲破绿虚线代表抄底意愿极强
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
              <h2 className="card-title">7 大主流宽基 ETF 板块：累计份额变动率</h2>
              <p className="card-guide">
                <strong>百分比含义：</strong>该板块 ETF 总份额相对 5 天前（近1周）或 20 天前（近1月）<strong>累计净增减了百分之几</strong>（非成交额环比，已剔除拆分干扰）；红向右 = 净流入，青向左 = 净流出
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
          <EChartBox option={etfFamilyOption} height={290} ariaLabel="7大宽基ETF板块资金流向" />
        </section>
      </div>

      {/* 港股风向标 */}
      <div className="grid-2 stagger stagger-3">
        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">港股风向标：恒生指数走势</h2>
              <p className="card-guide">怎么看：站在 60 日与 120 日均线上方说明海外资金风险偏好较强，反之偏弱</p>
            </div>
            {data.hk_trend.latest?.hsi_close != null && (
              <span className="badge badge-na num">最新 {data.hk_trend.latest.hsi_close.toLocaleString()}</span>
            )}
          </div>
          <EChartBox option={hsiOption} height={260} ariaLabel="恒生指数走势" />
        </section>

        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">港股风向标：恒生科技走势</h2>
              <p className="card-guide">怎么看：恒生科技对全球流动性与成长股情绪最敏感，重点看 60 日均线与近 3 月低点</p>
            </div>
            {data.hk_trend.latest?.hstech_close != null && (
              <span className="badge badge-na num">最新 {data.hk_trend.latest.hstech_close.toLocaleString()}</span>
            )}
          </div>
          <EChartBox option={hstechOption} height={260} ariaLabel="恒生科技走势" />
        </section>
      </div>

      {/* 股指期货情绪 + 国家队 */}
      <div className="grid-2 stagger stagger-4">
        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">沪深 300 股指期货年化折溢价</h2>
              <p className="card-guide">怎么看：正数代表期货比现货便宜（折价/偏谨慎）；超过 8% 说明对冲情绪偏极端</p>
            </div>
          </div>
          <EChartBox option={ifBasisOption} height={240} ariaLabel="沪深300股指期货折溢价" />
          {data.if_basis.latest_contracts.length > 0 && (
            <div className="table-wrap" style={{ marginTop: 12 }}>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>合约</th>
                    <th>剩余天数</th>
                    <th>期货点位</th>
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

        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">国家队季报持股趋势（单季增减 + 总量走势）</h2>
              <p className="card-guide">
                怎么看：<strong>红/青柱子（左轴）</strong>看每季“同一批股票”的持股增减幅（排除十大股东进出干扰，连续 2 季超 ±1% 才判方向变化）；<strong>黑折线（右轴放大）</strong>看合计总股数变化
              </p>
            </div>
            {data.national_team.latest && (
              <span className="badge badge-na num">
                {data.national_team.latest.report_period} · {data.national_team.latest.total_shares_yi}
              </span>
            )}
          </div>
          <EChartBox option={ntOption} height={310} ariaLabel="国家队季报持股趋势" />
        </section>
      </div>
    </div>
  );
}
