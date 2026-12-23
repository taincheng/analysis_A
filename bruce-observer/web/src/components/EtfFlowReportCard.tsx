import { useMemo, useState } from "react";
import { Download } from "lucide-react";
import { api } from "../api/client";
import type { EtfFlowMemberReport, EtfReportMember, EtfReportSortKey } from "../api/types";
import { ChartHelpTip } from "./ChartChrome";

interface EtfFlowReportCardProps {
  report: EtfFlowMemberReport;
  reportDate?: string | null;
}

const SORT_OPTIONS: { key: EtfReportSortKey; label: string }[] = [
  { key: "flow_5d", label: "近5日金额" },
  { key: "flow_1d", label: "近1日金额" },
  { key: "flow_20d", label: "近20日金额" },
  { key: "rate_5d", label: "近5日增速%" },
  { key: "rate_20d", label: "近20日增速%" },
  { key: "aum", label: "最新规模" },
];

function fmtSigned(v: number | null | undefined, digits = 2, suffix = ""): string {
  if (v === null || v === undefined) return "—";
  return `${v > 0 ? "+" : ""}${v.toFixed(digits)}${suffix}`;
}

function fmtAum(v: number | null | undefined): string {
  if (v === null || v === undefined) return "—";
  if (v >= 10000) return `${(v / 10000).toFixed(2)} 万亿`;
  return `${v.toLocaleString("zh-CN", { minimumFractionDigits: 1, maximumFractionDigits: 1 })} 亿`;
}

function primaryMetricValue(m: EtfReportMember, sortBy: EtfReportSortKey): number | null {
  switch (sortBy) {
    case "flow_5d":
      return m.flow_5d_yi ?? m.rate_5d_pct;
    case "flow_1d":
      return m.flow_1d_yi ?? m.rate_1d_pct;
    case "flow_20d":
      return m.flow_20d_yi ?? m.rate_20d_pct;
    case "rate_5d":
      return m.rate_5d_pct;
    case "rate_20d":
      return m.rate_20d_pct;
    case "aum":
      return m.aum_yi ?? m.shares_yi;
  }
}

function toneClass(v: number | null | undefined): string {
  if (v === null || v === undefined) return "";
  if (v > 0) return "tone-up";
  if (v < 0) return "tone-down";
  return "";
}

