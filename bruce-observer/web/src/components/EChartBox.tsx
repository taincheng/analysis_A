import { useEffect, useRef } from "react";
import * as echarts from "echarts/core";
import { BarChart, CustomChart, LineChart, ScatterChart } from "echarts/charts";
import {
  DataZoomComponent,
  GridComponent,
  LegendComponent,
  MarkAreaComponent,
  MarkLineComponent,
  MarkPointComponent,
  TooltipComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import type { EChartsCoreOption } from "echarts/core";

echarts.use([
  LineChart,
  BarChart,
  ScatterChart,
  CustomChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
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

interface EChartBoxProps {
  option: EChartsCoreOption | null;
  height?: number;
  emptyText?: string;
  ariaLabel?: string;
}

export function EChartBox({
  option,
  height = 290,
  emptyText = "当前区间暂无可用图表数据",
  ariaLabel,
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
    chartRef.current.setOption(option, { notMerge: true, lazyUpdate: true });

    const ro = new ResizeObserver(() => {
      chartRef.current?.resize();
    });
    ro.observe(el);

    return () => {
      ro.disconnect();
    };
  }, [option]);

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
