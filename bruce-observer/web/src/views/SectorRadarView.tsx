import { useEffect, useMemo, useRef, useState } from "react";
import type { EChartsCoreOption } from "echarts/core";
import {
  AlertTriangle,
  ArrowLeft,
  ChevronDown,
  ChevronRight,
  Flame,
  HelpCircle,
  Layers,
  ShieldAlert,
  TrendingDown,
  TrendingUp,
} from "lucide-react";
import { api } from "../api/client";
import type {
  SectorRadarDetailPayload,
  SectorRadarEtfRow,
  SectorRadarPayload,
} from "../api/types";
import { BASE_TOOLTIP, CHART_COLORS, EChartBox } from "../components/EChartBox";

interface SectorRadarViewProps {
  data: SectorRadarPayload;
  selectedDate: string | null;
  onBackOverview: () => void;
}

type GroupFilter = "all" | "tech" | "growth" | "fin_cyc";

const GROUP_OPTIONS: { key: GroupFilter; label: string }[] = [
  { key: "all", label: "全部 18 只" },
  { key: "tech", label: "科技 / AI / 消费电子" },
  { key: "growth", label: "制造 / 成长 / 医药" },
  { key: "fin_cyc", label: "金融 / 消费 / 周期 / 红利" },
];

function fmtPct(v: number | null | undefined, digits = 2, signed = true): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  const prefix = signed && v > 0 ? "+" : "";
  return `${prefix}${v.toFixed(digits)}%`;
}

function fmtNum(v: number | null | undefined, digits = 2, signed = false): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  const prefix = signed && v > 0 ? "+" : "";
  return `${prefix}${v.toFixed(digits)}`;
}

function retColor(v: number | null | undefined): string {
  if (v === null || v === undefined) return "var(--ink-muted)";
  if (v > 0) return "var(--vermilion)";
  if (v < 0) return "var(--teal)";
  return "var(--ink-secondary)";
}

function alertBadgeStyle(level: string): { background: string; color: string; border?: string } {
  switch (level) {
    case "red_blackswan":
      return { background: "#9e1f14", color: "#fffefb" };
    case "red_crowd":
      return { background: "var(--vermilion-bg)", color: "var(--vermilion)", border: "1px solid rgba(184,58,42,0.28)" };
    case "orange_crowd":
      return { background: "rgba(196, 108, 18, 0.14)", color: "#a14e08", border: "1px solid rgba(196,108,18,0.28)" };
    case "yellow_vol":
      return { background: "var(--cobalt-bg)", color: "var(--cobalt)" };
    case "yellow_watch":
      return { background: "var(--amber-bg)", color: "var(--amber)" };
    case "pullback_release":
      return {
        background: "rgba(56, 75, 108, 0.12)",
        color: "#2f4368",
        border: "1px solid rgba(56, 75, 108, 0.28)",
      };
    case "low_crowd_uptrend":
      return {
        background: "var(--teal-bg)",
        color: "var(--teal)",
        border: "1px solid rgba(26, 105, 80, 0.30)",
      };
    default:
      return { background: "var(--neutral-bg)", color: "var(--ink-muted)" };
  }
}

interface AlertStatusGuideItem {
  level: string;
  label: string;
  nature: string;
  trigger: string;
  meaning: string;
}

