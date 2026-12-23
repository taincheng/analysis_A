import { useEffect, useMemo, useState } from "react";
import type { EChartsCoreOption } from "echarts/core";
import type { RangeKey, TapeChartsPayload, UniverseKey } from "../api/types";
import { ChartHelpTip, SubPageNav, type SubPageSection } from "../components/ChartChrome";
import {
  BASE_TOOLTIP,
  CHART_COLORS,
  EChartBox,
  HS300_RIGHT_AXIS,
  buildHs300OverlaySeries,
} from "../components/EChartBox";

interface TapeViewProps {
  data: TapeChartsPayload;
  range: RangeKey;
  universe: UniverseKey;
  focusAnchor?: string | null;
  hs300Overlay?: boolean;
  onRangeChange: (r: RangeKey) => void;
  onUniverseChange: (u: UniverseKey) => void;
  onToggleHs300?: () => void;
  onBackOverview?: () => void;
}

const RANGES: { key: RangeKey; label: string }[] = [
  { key: "90d", label: "近3月" },
  { key: "6m", label: "近6月" },
  { key: "1y", label: "近1年" },
];

const SECTIONS: SubPageSection[] = [
  { id: "sec-tape-summary", label: "盘面速览" },
  { id: "sec-tape-breadth", label: "广度与假红" },
  { id: "sec-tape-quadrant", label: "量能与5日轨迹" },
  { id: "sec-tape-pcr", label: "期权情绪 PCR" },
  { id: "sec-tape-backtest", label: "10年历史回测" },
];

function parseWinPct(txt: string): number {
  const m = txt.match(/(\d+(?:\.\d+)?)%/);
  return m ? Math.min(100, Math.max(0, Number(m[1]))) : 0;
}