export function EtfFlowReportCard({ report, reportDate }: EtfFlowReportCardProps) {
  const [sortBy, setSortBy] = useState<EtfReportSortKey>(report.has_price_data ? "flow_5d" : "rate_5d");
  const [selectedFamily, setSelectedFamily] = useState<string>("all");

  const sortedRows = useMemo(() => {
    const filtered =
      selectedFamily === "all"
        ? report.members
        : report.members.filter((m) => m.family === selectedFamily);

    const fresh = filtered.filter((m) => !m.is_stale);
    const stale = filtered.filter((m) => m.is_stale);

    fresh.sort((a, b) => {
      const av = primaryMetricValue(a, sortBy);
      const bv = primaryMetricValue(b, sortBy);
      const aHas = av !== null ? 1 : 0;
      const bHas = bv !== null ? 1 : 0;
      if (aHas !== bHas) return bHas - aHas;
      if (av !== null && bv !== null && av !== bv) return bv - av;
      return a.thscode.localeCompare(b.thscode);
    });
    stale.sort((a, b) => a.thscode.localeCompare(b.thscode));

    return [
      ...fresh.map((m, idx) => ({ ...m, displayRank: idx + 1 })),
      ...stale.map((m) => ({ ...m, displayRank: null as number | null })),
    ];
  }, [report.members, selectedFamily, sortBy]);

  const maxAbsPrimary = useMemo(() => {
    let maxVal = 0.01;
    for (const m of sortedRows) {
      if (m.is_stale) continue;
      const v = primaryMetricValue(m, sortBy);
      if (v !== null) maxVal = Math.max(maxVal, Math.abs(v));
    }
    return maxVal;
  }, [sortedRows, sortBy]);

  const familiesOrdered = useMemo(() => {
    const list = [...report.families];
    list.sort((a, b) => {
      const getVal = (f: typeof a) => {
        if (sortBy === "flow_1d") return f.flow_1d_yi ?? -1e9;
        if (sortBy === "flow_20d") return f.flow_20d_yi ?? -1e9;
        if (sortBy === "rate_5d") return f.rate_5d_pct ?? -1e9;
        if (sortBy === "rate_20d") return f.rate_20d_pct ?? -1e9;
        if (sortBy === "aum") return f.aum_yi ?? -1e9;
        return f.flow_5d_yi ?? f.rate_5d_pct ?? -1e9;
      };
      return getVal(b) - getVal(a);
    });
    return list;
  }, [report.families, sortBy]);

  const totals = report.totals;
  const effectiveExportDate = reportDate || report.report_date || report.as_of_date;
  const mdUrl = api.getEtfReportExportUrl("md", effectiveExportDate, sortBy);
  const csvUrl = api.getEtfReportExportUrl("csv", effectiveExportDate, sortBy);

  const isRateSort = sortBy === "rate_5d" || sortBy === "rate_20d";
  const isAumSort = sortBy === "aum";

  const familyMetricText = (f: (typeof familiesOrdered)[number]) => {
    if (sortBy === "flow_1d") return fmtSigned(f.flow_1d_yi, 1, "亿");
    if (sortBy === "flow_20d") return fmtSigned(f.flow_20d_yi, 1, "亿");
    if (sortBy === "rate_5d") return fmtSigned(f.rate_5d_pct, 1, "%");
    if (sortBy === "rate_20d") return fmtSigned(f.rate_20d_pct, 1, "%");
    if (sortBy === "aum") return f.aum_yi !== null ? `${f.aum_yi.toFixed(0)}亿` : "—";
    return f.flow_5d_yi !== null ? fmtSigned(f.flow_5d_yi, 1, "亿") : fmtSigned(f.rate_5d_pct, 1, "%");
  };

  const familyMetricVal = (f: (typeof familiesOrdered)[number]) => {
    if (sortBy === "flow_1d") return f.flow_1d_yi;
    if (sortBy === "flow_20d") return f.flow_20d_yi;
    if (sortBy === "rate_5d") return f.rate_5d_pct;
    if (sortBy === "rate_20d") return f.rate_20d_pct;
    if (sortBy === "aum") return f.aum_yi;
    return f.flow_5d_yi ?? f.rate_5d_pct;
  };

  if (!report.members.length) {
    return null;
  }

  return (
    <section className="card stagger stagger-3" id="sec-val-etf-report">
      <div className="card-header etf-rep-head">
        <div>
          <div className="chart-title-row">
            <h2 className="card-title">19 只宽基 ETF 资金流向固定报表</h2>
            <ChartHelpTip text="估算净流入金额（亿元）= 逐日清洗后份额变化 × 当日收盘价累加，直观反映真金白银去了哪只 ETF；可随时切换到「份额增速 %」视角识别中小体量 ETF 的脉冲节奏。滞后超过 7 天的停更标的自动隔离，不混入当期合计。" />
          </div>
          <p className="card-guide num">
            截面 {report.as_of_date ?? "—"}（有效 {totals.fresh_count}/{totals.pool_size} 只）
            {report.windows.d5 ? ` · 近5日 ${report.windows.d5}` : ""}
            {report.windows.d20 ? ` · 近20日 ${report.windows.d20}` : ""}
          </p>
        </div>
        <div className="etf-rep-actions">
          <a className="etf-export-btn" href={mdUrl} download>
            <Download size={13} />
            <span>导出 Markdown</span>
          </a>
          <a className="etf-export-btn" href={csvUrl} download>
            <Download size={13} />
            <span>导出 CSV</span>
          </a>
        </div>
      </div>

      {/* 4 项总览 KPI */}
      <div className="etf-kpi-strip">
        <div className="etf-kpi-item">
          <span className="etf-kpi-label">合计最新规模</span>
          <strong className="etf-kpi-val num">{fmtAum(totals.total_aum_yi)}</strong>
          <span className="etf-kpi-sub num">
            价格覆盖 {totals.price_coverage_count}/{totals.fresh_count} 只
          </span>
        </div>
        <div className="etf-kpi-item etf-kpi-accent">
          <span className="etf-kpi-label">近 5 日净流入</span>
          <strong className={`etf-kpi-val num ${toneClass(totals.flow_5d_yi)}`}>
            {fmtSigned(totals.flow_5d_yi, 2, " 亿")}
          </strong>
          <span className="etf-kpi-sub num">
            {totals.inflow_count_5d} 只流入 · {totals.outflow_count_5d} 只流出
          </span>
        </div>
        <div className="etf-kpi-item">
          <span className="etf-kpi-label">近 1 日净流入（{report.as_of_date?.slice(5) ?? "最新"}）</span>
          <strong className={`etf-kpi-val num ${toneClass(totals.flow_1d_yi)}`}>
            {fmtSigned(totals.flow_1d_yi, 2, " 亿")}
          </strong>
          <span className="etf-kpi-sub num">
            {totals.inflow_count_1d} 只流入 · {totals.outflow_count_1d} 只流出
          </span>
        </div>
        <div className="etf-kpi-item">
          <span className="etf-kpi-label">近 20 日净流入</span>
          <strong className={`etf-kpi-val num ${toneClass(totals.flow_20d_yi)}`}>
            {fmtSigned(totals.flow_20d_yi, 2, " 亿")}
          </strong>
          <span className="etf-kpi-sub num">
            {totals.inflow_count_20d} 只流入 · {totals.outflow_count_20d} 只流出
          </span>
        </div>
      </div>

      {/* 排序与板块快筛工具栏 */}
      <div className="etf-rep-controls">
        <div className="seg-group" role="group" aria-label="排序口径切换">
          {SORT_OPTIONS.map((opt) => (
            <button
              key={opt.key}
              type="button"
              className={`seg-btn ${sortBy === opt.key ? "active" : ""}`}
              onClick={() => setSortBy(opt.key)}
            >
              {opt.label}
            </button>
          ))}
        </div>
      </div>

      {/* 7 大宽基板块真金白银汇总条（兼一键筛选） */}
      {familiesOrdered.length > 0 && (
        <div className="etf-fam-strip" role="group" aria-label="按板块筛选与汇总">
          <button
            type="button"
            className={`etf-fam-chip ${selectedFamily === "all" ? "active" : ""}`}
            onClick={() => setSelectedFamily("all")}
          >
            <span className="etf-fam-name">全部宽基</span>
            <span className="etf-fam-val num">{totals.fresh_count} 只</span>
          </button>
          {familiesOrdered.map((f) => {
            const fv = familyMetricVal(f);
            const active = selectedFamily === f.family;
            return (
              <button
                key={f.family}
                type="button"
                className={`etf-fam-chip ${active ? "active" : ""}`}
                onClick={() => setSelectedFamily(active ? "all" : f.family)}
                title={`${f.label}（${f.etf_count}只）| 规模 ${fmtAum(f.aum_yi)} | 5日 ${fmtSigned(f.flow_5d_yi, 2, "亿")} | 20日 ${fmtSigned(f.flow_20d_yi, 2, "亿")}`}
              >
                <span className="etf-fam-name">
                  {f.label}
                  <small>{f.etf_count}</small>
                </span>
                <span className={`etf-fam-val num ${isAumSort ? "" : toneClass(fv)}`}>
                  {familyMetricText(f)}
                </span>
              </button>
            );
          })}
        </div>
      )}

      {!report.has_price_data && (
        <div className="callout-note warn" style={{ marginBottom: 10 }}>
          当前本地库尚未同步 ETF 前复权收盘价，暂以清洗后份额变动率排序；运行 <code>bruce sync --scope l2_daily</code> 即可自动补齐估算金额（亿元）口径。
        </div>
      )}

      {/* 19 只宽基 ETF 明细排行表 */}
      <div className="table-wrap etf-rep-table-wrap">
        <table className="data-table etf-rep-table">
          <thead>
            <tr>
              <th style={{ width: 42, textAlign: "right" }}>#</th>
              <th>宽基 ETF</th>
              <th style={{ textAlign: "right" }} className={sortBy === "aum" ? "is-sort-col" : ""}>
                最新规模
              </th>
              <th style={{ minWidth: 136 }}>流向强弱</th>
              <th
                style={{ textAlign: "right" }}
                className={sortBy === "flow_5d" || sortBy === "rate_5d" ? "is-sort-col" : ""}
              >
                近 5 日
              </th>
              <th style={{ textAlign: "right" }} className={sortBy === "flow_1d" ? "is-sort-col" : ""}>
                近 1 日
              </th>
              <th
                style={{ textAlign: "right" }}
                className={sortBy === "flow_20d" || sortBy === "rate_20d" ? "is-sort-col" : ""}
              >
                近 20 日
              </th>
            </tr>
          </thead>
          <tbody>
            {sortedRows.map((m) => {
              const pVal = primaryMetricValue(m, sortBy);
              const barPct = pVal !== null && !m.is_stale ? Math.min(100, (Math.abs(pVal) / maxAbsPrimary) * 100) : 0;
              const barPos = (pVal ?? 0) >= 0;
              const hasNotes = m.notes && m.notes.length > 0;
              return (
                <tr key={m.thscode} className={m.is_stale ? "is-stale-row" : ""}>
                  <td className="num" style={{ textAlign: "right" }}>
                    {m.displayRank !== null ? (
                      <span className={`etf-rank-pill ${m.displayRank <= 3 ? "is-top" : ""}`}>
                        {m.displayRank}
                      </span>
                    ) : (
                      <span style={{ color: "var(--ink-muted)" }}>—</span>
                    )}
                  </td>
                  <td>
                    <div className="etf-name-cell">
                      <div className="etf-name-top">
                        <strong>{m.name}</strong>
                        <span className="etf-code num">{m.thscode}</span>
                        <span className="etf-fam-tag">{m.family_label}</span>
                        {m.is_stale && <span className="badge badge-neutral">停更隔离</span>}
                        {!m.is_stale && m.single_day_spike && (
                          <span className="badge badge-neutral">单日异动</span>
                        )}
                      </div>
                      {hasNotes && <div className="etf-note-line">{m.notes.join(" · ")}</div>}
                    </div>
                  </td>
                  <td className={`num ${sortBy === "aum" ? "is-sort-col" : ""}`} style={{ textAlign: "right" }}>
                    <div className="etf-cell-main">{fmtAum(m.aum_yi)}</div>
                    <div className="etf-cell-sub">
                      {m.shares_yi !== null ? `${m.shares_yi.toFixed(1)}亿份` : "—"}
                    </div>
                  </td>
                  <td>
                    {m.is_stale ? (
                      <span className="etf-cell-sub">不计入当期</span>
                    ) : isAumSort ? (
                      <div className="etf-bar-single">
                        <div className="etf-bar-track">
                          <span className="etf-bar-fill is-aum" style={{ width: `${barPct}%` }} />
                        </div>
                      </div>
                    ) : (
                      <div className="etf-bar-bidir" title={pVal !== null ? fmtSigned(pVal, 2, isRateSort ? "%" : "亿") : "—"}>
                        <div className="etf-bar-half is-left">
                          {!barPos && barPct > 0 && (
                            <span className="etf-bar-fill is-out" style={{ width: `${barPct}%` }} />
                          )}
                        </div>
                        <span className="etf-bar-axis" />
                        <div className="etf-bar-half is-right">
                          {barPos && barPct > 0 && (
                            <span className="etf-bar-fill is-in" style={{ width: `${barPct}%` }} />
                          )}
                        </div>
                      </div>
                    )}
                  </td>
                  <td
                    className={`num ${sortBy === "flow_5d" || sortBy === "rate_5d" ? "is-sort-col" : ""}`}
                    style={{ textAlign: "right" }}
                  >
                    {m.is_stale ? (
                      <span className="etf-cell-sub">停更</span>
                    ) : (
                      <>
                        <div className={`etf-cell-main ${toneClass(m.flow_5d_yi ?? m.rate_5d_pct)}`}>
                          {m.flow_5d_yi !== null ? fmtSigned(m.flow_5d_yi, 2, "亿") : fmtSigned(m.rate_5d_pct, 2, "%")}
                        </div>
                        <div className="etf-cell-sub">
                          {m.flow_5d_yi !== null ? fmtSigned(m.rate_5d_pct, 2, "%") : ""}
                          {m.shares_5d_yi !== null ? ` · ${fmtSigned(m.shares_5d_yi, 2, "亿份")}` : ""}
                        </div>
                      </>
                    )}
                  </td>
                  <td className={`num ${sortBy === "flow_1d" ? "is-sort-col" : ""}`} style={{ textAlign: "right" }}>
                    {m.is_stale ? (
                      <span className="etf-cell-sub">—</span>
                    ) : (
                      <>
                        <div className={`etf-cell-main ${toneClass(m.flow_1d_yi ?? m.rate_1d_pct)}`}>
                          {m.flow_1d_yi !== null ? fmtSigned(m.flow_1d_yi, 2, "亿") : fmtSigned(m.rate_1d_pct, 2, "%")}
                        </div>
                        <div className="etf-cell-sub">
                          {m.flow_1d_yi !== null ? fmtSigned(m.rate_1d_pct, 2, "%") : ""}
                        </div>
                      </>
                    )}
                  </td>
                  <td
                    className={`num ${sortBy === "flow_20d" || sortBy === "rate_20d" ? "is-sort-col" : ""}`}
                    style={{ textAlign: "right" }}
                  >
                    {m.is_stale ? (
                      <span className="etf-cell-sub">—</span>
                    ) : (
                      <>
                        <div className={`etf-cell-main ${toneClass(m.flow_20d_yi ?? m.rate_20d_pct)}`}>
                          {m.flow_20d_yi !== null ? fmtSigned(m.flow_20d_yi, 2, "亿") : fmtSigned(m.rate_20d_pct, 2, "%")}
                        </div>
                        <div className="etf-cell-sub">
                          {m.flow_20d_yi !== null ? fmtSigned(m.rate_20d_pct, 2, "%") : ""}
                        </div>
                      </>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {/* 客观读数要点与来源声明 */}
      {report.highlights.length > 0 && (
        <div className="etf-rep-highlights">
          <div className="etf-rep-hl-title">报表读数要点</div>
          <ul>
            {report.highlights.map((item, idx) => (
              <li key={idx}>{item}</li>
            ))}
          </ul>
        </div>
      )}
      <p className="etf-rep-footnote">
        数据来源：ETF 份额取自上交所 / 深交所公开份额（已清洗拆分与联接基金转换）；前复权收盘价由同花顺金融数据 API 提供。本表仅作客观资金流向记录，不构成任何买卖建议（状态描述 ≠ 择时指令）。
      </p>
    </section>
  );
}