const ALERT_STATUS_GUIDE: AlertStatusGuideItem[] = [
  {
    level: "red_blackswan",
    label: "黑天鹅熔断",
    nature: "极端顶部风险",
    trigger: "盘前终审完备 + 脆性评分 6/6 全亮（不受牛市门控降级）",
    meaning:
      "高位拥挤、龙头失血、量价衰竭、份额逆势净赎回、两融接力与全A跌股穿透 6 维共振，结构已极度脆弱，次日易现非对称急跌。",
  },
  {
    level: "red_crowd",
    label: "极端拥挤",
    nature: "高危顶部过热",
    trigger: "非牛市门控 + 盘前终审完备 + 综合拥挤度 Z ≥ +1.3",
    meaning:
      "量能、5日份额申购、前4重仓两融杠杆与阳线实体四维全面过热；在震荡/偏弱环境下缺乏持续增量承接，短期回撤风险显著偏高。",
  },
  {
    level: "orange_crowd",
    label: "高危拥挤 / 晚间拥挤预警",
    nature: "中高危拥挤警戒",
    trigger: "非牛市门控 +（终审 +1.0 ≤ Z < +1.3，或晚间/终审无两融拥挤 ≥ 2/3）",
    meaning:
      "资金显著扎堆进入危险区，但未破 +1.3 极端红线；晚间份额先触发时标「晚间拥挤预警」，次日 08:50 补齐两融后确认是否升级。",
  },
  {
    level: "yellow_vol",
    label: "牛市高波剧震",
    nature: "牛市波动提示",
    trigger: "共振牛市门控（沪深300上升 + 恒指上升/突破）下触发 Z ≥ +1.0 或晚间 ≥ 2/3",
    meaning:
      "板块同样高度拥挤，但宏观处于 A/H 共振主升期；历史上高拥挤更偏向剧烈洗盘震荡而非必然单边见顶，自动由红/橙降级提醒防追高剧震。",
  },
  {
    level: "yellow_watch",
    label: "局部过热/脆性盯防",
    nature: "轻度异动观察",
    trigger: "盘后 4 项脆性全亮（4/4）或 20D 量比 ≥ 1.5x（未补份额两融前标「盘后重点盯防」）",
    meaning:
      "盘面出现单点异动（显著放量，或盘后量价与龙头脆性全亮但晚间份额/两融暂未共振升级），需重点盯紧后续演变。",
  },
  {
    level: "pullback_release",
    label: "回调释压",
    nature: "下跌出清态",
    trigger: "未触发以上 5 档预警，且单日跌幅 ≤ -3%（或跌 ≤ -2% 且 ≥ 3 只前十重仓入全A跌股Top50）",
    meaning:
      "非顶部预警，也不等于见底买点。表示前期拥挤筹码正在大跌或重仓集中杀跌中出清，需继续观察份额是否止赎、两融降杠杆及重仓退出跌股榜。",
  },
  {
    level: "low_crowd_uptrend",
    label: "低拥挤走强",
    nature: "正面观察态",
    trigger:
      "盘前终审 + 四层门控（L1非偏紧、沪深300非弱熊、L2 19宽基未极端撤离）+ 多头排列(close>MA20>MA60) + 收涨且龙头>0.5% + 跌股穿透0 + Z<0.4 + 两融Z<0.3",
    meaning:
      "经四层回测验证的趋势健康且筹码未挤观察态（非自动买点）。L1 偏松或全A广度偏暖时质量更高；建议联动红灯预警主动止盈与收盘动态移动风控（-2.5×vol20，[4%,12%]）。",
  },
  {
    level: "green",
    label: "正常/冷清",
    nature: "平稳常规态",
    trigger: "以上 7 档均未触发（若终审综合 Z ≤ -1.0，在诊断要点附注「极低拥挤备注」）",
    meaning:
      "当日涨跌温和，量比、份额申赎、溢价与重仓两融均无明显拥挤、集中杀跌或低拥挤多头共振，属于常规中性状态。",
  },
];

const ALERT_STATUS_MAP: Record<string, AlertStatusGuideItem> = Object.fromEntries(
  ALERT_STATUS_GUIDE.map((item) => [item.level, item]),
);

function renderAlertBadge(level: string, label: string, withTooltip = true) {
  const info = ALERT_STATUS_MAP[level];
  const tip = withTooltip && info ? `${info.nature}｜${info.trigger}。${info.meaning}` : undefined;
  return (
    <span className="badge" style={alertBadgeStyle(level)} title={tip}>
      {level.startsWith("red") && <Flame size={12} />}
      {level === "orange_crowd" && <AlertTriangle size={12} />}
      {level === "pullback_release" && <TrendingDown size={12} />}
      {level === "low_crowd_uptrend" && <TrendingUp size={12} />}
      {label}
    </span>
  );
}