export function TapeView({
  data,
  range,
  universe,
  focusAnchor,
  hs300Overlay = false,
  onRangeChange,
  onUniverseChange,
  onToggleHs300,
  onBackOverview,
}: TapeViewProps) {
  const [showHistory, setShowHistory] = useState(focusAnchor === "sec-tape-backtest");
  const [pcrMode, setPcrMode] = useState<"oi" | "vol">("oi");

  useEffect(() => {
    if (focusAnchor === "sec-tape-backtest") {
      setShowHistory(true);
    }
  }, [focusAnchor]);

  const latest = data.latest;

  // 检测当前区间内触发严格“权重假红”的交易日
  const fakeRedPoints = useMemo(() => {
    const { dates, breadth_pct, spread_pct, vol_ratio_20d } = data.series;
    const pts: { coord: [string, number]; spread: number; vr: number }[] = [];
    for (let i = 0; i < dates.length; i++) {
      const b = breadth_pct[i];
      const sp = spread_pct[i];
      const vr = vol_ratio_20d[i];
      if (b !== null && sp !== null && vr !== null && sp >= 10 && b <= 40 && vr >= 1.1) {
        pts.push({ coord: [dates[i], b], spread: sp, vr });
      }
    }
    return pts;
  }, [data.series]);

  // 1. 每日上涨占比 & 大小盘资金偏向（带 80%/20% 极区色带 + 严格假红三角标 + 可选沪深300背景线）
  const breadthSpreadOption = useMemo<EChartsCoreOption | null>(() => {
    const { dates, breadth_pct, spread_pct, n_up, n_down, regime_plain, hs300_close, milestones } =
      data.series;
    if (dates.length < 2) return null;

    const hsSeries = hs300Overlay ? buildHs300OverlaySeries(hs300_close, 2, milestones) : null;
    const hasHs = Boolean(hsSeries);

    const seriesList: Record<string, unknown>[] = [
      {
        name: "上涨家数占比",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        data: breadth_pct,
        z: 4,
        lineStyle: { color: CHART_COLORS.ink, width: 2 },
        itemStyle: { color: CHART_COLORS.ink },
        markArea: {
          silent: true,
          data: [
            [
              { yAxis: 80, itemStyle: { color: "rgba(184, 58, 42, 0.06)" } },
              { yAxis: 100 },
            ],
            [
              { yAxis: 0, itemStyle: { color: "rgba(26, 105, 80, 0.06)" } },
              { yAxis: 20 },
            ],
          ],
        },
        markLine: {
          silent: true,
          symbol: "none",
          data: [
            {
              yAxis: 80,
              lineStyle: { color: "rgba(184, 58, 42, 0.35)", type: "dotted", width: 1 },
              label: { formatter: "80% 普涨热区", position: "insideEndTop", fontSize: 9.5, color: CHART_COLORS.vermilion },
            },
            {
              yAxis: 50,
              lineStyle: { color: CHART_COLORS.slate, type: "dashed", width: 1 },
              label: {
                formatter: "50% 强弱线",
                position: "insideStartTop",
                fontSize: 10,
                color: CHART_COLORS.slate,
                backgroundColor: "rgba(255, 254, 251, 0.9)",
                padding: [2, 5],
                borderRadius: 4,
              },
            },
            {
              yAxis: 20,
              lineStyle: { color: "rgba(26, 105, 80, 0.38)", type: "dotted", width: 1 },
              label: { formatter: "20% 普跌冰点", position: "insideEndBottom", fontSize: 9.5, color: CHART_COLORS.teal },
            },
          ],
        },
        markPoint:
          fakeRedPoints.length > 0
            ? {
                symbol: "triangle",
                symbolSize: 10,
                itemStyle: { color: CHART_COLORS.vermilion, borderColor: "#FFFEFB", borderWidth: 1 },
                label: { show: false },
                data: fakeRedPoints.map((fp) => ({
                  name: "权重假红",
                  coord: fp.coord,
                  value: `假红`,
                })),
              }
            : undefined,
      },
      {
        name: "大小盘资金偏向（正=大盘吸金）",
        type: "bar",
        yAxisIndex: 1,
        z: 2,
        data: spread_pct.map((v) => ({
          value: v,
          itemStyle: {
            color: (v ?? 0) >= 0 ? "rgba(184, 58, 42, 0.5)" : "rgba(26, 105, 80, 0.5)",
            borderRadius: (v ?? 0) >= 0 ? [3, 3, 0, 0] : [0, 0, 3, 3],
          },
        })),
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
          const br = breadth_pct[idx];
          const sp = spread_pct[idx];
          const hs = hs300_close?.[idx];
          const isFake = fakeRedPoints.some((fp) => fp.coord[0] === dates[idx]);
          return `
            <div style="font-weight:600;margin-bottom:4px">${dates[idx]} · ${regime_plain[idx] ?? ""}${isFake ? ' <span style="color:#B83A2A">▲ 严格假红</span>' : ""}</div>
            <div>上涨占比：<b>${br !== null ? `${br.toFixed(1)}%` : "—"}</b>（涨 ${n_up[idx] ?? "—"} / 跌 ${n_down[idx] ?? "—"}）</div>
            <div>大小盘资金偏向：<b>${sp !== null ? `${sp >= 0 ? "+" : ""}${sp.toFixed(1)}%` : "—"}</b></div>
            ${hasHs && hs !== null && hs !== undefined ? `<div style="margin-top:3px;padding-top:3px;border-top:1px solid rgba(24,27,34,0.08)">沪深 300 收盘：<b>${hs.toLocaleString("zh-CN", { maximumFractionDigits: 1 })}</b></div>` : ""}
          `;
        },
      },
      legend: { type: "scroll", top: 0, left: 0, right: 0, textStyle: { color: CHART_COLORS.slate, fontSize: 11.5 } },
      grid: { left: 48, right: 48, top: 38, bottom: 52 },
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
          min: 0,
          max: 100,
          axisLabel: { formatter: "{value}%", color: CHART_COLORS.ink, fontSize: 11 },
          splitLine: { lineStyle: { color: CHART_COLORS.grid } },
        },
        {
          type: "value",
          axisLabel: { formatter: "{value}%", color: CHART_COLORS.cobalt, fontSize: 11 },
          splitLine: { show: false },
        },
        {
          type: "value",
          scale: true,
          show: false,
        },
      ],
      series: seriesList,
    };
  }, [data.series, fakeRedPoints, hs300Overlay]);

  // 2. 成交活跃度（量比，支持叠加沪深 300 右轴复盘对照）
  const volRatioOption = useMemo<EChartsCoreOption | null>(() => {
    const { dates, vol_ratio_20d, vol_ratio_60d, total_amount_yi, hs300_close, milestones } = data.series;
    if (dates.length < 2) return null;
    const hsSeries = hs300Overlay ? buildHs300OverlaySeries(hs300_close, 1, milestones) : null;
    const hasHs = Boolean(hsSeries);
    const seriesList: Record<string, unknown>[] = [
      {
        name: "相对近1月均量",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        data: vol_ratio_20d,
        lineStyle: { color: CHART_COLORS.cobalt, width: 2 },
        areaStyle: { color: "rgba(34, 88, 140, 0.06)" },
        markLine: {
          silent: true,
          symbol: "none",
          lineStyle: { color: CHART_COLORS.amber, type: "dashed" },
          label: {
            formatter: "1.0倍 平时水平",
            position: "insideStartTop",
            fontSize: 10.5,
            color: CHART_COLORS.amber,
            backgroundColor: "rgba(255, 254, 251, 0.9)",
            padding: [2, 5],
            borderRadius: 4,
          },
          data: [{ yAxis: 1.0 }],
        },
      },
      {
        name: "相对近3月均量",
        type: "line",
        yAxisIndex: 0,
        showSymbol: false,
        data: vol_ratio_60d,
        lineStyle: { color: CHART_COLORS.slate, width: 1.4, type: "dashed" },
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
          const v20 = vol_ratio_20d[idx];
          const v60 = vol_ratio_60d[idx];
          const amt = total_amount_yi[idx];
          const hs = hs300_close?.[idx];
          return `
            <div style="font-weight:600;margin-bottom:4px">${dates[idx]}</div>
            <div>当日成交额：<b>${amt !== null ? `${amt.toLocaleString()} 亿` : "—"}</b></div>
            <div>相对近1月均量：<b>${v20 !== null ? `${v20.toFixed(2)} 倍` : "—"}</b></div>
            <div>相对近3月均量：<b>${v60 !== null ? `${v60.toFixed(2)} 倍` : "—"}</b></div>
            ${hasHs && hs !== null && hs !== undefined ? `<div style="margin-top:3px;padding-top:3px;border-top:1px solid rgba(24,27,34,0.08)">沪深 300 收盘：<b>${hs.toLocaleString("zh-CN", { maximumFractionDigits: 1 })}</b></div>` : ""}
          `;
        },
      },
      legend: { type: "scroll", top: 0, left: 0, right: 0, textStyle: { color: CHART_COLORS.slate, fontSize: 11.5 } },
      grid: { left: 48, right: hasHs ? 54 : 20, top: 36, bottom: 26 },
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
          axisLabel: { formatter: "{value}x", color: CHART_COLORS.slate, fontSize: 11 },
          splitLine: { lineStyle: { color: CHART_COLORS.grid } },
        },
        ...(hasHs ? [HS300_RIGHT_AXIS] : []),
      ],
      series: seriesList,
    };
  }, [data.series, hs300Overlay]);

  // 3. 近 60 日「成交量 × 上涨占比」四象限 + 近 5 日情绪轨迹尾巴 + 四角象限水印
  const quadrantTrailMeta = useMemo(() => {
    const pts = data.quadrant;
    if (pts.length < 2) return null;
    const prev = pts[pts.length - 2];
    const curr = pts[pts.length - 1];
    const qName = (vr: number, br: number) =>
      vr >= 1.0
        ? br >= 50
          ? "放量普涨"
          : "放量分化/假红"
        : br >= 50
          ? "缩量普反"
          : "缩量偏冷";
    return {
      prevDate: prev.date.slice(5),
      currDate: curr.date.slice(5),
      prevQuad: qName(prev.vol_ratio_20d, prev.breadth_pct),
      currQuad: qName(curr.vol_ratio_20d, curr.breadth_pct),
      prevBr: prev.breadth_pct,
      currBr: curr.breadth_pct,
    };
  }, [data.quadrant]);

  const quadrantOption = useMemo<EChartsCoreOption | null>(() => {
    const pts = data.quadrant;
    if (!pts.length) return null;
    const tailLen = Math.min(5, pts.length);
    const tailPts = pts.slice(-tailLen);
    const histPts = pts.slice(0, Math.max(0, pts.length - tailLen)).map((p) => [
      p.vol_ratio_20d,
      p.breadth_pct,
      p.date,
      p.amount_yi,
    ]);
    const trailCoords = tailPts.map((p, idx) => ({
      value: [p.vol_ratio_20d, p.breadth_pct, p.date, p.amount_yi],
      symbolSize: idx === tailPts.length - 1 ? 15 : 8 + idx,
      itemStyle: {
        color: idx === tailPts.length - 1 ? CHART_COLORS.vermilion : CHART_COLORS.amber,
        borderColor: "#FFFEFB",
        borderWidth: idx === tailPts.length - 1 ? 2 : 1.5,
      },
      label: {
        show: idx === 0 || idx === tailPts.length - 1 || idx === tailPts.length - 2,
        position: idx === tailPts.length - 1 ? "top" : "bottom",
        formatter:
          idx === tailPts.length - 1
            ? `${data.is_historical ? "当日" : "最新"} ${p.date.slice(5)}`
            : p.date.slice(5),
        color: idx === tailPts.length - 1 ? CHART_COLORS.vermilion : CHART_COLORS.amber,
        fontWeight: idx === tailPts.length - 1 ? 700 : 600,
        fontSize: idx === tailPts.length - 1 ? 11 : 10,
      },
    }));

    return {
      tooltip: {
        ...BASE_TOOLTIP,
        trigger: "item",
        formatter: (p: unknown) => {
          const val = (p as { value?: [number, number, string, number | null] }).value;
          if (!val) return "";
          return `
            <div style="font-weight:600;margin-bottom:4px">${val[2]}</div>
            <div>上涨占比：<b>${val[1].toFixed(1)}%</b></div>
            <div>相对近1月成交：<b>${val[0].toFixed(2)} 倍</b></div>
            <div>成交额：<b>${val[3] !== null ? `${val[3].toLocaleString()} 亿` : "—"}</b></div>
          `;
        },
      },
      graphic: [
        {
          type: "text",
          left: 56,
          top: 30,
          silent: true,
          style: { text: "缩量普反", fill: "rgba(55, 61, 73, 0.34)", fontSize: 11, fontWeight: 600 },
        },
        {
          type: "text",
          right: 36,
          top: 30,
          silent: true,
          style: { text: "放量普涨", fill: "rgba(184, 58, 42, 0.38)", fontSize: 11, fontWeight: 600 },
        },
        {
          type: "text",
          left: 56,
          bottom: 44,
          silent: true,
          style: { text: "缩量偏冷", fill: "rgba(26, 105, 80, 0.38)", fontSize: 11, fontWeight: 600 },
        },
        {
          type: "text",
          right: 36,
          bottom: 44,
          silent: true,
          style: { text: "放量分化 / 假红", fill: "rgba(158, 99, 16, 0.42)", fontSize: 11, fontWeight: 600 },
        },
      ],
      grid: { left: 48, right: 28, top: 26, bottom: 36 },
      xAxis: {
        type: "value",
        name: "相对近1月成交倍数",
        nameLocation: "middle",
        nameGap: 22,
        scale: true,
        axisLabel: { formatter: "{value}x", color: CHART_COLORS.slate, fontSize: 11 },
        splitLine: { lineStyle: { color: CHART_COLORS.grid } },
      },
      yAxis: {
        type: "value",
        min: 0,
        max: 100,
        axisLabel: { formatter: "{value}%", color: CHART_COLORS.slate, fontSize: 11 },
        splitLine: { lineStyle: { color: CHART_COLORS.grid } },
      },
      series: [
        {
          name: "此前交易日",
          type: "scatter",
          symbolSize: 7,
          data: histPts,
          itemStyle: { color: "rgba(34, 88, 140, 0.28)" },
          markLine: {
            silent: true,
            symbol: "none",
            lineStyle: { color: CHART_COLORS.slate, type: "dashed", width: 1 },
            data: [
              { xAxis: 1.0, label: { show: false } },
              { yAxis: 50, label: { show: false } },
            ],
          },
        },
        {
          name: "近5日情绪轨迹",
          type: "line",
          smooth: 0.12,
          data: trailCoords,
          z: 5,
          lineStyle: { color: "rgba(166, 104, 16, 0.8)", width: 2, type: "solid" },
          symbol: "circle",
        },
      ],
    };
  }, [data.quadrant, data.is_historical]);

  // 4. 10 年大小盘资金偏向分布直方图
  const spreadHistOption = useMemo<EChartsCoreOption | null>(() => {
    if (!data.spread_history.has_data) return null;
    return {
      tooltip: {
        ...BASE_TOOLTIP,
        trigger: "axis",
        axisPointer: { type: "shadow" },
        valueFormatter: (v: unknown) => (typeof v === "number" ? `${v} 个交易日` : "—"),
      },
      grid: { left: 48, right: 20, top: 20, bottom: 52 },
      xAxis: {
        type: "category",
        data: data.spread_history.bin_labels,
        axisLabel: { color: CHART_COLORS.slate, fontSize: 10, rotate: 35 },
      },
      yAxis: {
        type: "value",
        axisLabel: { color: CHART_COLORS.slate, fontSize: 11 },
        splitLine: { lineStyle: { color: CHART_COLORS.grid } },
      },
      series: [
        {
          name: "出现天数",
          type: "bar",
          data: data.spread_history.counts,
          itemStyle: { color: CHART_COLORS.cobalt, borderRadius: [4, 4, 0, 0] },
        },
      ],
    };
  }, [data.spread_history]);

  return (
    <div className="view-stack">
      <div className="toolbar stagger stagger-1">
        <div>
          <h1 style={{ fontFamily: "var(--font-serif)", fontSize: 22 }}>近期盘面热不热？涨跌分布、成交与期权情绪</h1>
          <p className="card-guide" style={{ marginTop: 2 }}>
            短线节奏与做 T 显微镜：看赚钱效应（广度）、是否权重假红、近 5 日情绪轨迹与期权防守趋势
          </p>
        </div>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
          <div className="seg-group" role="group" aria-label="市场口径切换">
            <button
              type="button"
              className={`seg-btn ${universe === "sh_sz" ? "active" : ""}`}
              onClick={() => onUniverseChange("sh_sz")}
            >
              沪深两市（10年可比）
            </button>
            <button
              type="button"
              className={`seg-btn ${universe === "all_a" ? "active" : ""}`}
              onClick={() => onUniverseChange("all_a")}
            >
              全A市场（含北交所）
            </button>
          </div>
          <div className="seg-group" role="group" aria-label="盘面时间区间">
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
      </div>

      <SubPageNav
        sections={SECTIONS}
        onBackOverview={onBackOverview}
        hs300Overlay={hs300Overlay}
        hs300Available={Boolean(data.series.hs300_close?.some((v) => v !== null))}
        onToggleHs300={onToggleHs300}
      />

      {/* 最新交易日大白话总结 + 4 项 KPI */}
      {latest && (
        <section className="card stagger stagger-1" id="sec-tape-summary">
          <div className="card-header">
            <div>
              <h2 className="card-title">
                {data.universe_label} · {latest.trade_date} 盘面速览
              </h2>
              <p className="card-guide">{latest.tape_sentence}</p>
            </div>
            <span className="badge badge-info">{latest.regime_plain}</span>
          </div>
          <div className="grid-4">
            <div className="kpi-tile">
              <span className="kpi-label">上涨家数占比</span>
              <span className="kpi-value num">{latest.breadth_pct}</span>
              <span className="kpi-sub num">
                涨 {latest.n_up} · 跌 {latest.n_down} · 较前日 {latest.breadth_d1_txt}
              </span>
            </div>
            <div className="kpi-tile">
              <span className="kpi-label">大小盘资金偏向</span>
              <span className="kpi-value num">{latest.spread_pct}</span>
              <span className="kpi-sub">{latest.spread_plain}</span>
            </div>
            <div className="kpi-tile">
              <span className="kpi-label">当日成交额与活跃度</span>
              <span className="kpi-value num">{latest.total_amount_yi.toLocaleString()} 亿</span>
              <span className="kpi-sub num">
                较近1月 {latest.vol_compare_text}（{latest.vol_ratio_20d}）
              </span>
            </div>
            <div className="kpi-tile">
              <span className="kpi-label">涨跌资金强弱比</span>
              <span className="kpi-value num">{latest.trin}</span>
              <span className="kpi-sub">{latest.trin_plain}</span>
            </div>
          </div>
        </section>
      )}

      {/* 上涨占比 & 大小盘偏向主图 */}
      <section className="card stagger stagger-2" id="sec-tape-breadth">
        <div className="card-header">
          <div>
            <div className="chart-title-row">
              <h2 className="card-title">每日上涨占比与大小盘资金偏向</h2>
              <ChartHelpTip text="黑线为上涨家数占比（>80% 淡红区为普涨偏热，<20% 淡青区为普跌冰点）；柱子为额价差（红柱=资金偏向大盘权重，青柱=资金活跃在中小盘）。红三角标记历史上同时满足“额价差≥+10% + 广度≤40% + 放量”的严格权重假红日。" />
            </div>
            <p className="card-guide num">
              {latest
                ? `最新上涨占比 ${latest.breadth_pct}（较前日 ${latest.breadth_d1_txt}），额价差 ${latest.spread_pct}（${latest.spread_plain}）· 本区间出现 ${fakeRedPoints.length} 次严格权重假红`
                : "追踪个股赚钱效应与大小盘资金偏离"}
            </p>
          </div>
          {fakeRedPoints.length > 0 && (
            <span className="badge badge-high num">区间假红 {fakeRedPoints.length} 次</span>
          )}
        </div>
        <EChartBox option={breadthSpreadOption} height={315} ariaLabel="上涨占比与大小盘资金偏向" />
      </section>

      {/* 量比 + 近 5 日情绪四象限轨迹 */}
      <div className="grid-2 stagger stagger-2">
        <section className="card" id="sec-tape-vol">
          <div className="card-header">
            <div>
              <div className="chart-title-row">
                <h2 className="card-title">近期成交活跃度（相对均量倍数）</h2>
                <ChartHelpTip text="大于 1.0 倍表示比平时放量（分歧加大、换手充分），小于 1.0 倍表示缩量观望。放量本身不含方向，需结合右侧象限图中的上涨广度一起判断。" />
              </div>
              <p className="card-guide num">
                {latest
                  ? `最新两市成交 ${latest.total_amount_yi.toLocaleString()} 亿，较近 1 月${latest.vol_compare_text}（${latest.vol_ratio_20d}）`
                  : "追踪市场交投热度与放缩量节奏"}
              </p>
            </div>
            {latest && <span className="badge badge-neutral num">{latest.vol_ratio_20d}</span>}
          </div>
          <EChartBox option={volRatioOption} height={270} ariaLabel="成交活跃度走势" />
        </section>

        <section className="card" id="sec-tape-quadrant">
          <div className="card-header">
            <div>
              <div className="chart-title-row">
                <h2 className="card-title">近 60 日情绪四象限 & 近 5 日轨迹</h2>
                <ChartHelpTip text="横轴为相对近 1 月成交量倍数（1.0x 为放缩量线），纵轴为上涨家数占比（50% 为强弱线）。琥珀折线串起最近 5 个交易日的情绪移动路径，红点为最新交易日，一眼看清今天是从冰点反弹还是从高位回落。" />
              </div>
              <p className="card-guide num">
                {quadrantTrailMeta
                  ? `路径：${quadrantTrailMeta.prevDate}（${quadrantTrailMeta.prevQuad} ${quadrantTrailMeta.prevBr.toFixed(0)}%）→ ${quadrantTrailMeta.currDate}（${quadrantTrailMeta.currQuad} ${quadrantTrailMeta.currBr.toFixed(0)}%）`
                  : "追踪近 5 日量能与广度的情绪切换路径"}
              </p>
            </div>
            {quadrantTrailMeta && <span className="badge badge-info">{quadrantTrailMeta.currQuad}</span>}
          </div>
          <EChartBox option={quadrantOption} height={270} ariaLabel="成交量与上涨比例四象限及近5日轨迹" />
        </section>
      </div>

      {/* 期权避险情绪（严格 3 品种分开、成交比与持仓比切换分开看 + 叠加 5 日均线） */}
      <section className="card stagger stagger-3" id="sec-tape-pcr">
        <div className="card-header">
          <div>
            <div className="chart-title-row">
              <h2 className="card-title">期权避险情绪（大盘蓝筹 vs 中盘成长分开看）</h2>
              <ChartHelpTip text="PCR = 认沽÷认购，数值越高说明买下跌保险的人越多（防守偏浓），越低说明买涨进攻意愿越强。按纪律严格分开统计 300/500 品种且不把持仓比与成交比混在一轴；实线为当日读数、蓝线为 5 日趋势均线、虚线为 1.0 多空均衡线。" />
            </div>
            <p className="card-guide">
              {pcrMode === "oi"
                ? "当前展示「持仓比 (OI PCR)」：过滤日内噪音，更真实反映机构中期防守与对冲趋势"
                : "当前展示「日成交比 (Volume PCR)」：反映当日盘中短线多空搏杀脉冲"}
            </p>
          </div>
          <div className="seg-group" role="group" aria-label="期权口径切换">
            <button
              type="button"
              className={`seg-btn ${pcrMode === "oi" ? "active" : ""}`}
              onClick={() => setPcrMode("oi")}
            >
              持仓比（中期趋势）
            </button>
            <button
              type="button"
              className={`seg-btn ${pcrMode === "vol" ? "active" : ""}`}
              onClick={() => setPcrMode("vol")}
            >
              成交比（日内脉冲）
            </button>
          </div>
        </div>
        <div className="grid-3">
          {data.pcr.map((item) => {
            const primaryArr = pcrMode === "oi" ? item.oi_pcr : item.volume_pcr;
            const ma5Arr = pcrMode === "oi" ? item.oi_pcr_ma5 : item.volume_pcr_ma5;
            const latestVal = pcrMode === "oi" ? item.latest?.oi_pcr : item.latest?.volume_pcr;
            const latestMa5 = pcrMode === "oi" ? item.latest?.oi_pcr_ma5 : item.latest?.volume_pcr_ma5;
            const diffMa5 =
              latestVal !== null && latestVal !== undefined && latestMa5 !== null && latestMa5 !== undefined
                ? latestVal - latestMa5
                : null;
            const pcrDeltaBadge =
              diffMa5 === null
                ? null
                : diffMa5 >= 0.05
                  ? { text: `较5日均 +${diffMa5.toFixed(2)} · 防守抬升`, cls: "badge-high" }
                  : diffMa5 <= -0.05
                    ? { text: `较5日均 ${diffMa5.toFixed(2)} · 偏进攻`, cls: "badge-ok" }
                    : { text: "贴近5日均 · 平稳", cls: "badge-neutral" };

            const pcrOption: EChartsCoreOption | null =
              item.dates.length >= 2
                ? {
                    tooltip: {
                      ...BASE_TOOLTIP,
                      trigger: "axis",
                      valueFormatter: (v: unknown) => (typeof v === "number" ? v.toFixed(2) : "—"),
                    },
                    legend: { top: 0, left: 0, textStyle: { color: CHART_COLORS.slate, fontSize: 11 } },
                    grid: { left: 40, right: 14, top: 34, bottom: 24 },
                    xAxis: {
                      type: "category",
                      data: item.dates,
                      axisLabel: { color: CHART_COLORS.slate, fontSize: 10 },
                    },
                    yAxis: {
                      type: "value",
                      scale: true,
                      axisLabel: { color: CHART_COLORS.slate, fontSize: 10.5 },
                      splitLine: { lineStyle: { color: CHART_COLORS.grid } },
                    },
                    series: [
                      {
                        name: pcrMode === "oi" ? "持仓 PCR" : "日成交 PCR",
                        type: "line",
                        showSymbol: false,
                        data: primaryArr,
                        lineStyle: {
                          color: pcrMode === "oi" ? CHART_COLORS.vermilion : CHART_COLORS.ink,
                          width: 1.9,
                        },
                        itemStyle: {
                          color: pcrMode === "oi" ? CHART_COLORS.vermilion : CHART_COLORS.ink,
                        },
                        markLine: {
                          silent: true,
                          symbol: "none",
                          lineStyle: { color: "rgba(90, 98, 112, 0.42)", type: "dashed", width: 1 },
                          label: {
                            formatter: "1.0 均衡",
                            position: "insideEndTop",
                            fontSize: 9.5,
                            color: CHART_COLORS.slate,
                          },
                          data: [{ yAxis: 1.0 }],
                        },
                      },
                      {
                        name: "5日趋势均线",
                        type: "line",
                        showSymbol: false,
                        smooth: 0.15,
                        data: ma5Arr,
                        lineStyle: { color: CHART_COLORS.cobalt, width: 1.7, type: "dashed" },
                        itemStyle: { color: CHART_COLORS.cobalt },
                      },
                    ],
                  }
                : null;
            return (
              <div
                key={item.variety_code}
                style={{
                  background: "var(--surface-tint)",
                  borderRadius: "var(--radius-md)",
                  padding: "14px",
                  boxShadow: "0 0 0 1px var(--hairline)",
                }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 6, marginBottom: 8 }}>
                  <div>
                    <div style={{ fontWeight: 650, fontSize: 14 }}>{item.title}</div>
                    {item.latest && (
                      <div className="num" style={{ fontSize: 12, color: "var(--ink-muted)", marginTop: 2 }}>
                        当前 <strong>{latestVal?.toFixed(2) ?? "—"}</strong> · 5日均{" "}
                        <strong>{latestMa5?.toFixed(2) ?? "—"}</strong> · {item.latest.trade_date}
                      </div>
                    )}
                  </div>
                  <div style={{ display: "flex", gap: 4, flexWrap: "wrap", justifyContent: "flex-end" }}>
                    {pcrDeltaBadge && (
                      <span className={`badge ${pcrDeltaBadge.cls} num`} style={{ fontSize: 11, padding: "2px 7px" }}>
                        {pcrDeltaBadge.text}
                      </span>
                    )}
                    {item.latest?.is_expiry_week && (
                      <span className="badge badge-neutral" style={{ fontSize: 11, padding: "2px 7px" }}>
                        行权周
                      </span>
                    )}
                  </div>
                </div>
                <EChartBox option={pcrOption} height={205} ariaLabel={item.title} />
              </div>
            );
          })}
        </div>
      </section>

      {/* 10 年历史统计参考（按需展开，支持从总览一键跳转自动展开） */}
      <section className="card stagger stagger-4" id="sec-tape-backtest">
        <div className="card-header" style={{ marginBottom: showHistory ? 14 : 0 }}>
          <div>
            <h2 className="card-title">过去 10 年历史统计参照（回测与极端日记录）</h2>
            <p className="card-guide">用于对照历史上相似市场状态下的后续表现分布，不做预测</p>
          </div>
          <button type="button" className="pill-btn" onClick={() => setShowHistory((v) => !v)}>
            {showHistory ? "收起历史参照" : "展开 10 年历史参照"}
          </button>
        </div>

        {showHistory && (
          <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
            {data.research_baselines.has_backtest && data.research_baselines.l1_l2_rows.length > 0 && (
              <div>
                {data.research_baselines.current_match_note && (
                  <p style={{ fontSize: 13.5, color: "var(--ink-secondary)", marginBottom: 10 }}>
                    {data.research_baselines.current_match_note}
                  </p>
                )}
                <div className="table-wrap">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>中长期历史场景</th>
                        <th>历史样本</th>
                        <th>后 3 月收益中位数</th>
                        <th>后 3 月上涨比例</th>
                        <th>后 6 月平均收益</th>
                        <th>后 6 月上涨比例</th>
                        <th>后 3 月极端回撤</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.research_baselines.l1_l2_rows.map((r) => {
                        const wp = parseWinPct(r.h1_win);
                        return (
                          <tr key={r.cohort_id} className={r.is_match ? "row-highlight" : ""}>
                            <td>
                              {r.label} {r.is_match && <span className="badge badge-neutral">当前参照</span>}
                            </td>
                            <td className="num">{r.days_ep}</td>
                            <td className="num">{r.h1_median}</td>
                            <td className="num">
                              <div className="win-bar-cell">
                                <span>{r.h1_win}</span>
                                <span className="win-bar-track">
                                  <span
                                    className={`win-bar-fill ${wp >= 65 ? "is-high" : wp <= 45 ? "is-low" : ""}`}
                                    style={{ width: `${wp}%` }}
                                  />
                                </span>
                              </div>
                            </td>
                            <td className="num">{r.h2_mean}</td>
                            <td className="num">{r.h2_win}</td>
                            <td className="num">{r.h1_worst_mdd}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            {data.spread_history.has_data && (
              <div>
                <div style={{ fontWeight: 650, fontSize: 14.5, marginBottom: 4 }}>
                  过去 10 年大小盘资金偏向分布（{data.spread_history.sample_days.toLocaleString()} 个交易日）
                </div>
                {data.spread_history.stats && (
                  <p className="card-guide num" style={{ marginTop: 0, marginBottom: 10 }}>
                    历史平均 {data.spread_history.stats.mean} · 5% 极端偏向中小盘 {data.spread_history.stats.p5} · 95%
                    极端偏向大盘 {data.spread_history.stats.p95}
                  </p>
                )}
                <EChartBox option={spreadHistOption} height={220} ariaLabel="10年大小盘资金偏向分布" />
              </div>
            )}
          </div>
        )}
      </section>
    </div>
  );
}
