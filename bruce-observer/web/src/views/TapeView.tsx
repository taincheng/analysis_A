import { useMemo, useState } from "react";
import type { EChartsCoreOption } from "echarts/core";
import type { RangeKey, TapeChartsPayload, UniverseKey } from "../api/types";
import { BASE_TOOLTIP, CHART_COLORS, EChartBox } from "../components/EChartBox";

interface TapeViewProps {
  data: TapeChartsPayload;
  range: RangeKey;
  universe: UniverseKey;
  onRangeChange: (r: RangeKey) => void;
  onUniverseChange: (u: UniverseKey) => void;
}

const RANGES: { key: RangeKey; label: string }[] = [
  { key: "90d", label: "近3月" },
  { key: "6m", label: "近6月" },
  { key: "1y", label: "近1年" },
];

export function TapeView({ data, range, universe, onRangeChange, onUniverseChange }: TapeViewProps) {
  const [showHistory, setShowHistory] = useState(false);
  const latest = data.latest;

  // 1. 每日上涨占比 & 大小盘资金偏向
  const breadthSpreadOption = useMemo<EChartsCoreOption | null>(() => {
    const { dates, breadth_pct, spread_pct, n_up, n_down, regime_plain } = data.series;
    if (dates.length < 2) return null;
    return {
      tooltip: {
        ...BASE_TOOLTIP,
        trigger: "axis",
        formatter: (params: unknown) => {
          const arr = Array.isArray(params) ? params : [params];
          const idx = (arr[0] as { dataIndex?: number })?.dataIndex ?? 0;
          const br = breadth_pct[idx];
          const sp = spread_pct[idx];
          return `
            <div style="font-weight:600;margin-bottom:4px">${dates[idx]} · ${regime_plain[idx] ?? ""}</div>
            <div>上涨占比：<b>${br !== null ? `${br.toFixed(1)}%` : "—"}</b>（涨 ${n_up[idx] ?? "—"} / 跌 ${n_down[idx] ?? "—"}）</div>
            <div>大小盘资金偏向：<b>${sp !== null ? `${sp >= 0 ? "+" : ""}${sp.toFixed(1)}%` : "—"}</b></div>
          `;
        },
      },
      legend: { top: 0, left: 0, textStyle: { color: CHART_COLORS.slate, fontSize: 11.5 } },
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
      ],
      series: [
        {
          name: "上涨家数占比",
          type: "line",
          yAxisIndex: 0,
          showSymbol: false,
          data: breadth_pct,
          lineStyle: { color: CHART_COLORS.ink, width: 2 },
          markLine: {
            silent: true,
            symbol: "none",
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
            data: [{ yAxis: 50 }],
          },
        },
        {
          name: "大小盘资金偏向（正=大盘吸金）",
          type: "bar",
          yAxisIndex: 1,
          data: spread_pct.map((v) => ({
            value: v,
            itemStyle: {
              color: (v ?? 0) >= 0 ? "rgba(184, 58, 42, 0.55)" : "rgba(26, 105, 80, 0.55)",
              borderRadius: (v ?? 0) >= 0 ? [3, 3, 0, 0] : [0, 0, 3, 3],
            },
          })),
        },
      ],
    };
  }, [data.series]);

  // 2. 成交活跃度（量比）
  const volRatioOption = useMemo<EChartsCoreOption | null>(() => {
    const { dates, vol_ratio_20d, vol_ratio_60d, total_amount_yi } = data.series;
    if (dates.length < 2) return null;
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
          return `
            <div style="font-weight:600;margin-bottom:4px">${dates[idx]}</div>
            <div>当日成交额：<b>${amt !== null ? `${amt.toLocaleString()} 亿` : "—"}</b></div>
            <div>相对近1月均量：<b>${v20 !== null ? `${v20.toFixed(2)} 倍` : "—"}</b></div>
            <div>相对近3月均量：<b>${v60 !== null ? `${v60.toFixed(2)} 倍` : "—"}</b></div>
          `;
        },
      },
      legend: { top: 0, left: 0, textStyle: { color: CHART_COLORS.slate, fontSize: 11.5 } },
      grid: { left: 48, right: 20, top: 36, bottom: 26 },
      xAxis: {
        type: "category",
        data: dates,
        axisLabel: { color: CHART_COLORS.slate, fontSize: 11 },
        axisLine: { lineStyle: { color: CHART_COLORS.grid } },
      },
      yAxis: {
        type: "value",
        scale: true,
        axisLabel: { formatter: "{value}x", color: CHART_COLORS.slate, fontSize: 11 },
        splitLine: { lineStyle: { color: CHART_COLORS.grid } },
      },
      series: [
        {
          name: "相对近1月均量",
          type: "line",
          showSymbol: false,
          data: vol_ratio_20d,
          lineStyle: { color: CHART_COLORS.cobalt, width: 2 },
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
          showSymbol: false,
          data: vol_ratio_60d,
          lineStyle: { color: CHART_COLORS.slate, width: 1.4, type: "dashed" },
        },
      ],
    };
  }, [data.series]);

  // 3. 成交量 vs 上涨广度四象限散点
  const quadrantOption = useMemo<EChartsCoreOption | null>(() => {
    const pts = data.quadrant;
    if (!pts.length) return null;
    const histPts = pts.filter((p) => !p.is_latest).map((p) => [p.vol_ratio_20d, p.breadth_pct, p.date, p.amount_yi]);
    const latestPt = pts.find((p) => p.is_latest);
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
      grid: { left: 48, right: 30, top: 28, bottom: 36 },
      xAxis: {
        type: "value",
        name: "成交量倍数",
        nameLocation: "middle",
        nameGap: 22,
        scale: true,
        axisLabel: { color: CHART_COLORS.slate, fontSize: 11 },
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
          name: "近60日交易日",
          type: "scatter",
          symbolSize: 8,
          data: histPts,
          itemStyle: { color: "rgba(34, 88, 140, 0.45)" },
          markLine: {
            silent: true,
            symbol: "none",
            lineStyle: { color: CHART_COLORS.slate, type: "dashed", width: 1 },
            data: [
              {
                xAxis: 1.0,
                label: {
                  formatter: "放量线 1.0x",
                  position: "insideEndTop",
                  fontSize: 10,
                  color: CHART_COLORS.slate,
                  backgroundColor: "rgba(255, 254, 251, 0.9)",
                  padding: [2, 4],
                  borderRadius: 3,
                },
              },
              {
                yAxis: 50,
                label: {
                  formatter: "普涨线 50%",
                  position: "insideStartTop",
                  fontSize: 10,
                  color: CHART_COLORS.slate,
                  backgroundColor: "rgba(255, 254, 251, 0.9)",
                  padding: [2, 4],
                  borderRadius: 3,
                },
              },
            ],
          },
        },
        ...(latestPt
          ? [
              {
                name: "最新交易日",
                type: "scatter",
                symbolSize: 15,
                data: [[latestPt.vol_ratio_20d, latestPt.breadth_pct, latestPt.date, latestPt.amount_yi]],
                itemStyle: {
                  color: CHART_COLORS.vermilion,
                  borderColor: "#FFFEFB",
                  borderWidth: 2,
                },
                label: {
                  show: true,
                  position: "top",
                  formatter: `${data.is_historical ? "当日" : "最新"} ${latestPt.date.slice(5)}`,
                  color: CHART_COLORS.vermilion,
                  fontWeight: 700,
                  fontSize: 11,
                },
              },
            ]
          : []),
      ],
    };
  }, [data.quadrant]);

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
            短线重点看赚钱效应（上涨家数）、资金是否扎堆大盘权重、成交有没有放量，以及期权避险情绪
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

      {/* 最新交易日大白话总结 + 4 项 KPI */}
      {latest && (
        <section className="card stagger stagger-1">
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
      <section className="card stagger stagger-2">
        <div className="card-header">
          <div>
            <h2 className="card-title">每日上涨占比与大小盘资金偏向</h2>
            <p className="card-guide">
              怎么看：黑线低于 50% 且红柱很高，往往意味着“大盘权重硬撑指数、多数普通个股在跌”
            </p>
          </div>
        </div>
        <EChartBox option={breadthSpreadOption} height={310} ariaLabel="上涨占比与大小盘资金偏向" />
      </section>

      {/* 量比 + 四象限 */}
      <div className="grid-2 stagger stagger-2">
        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">近期成交活跃度（相对均量倍数）</h2>
              <p className="card-guide">怎么看：大于 1.0 倍表示比平时放量，小于 1.0 倍表示缩量观望</p>
            </div>
          </div>
          <EChartBox option={volRatioOption} height={260} ariaLabel="成交活跃度走势" />
        </section>

        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">近 60 日「成交量 × 上涨占比」四象限</h2>
              <p className="card-guide">
                怎么看：右上角 = 放量普涨，右下角 = 放量少数股涨，左下角 = 缩量偏冷；红点为最新交易日
              </p>
            </div>
          </div>
          <EChartBox option={quadrantOption} height={260} ariaLabel="成交量与上涨比例四象限" />
        </section>
      </div>

      {/* 期权避险情绪（严格 3 品种分开、成交比与持仓比分开） */}
      <section className="card stagger stagger-3">
        <div className="card-header">
          <div>
            <h2 className="card-title">期权避险情绪（大盘蓝筹 vs 中盘成长分开看）</h2>
            <p className="card-guide">
              怎么看：数值越高说明买看跌期权对冲的人越多（避险情绪偏浓）；沪深 300 与中证 500、成交比与持仓比严格分开统计
            </p>
          </div>
        </div>
        <div className="grid-3">
          {data.pcr.map((item) => {
            const pcrOption: EChartsCoreOption | null =
              item.dates.length >= 2
                ? {
                    tooltip: {
                      ...BASE_TOOLTIP,
                      trigger: "axis",
                      valueFormatter: (v: unknown) => (typeof v === "number" ? v.toFixed(2) : "—"),
                    },
                    legend: { top: 0, left: 0, textStyle: { color: CHART_COLORS.slate, fontSize: 11 } },
                    grid: { left: 40, right: 12, top: 34, bottom: 24 },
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
                        name: "日成交看跌/看涨比",
                        type: "line",
                        showSymbol: false,
                        data: item.volume_pcr,
                        lineStyle: { color: CHART_COLORS.ink, width: 1.8 },
                      },
                      {
                        name: "持仓看跌/看涨比",
                        type: "line",
                        showSymbol: false,
                        data: item.oi_pcr,
                        lineStyle: { color: CHART_COLORS.vermilion, width: 1.8, type: "dashed" },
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
                        成交比 {item.latest.volume_pcr?.toFixed(2) ?? "—"} · 持仓比 {item.latest.oi_pcr?.toFixed(2) ?? "—"} ·{" "}
                        {item.latest.trade_date}
                      </div>
                    )}
                  </div>
                  {item.latest?.is_expiry_week && <span className="badge badge-neutral">行权周</span>}
                </div>
                <EChartBox option={pcrOption} height={200} ariaLabel={item.title} />
              </div>
            );
          })}
        </div>
      </section>

      {/* 10 年历史统计参考（按需展开） */}
      <section className="card stagger stagger-4">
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
                      {data.research_baselines.l1_l2_rows.map((r) => (
                        <tr key={r.cohort_id} className={r.is_match ? "row-highlight" : ""}>
                          <td>
                            {r.label} {r.is_match && <span className="badge badge-neutral">当前参照</span>}
                          </td>
                          <td className="num">{r.days_ep}</td>
                          <td className="num">{r.h1_median}</td>
                          <td className="num">{r.h1_win}</td>
                          <td className="num">{r.h2_mean}</td>
                          <td className="num">{r.h2_win}</td>
                          <td className="num">{r.h1_worst_mdd}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}

            {data.spread_history.has_data && (
              <div>
                <div style={{ display: "flex", justifyContent: "space-between", flexWrap: "wrap", gap: 8, marginBottom: 8 }}>
                  <strong style={{ fontSize: 14 }}>过去 10 年大小盘资金偏向分布（{data.spread_history.sample_days} 个交易日）</strong>
                  {data.spread_history.stats && (
                    <span className="num" style={{ fontSize: 12.5, color: "var(--ink-muted)" }}>
                      均值 {data.spread_history.stats.mean} · 中位数 {data.spread_history.stats.p50} · 5%~95% 区间{" "}
                      {data.spread_history.stats.p5} ~ {data.spread_history.stats.p95}
                    </span>
                  )}
                </div>
                <EChartBox option={spreadHistOption} height={215} ariaLabel="10年大小盘资金偏向分布" />
              </div>
            )}
          </div>
        )}
      </section>
    </div>
  );
}