export function SectorRadarView({ data, selectedDate, onBackOverview }: SectorRadarViewProps) {
  const [groupFilter, setGroupFilter] = useState<GroupFilter>("all");
  const [selectedCode, setSelectedCode] = useState<string | null>(null);
  const [detail, setDetail] = useState<SectorRadarDetailPayload | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [onlyHitDecliners, setOnlyHitDecliners] = useState(true);
  const [guideOpen, setGuideOpen] = useState(false);
  const guideRef = useRef<HTMLDivElement | null>(null);

  const openAndScrollGuide = () => {
    setGuideOpen(true);
    window.requestAnimationFrame(() => {
      guideRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  };

  const filteredEtfs = useMemo<SectorRadarEtfRow[]>(() => {
    if (groupFilter === "all") return data.etfs;
    return data.etfs.filter((e) => e.sector_group === groupFilter);
  }, [data.etfs, groupFilter]);

  // 默认自动选中当前列表中排第一的高优先级 ETF
  useEffect(() => {
    if (filteredEtfs.length === 0) {
      setSelectedCode(null);
      return;
    }
    if (!selectedCode || !filteredEtfs.some((e) => e.thscode === selectedCode)) {
      setSelectedCode(filteredEtfs[0].thscode);
    }
  }, [filteredEtfs, selectedCode]);

  // 拉取选中 ETF 的 60 日拥挤度走势与前十重仓明细
  useEffect(() => {
    if (!selectedCode) {
      setDetail(null);
      return;
    }
    let cancelled = false;
    setDetailLoading(true);
    api
      .getSectorRadarDetail(selectedCode, selectedDate, 60)
      .then((res) => {
        if (!cancelled) setDetail(res);
      })
      .catch(() => {
        if (!cancelled) setDetail(null);
      })
      .finally(() => {
        if (!cancelled) setDetailLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedCode, selectedDate, data.report_date]);

  const detailOption = useMemo<EChartsCoreOption | null>(() => {
    if (!detail || !detail.found || detail.history.dates.length === 0) return null;
    const h = detail.history;
    return {
      animationDuration: 360,
      tooltip: {
        ...BASE_TOOLTIP,
        trigger: "axis",
        axisPointer: { type: "cross" },
        formatter: (params: unknown) => {
          const list = Array.isArray(params) ? params : [];
          if (!list.length) return "";
          const idx = (list[0] as { dataIndex?: number }).dataIndex ?? 0;
          const dt = h.dates[idx] ?? "";
          const cl = h.close[idx];
          const r1 = h.ret_1d[idx];
          const vr = h.vr20[idx];
          const sh5 = h.sh_chg_5d[idx];
          const rz = h.top4_rz_bal_z[idx];
          const cz = h.crowd_z[idx];
          const lbl = h.alert_label[idx] ?? "";
          return [
            `<div style="font-weight:650;margin-bottom:4px">${dt} · ${lbl}</div>`,
            `收盘：<b>${cl !== null ? cl.toFixed(3) : "—"}</b>（日涨跌 ${fmtPct(r1)}）`,
            `20日量比：<b>${vr !== null ? `${vr.toFixed(2)}x` : "—"}</b>`,
            `近5日份额：<b>${fmtPct(sh5)}</b>`,
            `前4重仓两融Z：<b>${fmtNum(rz, 2, true)}</b>`,
            `综合拥挤Z：<b>${fmtNum(cz, 2, true)}</b>（晚间评分 ${h.crowd_no_rz_score[idx] ?? 0}/3）`,
          ].join("<br/>");
        },
      },
      legend: {
        type: "scroll",
        top: 0,
        left: "center",
        textStyle: { color: CHART_COLORS.slate, fontSize: 12 },
      },
      grid: { left: 52, right: 54, top: 56, bottom: 30 },
      xAxis: {
        type: "category",
        data: h.dates,
        axisLine: { lineStyle: { color: CHART_COLORS.grid } },
        axisLabel: { color: CHART_COLORS.slate, fontSize: 11 },
      },
      yAxis: [
        {
          type: "value",
          name: "净值/收盘",
          nameGap: 10,
          scale: true,
          nameTextStyle: { color: CHART_COLORS.slate, fontSize: 11 },
          axisLabel: { color: CHART_COLORS.slate, fontSize: 11 },
          splitLine: { lineStyle: { color: CHART_COLORS.grid } },
        },
        {
          type: "value",
          name: "拥挤度 Z",
          nameGap: 10,
          min: -2.2,
          max: 2.6,
          nameTextStyle: { color: CHART_COLORS.vermilion, fontSize: 11 },
          axisLabel: { color: CHART_COLORS.vermilion, fontSize: 11 },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: `${detail.name} 收盘价`,
          type: "line",
          yAxisIndex: 0,
          showSymbol: false,
          smooth: 0.1,
          data: h.close,
          lineStyle: { color: CHART_COLORS.ink, width: 2 },
          itemStyle: { color: CHART_COLORS.ink },
        },
        {
          name: "综合拥挤度 Z",
          type: "line",
          yAxisIndex: 1,
          showSymbol: false,
          smooth: 0.15,
          data: h.crowd_z,
          lineStyle: { color: CHART_COLORS.vermilion, width: 2.2 },
          itemStyle: { color: CHART_COLORS.vermilion },
          areaStyle: { color: "rgba(184, 58, 42, 0.10)" },
          markLine: {
            silent: true,
            symbol: "none",
            data: [
              {
                yAxis: 1.0,
                label: { formatter: "+1.0 橙线", color: "#a14e08", fontSize: 10.5 },
                lineStyle: { color: "#c46c12", type: "dashed", width: 1.3 },
              },
              {
                yAxis: 1.3,
                label: { formatter: "+1.3 极端红线", color: CHART_COLORS.vermilion, fontSize: 10.5 },
                lineStyle: { color: CHART_COLORS.vermilion, type: "dashed", width: 1.5 },
              },
            ],
          },
        },
      ],
    };
  }, [detail]);

  const declinersShown = useMemo(() => {
    const all = data.decliner_top50 ?? [];
    if (!onlyHitDecliners) return all;
    const hits = all.filter((d) => d.hit_etfs.length > 0);
    return hits.length > 0 ? hits : all.slice(0, 20);
  }, [data.decliner_top50, onlyHitDecliners]);

  const hitDeclinerCount = useMemo(
    () => (data.decliner_top50 ?? []).filter((d) => d.hit_etfs.length > 0).length,
    [data.decliner_top50],
  );

  const selectedEtfSummary = useMemo(
    () => data.etfs.find((e) => e.thscode === selectedCode) ?? null,
    [data.etfs, selectedCode],
  );

  const redTotal = data.summary_counts.red_blackswan + data.summary_counts.red_crowd;

  return (
    <div className="view-stack">
      {/* 顶部标题与返回按钮 */}
      <div className="toolbar stagger stagger-1">
        <div>
          <h1 style={{ fontFamily: "var(--font-serif)", fontSize: 22 }}>行业 ETF 拥挤度与脆性雷达</h1>
          <p className="card-guide" style={{ marginTop: 2 }}>
            18 只行业/主题旗舰 · 按「16:30 盘后初筛 → 21:30 晚间清算 → 08:50 盘前终审」渐进验证 · 状态预警 ≠ 自动买卖指令
          </p>
        </div>
        <button type="button" className="pill-btn" onClick={onBackOverview}>
          <ArrowLeft size={14} />
          返回今日总览
        </button>
      </div>

      {/* 宏观门控与完备度英雄卡 */}
      <section className="hero-card stagger stagger-1">
        <div className="hero-eyebrow">
          <span style={{ display: "inline-flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <span className={`badge ${data.macro_gate.badge_class}`}>
              <ShieldAlert size={13} />
              {data.macro_gate.label}
            </span>
            <span className="badge badge-info">{data.stage_label}</span>
          </span>
          <span className="num">截点交易日：{data.report_date ?? "—"}</span>
        </div>

        <p className="hero-lead" style={{ marginBottom: 14 }}>
          {data.macro_gate.plain_note}
          <span style={{ color: "var(--ink-muted)", marginLeft: 8, fontSize: 13 }}>
            （当前完备度：{data.completeness_label}）
          </span>
        </p>

        <div
          style={{
            display: "grid",
            gridTemplateColumns: "repeat(auto-fit, minmax(132px, 1fr))",
            gap: 10,
          }}
        >
          <div className="kpi-tile">
            <span className="kpi-label">极端红灯 / 黑天鹅</span>
            <span className="kpi-value num" style={{ color: redTotal > 0 ? "var(--vermilion)" : "var(--ink)" }}>
              {redTotal} 只
            </span>
            <span className="kpi-sub">
              黑天鹅 {data.summary_counts.red_blackswan} · 极端拥挤 {data.summary_counts.red_crowd}
            </span>
          </div>
          <div className="kpi-tile">
            <span className="kpi-label">高危橙灯预警</span>
            <span
              className="kpi-value num"
              style={{ color: data.summary_counts.orange_crowd > 0 ? "#a14e08" : "var(--ink)" }}
            >
              {data.summary_counts.orange_crowd} 只
            </span>
            <span className="kpi-sub">非牛市 Z≥1.0 或晚间拥挤≥2/3</span>
          </div>
          <div className="kpi-tile">
            <span className="kpi-label">黄灯盯防 / 高波</span>
            <span className="kpi-value num" style={{ color: "var(--amber)" }}>
              {data.summary_counts.yellow} 只
            </span>
            <span className="kpi-sub">显著放量、盘后4项或牛市高波</span>
          </div>
          <div className="kpi-tile">
            <span className="kpi-label">回调释压</span>
            <span
              className="kpi-value num"
              style={{ color: (data.summary_counts.pullback_release ?? 0) > 0 ? "#2f4368" : "var(--ink)" }}
            >
              {data.summary_counts.pullback_release ?? 0} 只
            </span>
            <span className="kpi-sub">单日≤-3% 或重仓集中杀跌</span>
          </div>
          <div className="kpi-tile">
            <span className="kpi-label">低拥挤走强</span>
            <span
              className="kpi-value num"
              style={{ color: (data.summary_counts.low_crowd_uptrend ?? 0) > 0 ? "var(--teal)" : "var(--ink)" }}
            >
              {data.summary_counts.low_crowd_uptrend ?? 0} 只
            </span>
            <span className="kpi-sub">四层门控 · 多头且筹码未挤</span>
          </div>
          <div className="kpi-tile">
            <span className="kpi-label">正常 / 冷清</span>
            <span className="kpi-value num" style={{ color: "var(--ink-secondary)" }}>
              {data.summary_counts.green} 只
            </span>
            <span className="kpi-sub">共追踪 {data.summary_counts.total} 只核心 ETF</span>
          </div>
          <div className="kpi-tile">
            <span className="kpi-label">全A跌股Top50命中</span>
            <span className="kpi-value num">{hitDeclinerCount} 只重仓股</span>
            <span className="kpi-sub">当日放量下跌前50穿透计数</span>
          </div>
        </div>

        {/* 8 档状态释义与判定口径（可折叠，不挤压主表） */}
        <div className="radar-guide-wrap" ref={guideRef}>
          <button
            type="button"
            className="radar-guide-toggle"
            aria-expanded={guideOpen}
            onClick={() => setGuideOpen((v) => !v)}
          >
            <span className="radar-guide-toggle-left">
              <HelpCircle size={15} />
              <strong>8 档状态释义与判定口径</strong>
              <span className="radar-guide-toggle-hint">
                按优先级从高到低判定 · 涵盖顶部风控、回调释压、低拥挤走强与极低拥挤备注
              </span>
            </span>
            <span className="radar-guide-toggle-right">
              {guideOpen ? "收起释义" : "展开释义"}
              {guideOpen ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
            </span>
          </button>

          {guideOpen && (
            <div className="radar-guide-panel">
              <div className="radar-guide-grid">
                {ALERT_STATUS_GUIDE.map((item, idx) => (
                  <div key={item.level} className="radar-guide-item">
                    <div className="radar-guide-item-head">
                      <span className="radar-guide-rank num">#{idx + 1}</span>
                      {renderAlertBadge(item.level, item.label, false)}
                      <span className="radar-guide-nature">{item.nature}</span>
                    </div>
                    <div className="radar-guide-trigger">
                      <strong>触发：</strong>
                      {item.trigger}
                    </div>
                    <p className="radar-guide-meaning">{item.meaning}</p>
                  </div>
                ))}
              </div>

              <div className="radar-guide-meta">
                <div>
                  <strong>三阶段完备度（Fail-Closed）：</strong>
                  16:30 盘后仅量价（绝不越级亮红/橙） → 21:30 晚间补官方份额与净值（解锁晚间 0~3 分拥挤） →
                  次日 08:50 补齐两融明细（解锁综合拥挤度 Z 与 6/6 黑天鹅熔断）。
                </div>
                <div>
                  <strong>核心口径与「极低拥挤」备注：</strong>
                  综合 Z = 量比/份额/重仓两融/日内实体四项 Z 均值；脆性 0~6 = 盘后4项+晚间逆势赎回+盘前两融接力。当常规态综合 Z ≤ -1.0 时仅在诊断要点附注「极低拥挤备注」（区分 L2 宽基是否净流入托底），不作直接买点。所有状态均不构成买卖指令。
                </div>
              </div>
            </div>
          )}
        </div>
      </section>

      {/* 18 只 ETF 雷达矩阵表 */}
      <section className="card stagger stagger-2">
        <div className="card-header">
          <div>
            <h2 className="card-title">18 只行业 / 主题 ETF 拥挤度与脆性扫描表</h2>
            <p className="card-guide">
              点击任意一行可展开该 ETF 近 60 个交易日的「价格 vs 综合拥挤度 Z」双轴走势与零前视前十重仓股明细
            </p>
          </div>
          <div className="seg-group" role="tablist" aria-label="板块分组筛选">
            {GROUP_OPTIONS.map((opt) => (
              <button
                key={opt.key}
                type="button"
                className={`seg-btn ${groupFilter === opt.key ? "active" : ""}`}
                onClick={() => setGroupFilter(opt.key)}
              >
                {opt.label}
              </button>
            ))}
          </div>
        </div>

        {!data.has_data ? (
          <div className="callout-note warn">
            尚未检测到行业雷达数据，请先在终端或运维台运行行业雷达同步与计算任务。
          </div>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>ETF</th>
                  <th>
                    <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                      预警状态
                      <button
                        type="button"
                        className="th-help-btn"
                        aria-label="查看 8 档状态释义"
                        title="点击展开 8 档状态释义与判定口径"
                        onClick={openAndScrollGuide}
                      >
                        <HelpCircle size={13} />
                      </button>
                    </span>
                  </th>
                  <th style={{ textAlign: "right" }}>当日涨跌</th>
                  <th style={{ textAlign: "right" }}>20D量比</th>
                  <th style={{ textAlign: "right" }}>1D / 5D份额</th>
                  <th style={{ textAlign: "right" }}>溢价变化</th>
                  <th style={{ textAlign: "right" }}>重仓两融Z</th>
                  <th style={{ textAlign: "center" }}>晚间拥挤</th>
                  <th style={{ textAlign: "right" }}>综合Z</th>
                  <th style={{ textAlign: "center" }}>脆性评分</th>
                  <th>诊断要点</th>
                </tr>
              </thead>
              <tbody>
                {filteredEtfs.map((e) => {
                  const isSel = e.thscode === selectedCode;
                  return (
                    <tr
                      key={e.thscode}
                      className={isSel ? "row-highlight" : undefined}
                      style={{ cursor: "pointer" }}
                      onClick={() => setSelectedCode(e.thscode)}
                    >
                      <td style={{ whiteSpace: "nowrap" }}>
                        <div style={{ fontWeight: 650, color: "var(--ink)" }}>{e.name}</div>
                        <div className="num" style={{ fontSize: 11.5, color: "var(--ink-muted)" }}>
                          {e.thscode} · {e.sector_group === "tech" ? "科技" : e.sector_group === "growth" ? "制造医药" : "金融周期红利"}
                        </div>
                      </td>
                      <td>{renderAlertBadge(e.alert_level, e.alert_label)}</td>
                      <td className="num" style={{ textAlign: "right", fontWeight: 600, color: retColor(e.ret_1d) }}>
                        {fmtPct(e.ret_1d)}
                      </td>
                      <td
                        className="num"
                        style={{
                          textAlign: "right",
                          fontWeight: e.c_vol ? 700 : 500,
                          color: e.c_vol ? "var(--vermilion)" : "var(--ink-secondary)",
                        }}
                      >
                        {e.vr20 !== null ? `${e.vr20.toFixed(2)}x` : "—"}
                      </td>
                      <td className="num" style={{ textAlign: "right", whiteSpace: "nowrap" }}>
                        {e.sh_chg_1d !== null ? (
                          <div>
                            <span style={{ color: retColor(e.sh_chg_1d) }}>{fmtPct(e.sh_chg_1d)}</span>
                            <span style={{ color: "var(--ink-muted)", margin: "0 4px" }}>/</span>
                            <span
                              style={{
                                fontWeight: e.c_sh_in ? 700 : 500,
                                color: e.c_sh_in ? "var(--vermilion)" : "var(--ink-secondary)",
                              }}
                            >
                              {fmtPct(e.sh_chg_5d)}
                            </span>
                          </div>
                        ) : (
                          <span style={{ color: "var(--ink-muted)", fontSize: 12 }}>待披露</span>
                        )}
                      </td>
                      <td
                        className="num"
                        style={{
                          textAlign: "right",
                          color: e.c_prem_surge ? "var(--vermilion)" : "var(--ink-secondary)",
                          fontWeight: e.c_prem_surge ? 650 : 400,
                        }}
                      >
                        {fmtPct(e.prem_chg_1d)}
                      </td>
                      <td
                        className="num"
                        style={{
                          textAlign: "right",
                          fontWeight: e.c_rz_bal ? 700 : 500,
                          color: e.c_rz_bal ? "var(--vermilion)" : "var(--ink-secondary)",
                        }}
                      >
                        {e.top4_rz_bal_z !== null ? fmtNum(e.top4_rz_bal_z, 2, true) : <span style={{ color: "var(--ink-muted)", fontSize: 12 }}>待披露</span>}
                      </td>
                      <td className="num" style={{ textAlign: "center" }}>
                        <span
                          className={`badge ${
                            e.crowd_no_rz_score >= 2 ? "badge-high" : e.crowd_no_rz_score === 1 ? "badge-neutral" : "badge-na"
                          }`}
                        >
                          {e.crowd_no_rz_score}/3
                        </span>
                      </td>
                      <td
                        className="num"
                        style={{
                          textAlign: "right",
                          fontWeight: 700,
                          color:
                            e.crowd_z !== null && e.crowd_z >= 1.3
                              ? "var(--vermilion)"
                              : e.crowd_z !== null && e.crowd_z >= 1.0
                                ? "#a14e08"
                                : "var(--ink)",
                        }}
                      >
                        {e.crowd_z !== null ? fmtNum(e.crowd_z, 2, true) : "—"}
                      </td>
                      <td className="num" style={{ textAlign: "center", whiteSpace: "nowrap" }}>
                        {e.data_completeness === "full_complete" ? (
                          <span className={`badge ${e.score_preopen >= 6 ? "badge-high" : "badge-na"}`}>
                            {e.score_preopen}/6
                          </span>
                        ) : (
                          <span className="badge badge-na">{e.score_t0}/4 (T0)</span>
                        )}
                      </td>
                      <td style={{ fontSize: 12.5, maxWidth: 340, lineHeight: 1.5 }}>{e.rationale}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {/* 单只 ETF 60 日拥挤度走势 + 前十重仓穿透 */}
      {selectedCode && (
        <div className="grid-2 stagger stagger-3">
          <section className="card">
            <div className="card-header">
              <div>
                <h2 className="card-title">
                  {selectedEtfSummary ? `${selectedEtfSummary.name}（${selectedEtfSummary.thscode}）` : selectedCode} · 近 60 日价格与拥挤度 Z
                </h2>
                <p className="card-guide">
                  虚线标注 +1.0（橙灯高危）与 +1.3（红灯极端拥挤）；非牛市门控下回撤胜率最高
                </p>
              </div>
              {selectedEtfSummary && renderAlertBadge(selectedEtfSummary.alert_level, selectedEtfSummary.alert_label)}
            </div>
            {detailLoading && !detail ? (
              <div className="loading-box">正在加载 60 日拥挤度走势...</div>
            ) : (
              <EChartBox
                option={detailOption}
                height={310}
                emptyText="该 ETF 暂无足够的历史拥挤度时序数据"
                ariaLabel={`${selectedCode} 价格与拥挤度走势图`}
              />
            )}
            {selectedEtfSummary && (
              <div className="callout-note" style={{ marginTop: 12, marginBottom: 0 }}>
                <strong>当日诊断：</strong>
                {selectedEtfSummary.rationale}
              </div>
            )}
          </section>

          <section className="card">
            <div className="card-header">
              <div>
                <h2 className="card-title">
                  <Layers size={15} style={{ verticalAlign: "-2px", marginRight: 6 }} />
                  当日生效的前十大重仓股（零前视漂移权重）
                </h2>
                <p className="card-guide">
                  {detail?.holdings?.[0]
                    ? `季报基准期：${detail.holdings[0].report_end}（法定生效日 ${detail.holdings[0].effective_date}），按 t-1 收盘动态调整权重排序`
                    : "仅采用法定季报披露生效后的公开持仓，杜绝前视偏差"}
                </p>
              </div>
            </div>
            {!detail || detail.holdings.length === 0 ? (
              <div className="chart-empty" style={{ height: 260 }}>
                {detailLoading ? "正在读取重仓股明细..." : "当日暂无可用前十重仓明细"}
              </div>
            ) : (
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>股票</th>
                      <th style={{ textAlign: "right" }}>季报权 / 漂移权</th>
                      <th style={{ textAlign: "right" }}>当日涨跌</th>
                      <th style={{ textAlign: "right" }}>日内实体</th>
                      <th style={{ textAlign: "right" }}>成交(亿)</th>
                      <th style={{ textAlign: "right" }}>两融Z</th>
                      <th>跌股穿透</th>
                    </tr>
                  </thead>
                  <tbody>
                    {detail.holdings.map((h, i) => (
                      <tr key={h.stock_code} className={h.in_fall50 ? "row-highlight" : undefined}>
                        <td className="num" style={{ color: "var(--ink-muted)" }}>
                          {i + 1}
                        </td>
                        <td style={{ whiteSpace: "nowrap" }}>
                          <div style={{ fontWeight: 600, color: "var(--ink)" }}>{h.stock_name}</div>
                          <div className="num" style={{ fontSize: 11.5, color: "var(--ink-muted)" }}>
                            {h.stock_code}
                          </div>
                        </td>
                        <td className="num" style={{ textAlign: "right", whiteSpace: "nowrap" }}>
                          {h.hold_ratio.toFixed(1)}% / <b>{h.drifted_weight.toFixed(1)}%</b>
                        </td>
                        <td className="num" style={{ textAlign: "right", fontWeight: 600, color: retColor(h.ret_1d) }}>
                          {fmtPct(h.ret_1d)}
                        </td>
                        <td className="num" style={{ textAlign: "right", color: retColor(h.oc_ret) }}>
                          {fmtPct(h.oc_ret)}
                        </td>
                        <td className="num" style={{ textAlign: "right" }}>
                          {h.amount_yi !== null ? h.amount_yi.toFixed(1) : "—"}
                        </td>
                        <td
                          className="num"
                          style={{
                            textAlign: "right",
                            color: h.rz_bal_z !== null && h.rz_bal_z >= 1.0 ? "var(--vermilion)" : "var(--ink-secondary)",
                            fontWeight: h.rz_bal_z !== null && h.rz_bal_z >= 1.0 ? 700 : 400,
                          }}
                        >
                          {fmtNum(h.rz_bal_z, 2, true)}
                        </td>
                        <td>
                          {h.in_fall50 ? (
                            <span className="badge badge-high">全A跌股Top50</span>
                          ) : (
                            <span style={{ color: "var(--ink-muted)", fontSize: 12 }}>—</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </div>
      )}

      {/* L3 全 A 成交额前 50 下跌个股穿透榜 */}
      <section className="card stagger stagger-4">
        <div className="card-header">
          <div>
            <h2 className="card-title">全 A 放量下跌 Top50 个股与行业 ETF 重仓穿透</h2>
            <p className="card-guide">
              当日收盘下跌且成交额位列全市场前 50 的放量领跌股；高亮标注落入 18 只行业 ETF 活跃前十大重仓的标的
            </p>
          </div>
          <div className="seg-group">
            <button
              type="button"
              className={`seg-btn ${onlyHitDecliners ? "active" : ""}`}
              onClick={() => setOnlyHitDecliners(true)}
            >
              命中重仓 ({hitDeclinerCount})
            </button>
            <button
              type="button"
              className={`seg-btn ${!onlyHitDecliners ? "active" : ""}`}
              onClick={() => setOnlyHitDecliners(false)}
            >
              全部 Top50 ({data.decliner_top50.length})
            </button>
          </div>
        </div>

        {declinersShown.length === 0 ? (
          <div className="chart-empty" style={{ height: 140 }}>
            当日暂无全 A 放量跌股穿透记录
          </div>
        ) : (
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>排名</th>
                  <th>个股</th>
                  <th style={{ textAlign: "right" }}>当日涨跌</th>
                  <th style={{ textAlign: "right" }}>日内实体</th>
                  <th style={{ textAlign: "right" }}>成交额 (亿)</th>
                  <th>命中的行业 ETF 重仓池</th>
                </tr>
              </thead>
              <tbody>
                {declinersShown.map((d) => (
                  <tr key={`${d.rank}-${d.thscode}`} className={d.hit_etfs.length > 0 ? "row-highlight" : undefined}>
                    <td className="num" style={{ color: "var(--ink-muted)" }}>
                      #{d.rank}
                    </td>
                    <td style={{ whiteSpace: "nowrap" }}>
                      <strong style={{ color: "var(--ink)" }}>{d.stock_name}</strong>{" "}
                      <span className="num" style={{ fontSize: 12, color: "var(--ink-muted)" }}>
                        {d.thscode}
                      </span>
                    </td>
                    <td className="num" style={{ textAlign: "right", fontWeight: 600, color: retColor(d.ret_1d) }}>
                      {fmtPct(d.ret_1d)}
                    </td>
                    <td className="num" style={{ textAlign: "right", color: retColor(d.oc_ret) }}>
                      {fmtPct(d.oc_ret)}
                    </td>
                    <td className="num" style={{ textAlign: "right", fontWeight: 600 }}>
                      {d.amount_yi !== null ? d.amount_yi.toFixed(1) : "—"}
                    </td>
                    <td>
                      {d.hit_etfs.length > 0 ? (
                        <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                          {d.hit_etfs.map((etf) => (
                            <button
                              key={etf.thscode}
                              type="button"
                              className="badge badge-high"
                              style={{ border: "none", cursor: "pointer" }}
                              onClick={() => setSelectedCode(etf.thscode)}
                              title={`点击查看 ${etf.name} 详情`}
                            >
                              {etf.name}
                            </button>
                          ))}
                        </div>
                      ) : (
                        <span style={{ color: "var(--ink-muted)", fontSize: 12 }}>未命中 18 只监控池</span>
                      )}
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
