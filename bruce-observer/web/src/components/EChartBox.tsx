import { useEffect, useRef } from "react";
import * as echarts from "echarts/core";
import { BarChart, CustomChart, LineChart, ScatterChart } from "echarts/charts";
import {
  DataZoomComponent,
  GraphicComponent,
  GridComponent,
  LegendComponent,
  MarkAreaComponent,
  MarkLineComponent,
  MarkPointComponent,
  TooltipComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import type { EChartsCoreOption } from "echarts/core";
import type { ChartMilestone } from "../api/types";

echarts.use([
  LineChart,
  BarChart,
  ScatterChart,
  CustomChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  GraphicComponent,
  MarkLineComponent,
  MarkAreaComponent,
  MarkPointComponent,
  DataZoomComponent,
  CanvasRenderer,
]);

export const CHART_COLORS = {
  ink: "#181B22",
  slate: "#5A6270",
  grid: "rgba(24, 27, 34, 0.08)",
  vermilion: "#B83A2A",
  teal: "#1A6950",
  cobalt: "#22588C",
  amber: "#A66810",
  ochre: "#C48A2D",
  plum: "#6B4E71",
  surface: "#FFFEFB",
  hs300: "#B57A25",
};

export const BASE_TOOLTIP = {
  backgroundColor: "rgba(255, 254, 251, 0.96)",
  borderColor: "rgba(24, 27, 34, 0.12)",
  borderWidth: 1,
  padding: [10, 12],
  textStyle: {
    color: "#181B22",
    fontSize: 12.5,
    fontFamily: '"PingFang SC", "Hiragino Sans GB", sans-serif',
  },
  extraCssText:
    "box-shadow: 0 8px 24px -8px rgba(24,27,34,0.16); border-radius: 10px; font-variant-numeric: tabular-nums;",
};

export const HS300_RIGHT_AXIS = {
  type: "value" as const,
  name: "沪深300",
  nameGap: 8,
  nameTextStyle: { color: "#966218", fontSize: 10.5, fontWeight: 600 },
  scale: true,
  axisLabel: {
    color: "#966218",
    fontSize: 10.5,
    formatter: (v: number) => `${Math.round(v)}`,
  },
  splitLine: { show: false },
};

export function buildHs300OverlaySeries(
  hs300Close: (number | null)[] | undefined,
  yAxisIndex: number,
  milestones?: ChartMilestone[],
): Record<string, unknown> | null {
  if (!hs300Close || !hs300Close.some((v) => v !== null)) return null;
  const msData = (milestones ?? []).map((m) => ({
    xAxis: m.date,
    label: {
      formatter: m.label,
      position: "insideEndTop",
      rotate: 0,
      fontSize: 10,
      fontWeight: 600,
      color: "#7C5214",
      backgroundColor: "rgba(255, 250, 240, 0.95)",
      padding: [2, 5],
      borderRadius: 4,
      borderColor: "rgba(181, 122, 37, 0.42)",
      borderWidth: 1,
    },
    lineStyle: {
      color: "rgba(181, 122, 37, 0.55)",
      type: "dashed",
      width: 1.2,
    },
  }));

  return {
    name: "沪深300（右轴对照）",
    type: "line",
    yAxisIndex,
    showSymbol: false,
    smooth: 0.08,
    data: hs300Close,
    z: 5,
    lineStyle: { color: CHART_COLORS.hs300, width: 2.0, type: "solid" },
    itemStyle: { color: CHART_COLORS.hs300 },
    areaStyle: { color: "rgba(181, 122, 37, 0.10)" },
    markLine: msData.length > 0 ? { silent: true, symbol: "none", data: msData } : undefined,
  };
}

interface EChartBoxProps {
  option: EChartsCoreOption | null;
  height?: number;
  emptyText?: string;
  ariaLabel?: string;
  group?: string;
}

export function EChartBox({
  option,
  height = 290,
  emptyText = "当前区间暂无可用图表数据",
  ariaLabel,
  group,
}: EChartBoxProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<echarts.ECharts | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el || !option) {
      if (chartRef.current) {
        chartRef.current.dispose();
        chartRef.current = null;
      }
      return;
    }

    if (!chartRef.current) {
      chartRef.current = echarts.init(el, undefined, { renderer: "canvas" });
    }
    if (group) {
      chartRef.current.group = group;
      echarts.connect(group);
    }
    chartRef.current.setOption(option, { notMerge: true, lazyUpdate: false });

    const ro = new ResizeObserver(() => {
      chartRef.current?.resize();
    });
    ro.observe(el);

    return () => {
      ro.disconnect();
    };
  }, [option, group]);

  useEffect(() => {
    return () => {
      chartRef.current?.dispose();
      chartRef.current = null;
    };
  }, []);

  if (!option) {
    return (
      <div className="chart-empty" style={{ height }}>
        {emptyText}
      </div>
    );
  }

  return (
    <div
      ref={containerRef}
      role="img"
      aria-label={ariaLabel}
      style={{ width: "100%", height }}
    />
  );
}
