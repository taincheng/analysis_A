import { ArrowRight, Clock, Info } from "lucide-react";
import type { OverviewPayload, TabId } from "../api/types";

interface OverviewViewProps {
  data: OverviewPayload;
  onJumpTab: (tab: TabId) => void;
}

const INSIGHT_LEVEL_META: Record<string, { label: string; badgeClass: string }> = {
  danger: { label: "重点警示", badgeClass: "badge-high" },
  warn: { label: "反差提醒", badgeClass: "badge-neutral" },
  ok: { label: "积极共振", badgeClass: "badge-ok" },
  info: { label: "市场观察", badgeClass: "badge-info" },
};

function resolveInsightTarget(tag: string): { tab: TabId; label: string } | null {
  if (tag.includes("估值") || tag.includes("大盘贵")) return { tab: "valuation", label: "看估值" };
  if (tag.includes("利率") && tag.includes("性价比")) return { tab: "valuation", label: "看股债拆解" };
  if (tag.includes("ETF")) return { tab: "valuation", label: "看 ETF 流向" };
  if (tag.includes("温差") || tag.includes("港股")) return { tab: "valuation", label: "看港股与期货" };
  if (tag.includes("普涨") || tag.includes("普跌") || tag.includes("权重硬拉")) return { tab: "tape", label: "看盘面" };
  if (tag.includes("宽松") || tag.includes("资金紧")) return { tab: "macro", label: "看资金面" };
  if (tag.includes("变盘")) return { tab: "valuation", label: "看详细图表" };
  return null;
}

function splitInsightBody(text: string): { lead: string; subLines: string[] } {
  const dashIdx = text.indexOf("——");
  if (dashIdx === -1) {
    return { lead: text, subLines: [] };
  }
  const lead = text.slice(0, dashIdx).replace(/[，,：:]$/, "") + "：";
  const tail = text.slice(dashIdx + 2).replace(/。$/, "");
  const subLines = tail
    .split("；")
    .map((s) => s.trim())
    .filter(Boolean);
  return { lead, subLines };
}

const PILLAR_TARGET_TABS: TabId[] = ["valuation", "macro", "tape"];
const PILLAR_LINK_LABELS = ["查看估值与大资金图表", "查看资金面与利率走势", "查看盘面与期权情绪"];

function deltaToneClass(val: number | null, invert: boolean): string {
  if (val === null || val === 0) return "";
  const positive = val > 0;
  if (invert) {
    return positive ? "tone-down" : "tone-up";
  }
  return positive ? "tone-up" : "tone-down";
}

function ratingBadgeClass(rating: string): string {
  if (rating === "偏高") return "badge-high";
  if (rating === "偏低") return "badge-low";
  if (rating === "中性") return "badge-neutral";
  return "badge-na";
}

export function OverviewView({ data, onJumpTab }: OverviewViewProps) {
  const { plain_summary, benchmark_strip, insights, checkup } = data;
  const isHist = Boolean(data.is_historical);
  const leadPoints =
    plain_summary.lead_points && plain_summary.lead_points.length > 0
      ? plain_summary.lead_points
      : plain_summary.lead_paragraph
          .split(/\n+/)
          .map((t) => t.trim())
          .filter(Boolean)
          .map((text, idx) => ({ label: `要点 ${idx + 1}`, tone: "badge-info", text }));

  return (
    <div className="view-stack">
      {/* 1. 首屏大白话核心结论（按维度分行展示，一目了然） */}
      <section className="hero-card stagger stagger-1">
        <div className="hero-eyebrow">
          <span style={{ display: "inline-flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <span>
              {isHist
                ? `历史复盘结论总结 · 回看日期 ${data.report_date}`
                : `今日核心结论总结 · 数据截点 ${data.report_date}`}
            </span>
            {isHist && <span className="badge badge-neutral">历史快照</span>}
          </span>
          <span className="num">
            {isHist ? `还原截点 ${data.report_date}` : `生成于 ${data.generated_at}`}
          </span>
        </div>
        <h1 className="hero-headline">{plain_summary.headline}</h1>
        <div className="hero-lead-list">
          {leadPoints.map((pt, idx) => (
            <div className="hero-lead-row" key={`${pt.label}-${idx}`}>
              <span className={`badge hero-lead-tag ${pt.tone || "badge-info"}`}>{pt.label}</span>
              <p className="hero-lead-text">{pt.text}</p>
            </div>
          ))}
        </div>
        {plain_summary.freshness_note && (
          <div className="hero-freshness">
            <Clock size={14} />
            <span>{plain_summary.freshness_note}</span>
          </div>
        )}
      </section>

      {/* 2. 三大核心问题判断卡 */}
      <section className="grid-3 stagger stagger-2" aria-label="三大核心维度速览">
        {plain_summary.pillars.map((p, idx) => (
          <article className="pillar-card" key={p.title}>
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              <div className="pillar-top">
                <div>
                  <div className="pillar-question" style={{ color: "var(--ink)", fontSize: 15 }}>
                    {p.title}
                  </div>
                  <div style={{ fontSize: 12, color: "var(--ink-muted)" }}>
                    {p.subtitle} · {p.meta_pill}
                  </div>
                </div>
                <span className={`badge ${p.badge_class}`}>{p.status_label}</span>
              </div>
              <ul className="pillar-bullets">
                {p.bullets.map((b, bi) => (
                  <li key={bi}>{b}</li>
                ))}
              </ul>
            </div>
            <button
              type="button"
              className="pillar-link"
              onClick={() => onJumpTab(PILLAR_TARGET_TABS[idx] ?? "valuation")}
            >
              {PILLAR_LINK_LABELS[idx] ?? "查看详细图表"}
              <ArrowRight size={14} />
            </button>
          </article>
        ))}
      </section>

      {/* 3. 当前最值得留意的几件事（均衡双列研报卡片 + 奇数末项通栏展开 + 快捷跳转） */}
      {insights.length > 0 && (() => {
        const alertCount = insights.filter((i) => i.level === "warn" || i.level === "danger").length;
        const obsCount = insights.length - alertCount;
        const hasOddTail = insights.length % 2 === 1;
        return (
          <section className="card stagger stagger-3">
            <div className="card-header">
              <div>
                <h2 className="card-title">当前最值得留意的几件事</h2>
                <p className="card-guide">
                  自动交叉对比估值、大资金流向、利率与短线盘面，按关注重点提炼结构反差与关键变化
                </p>
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                {alertCount > 0 && <span className="badge badge-neutral num">反差/警示 {alertCount}</span>}
                {obsCount > 0 && <span className="badge badge-info num">市场观察 {obsCount}</span>}
              </div>
            </div>
            <div className="insights-grid">
              {insights.map((ins, idx) => {
                const isWide = hasOddTail && idx === insights.length - 1;
                const levelMeta = INSIGHT_LEVEL_META[ins.level] ?? INSIGHT_LEVEL_META.info;
                const jump = resolveInsightTarget(ins.tag);
                const { lead, subLines } = splitInsightBody(ins.text);
                return (
                  <article
                    className={`insight-card level-${ins.level} ${isWide ? "is-wide" : ""}`}
                    key={`${ins.tag}-${idx}`}
                  >
                    <div className="insight-head">
                      <div className="insight-title-group">
                        <span className="insight-index num">{String(idx + 1).padStart(2, "0")}</span>
                        <h3 className="insight-title">{ins.tag}</h3>
                        <span className={`badge insight-level-badge ${levelMeta.badgeClass}`}>
                          {levelMeta.label}
                        </span>
                      </div>
                      {jump && (
                        <button
                          type="button"
                          className="insight-jump"
                          onClick={() => onJumpTab(jump.tab)}
                        >
                          {jump.label}
                          <ArrowRight size={13} />
                        </button>
                      )}
                    </div>
                    <p className="insight-text">{lead}</p>
                    {subLines.length > 0 && (
                      <ul className="insight-sublist">
                        {subLines.map((line, li) => (
                          <li key={li}>{line}</li>
                        ))}
                      </ul>
                    )}
                  </article>
                );
              })}
            </div>
          </section>
        );
      })()}

      {/* 4. 今日核心行情一览 */}
      {benchmark_strip.length > 0 && (
        <section className="card stagger stagger-3">
          <div className="card-header">
            <div>
              <h2 className="card-title">{isHist ? `${data.report_date} 当日核心行情一览` : "今日核心行情一览"}</h2>
              <p className="card-guide">大盘指数、港股、无风险利率、汇率与成交额的一眼速查</p>
            </div>
          </div>
          <div className="grid-6">
            {benchmark_strip.map((card) => (
              <div className="bench-card" key={card.code}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", gap: 4 }}>
                  <span className="bench-name">{card.name}</span>
                  <span className="bench-sub num">{card.as_of.slice(5)}</span>
                </div>
                <div className="bench-sub">{card.sub_role}</div>
                <div className="bench-val num">{card.value}</div>
                <div className={`bench-d1 num ${deltaToneClass(card.d1_val, card.invert_color)}`}>
                  较前日 {card.d1_txt}
                </div>
                <div className="bench-meta num">
                  {card.is_amount_card ? (
                    <>
                      <span>{card.d5_txt}</span>
                      <span>{card.d20_txt}</span>
                    </>
                  ) : (
                    <>
                      <span>1周 {card.d5_txt}</span>
                      <span>1月 {card.d20_txt}</span>
                      {card.d60_txt && <span>3月 {card.d60_txt}</span>}
                    </>
                  )}
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      {/* 5. 中长期 6 项核心体检表（严禁打分） */}
      <section className="card stagger stagger-4">
        <div className="card-header">
          <div>
            <h2 className="card-title">中长期 6 项核心指标体检表</h2>
            <p className="card-guide">
              6 项各自独立判定（偏便宜 / 正常 / 偏贵，不打总分）；至少 4 项同向才视作整体一致 · {checkup.date_span_note}
            </p>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <span className={`badge ${checkup.consensus_badge_class}`}>
              综合状态：{checkup.consensus_label}
            </span>
            <span className="badge badge-info num">
              有效 {checkup.valid_count} / 6（偏低 {checkup.counts.low} · 正常 {checkup.counts.neutral} · 偏贵 {checkup.counts.high}）
            </span>
          </div>
        </div>

        <div className="table-wrap">
          <table className="data-table">
            <thead>
              <tr>
                <th>观察维度</th>
                <th>数据日期</th>
                <th>当前状态</th>
                <th>最新读数与大白话含义</th>
              </tr>
            </thead>
            <tbody>
              {checkup.items.map((item) => (
                <tr key={item.key}>
                  <td>
                    <div style={{ fontWeight: 600, color: "var(--ink)" }}>{item.name}</div>
                    <div style={{ fontSize: 12, color: "var(--ink-muted)" }}>{item.sub_desc}</div>
                  </td>
                  <td className="num" style={{ whiteSpace: "nowrap" }}>
                    {item.as_of_date}
                  </td>
                  <td>
                    <span className={`badge ${ratingBadgeClass(item.rating)}`}>
                      {item.rating_hint || item.rating}
                    </span>
                  </td>
                  <td style={{ lineHeight: 1.65 }}>{item.summary}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {/* 变盘门槛预警 */}
        {checkup.proximity.rows.length > 0 && (
          <div style={{ marginTop: 18, paddingTop: 16, borderTop: "1px solid var(--hairline)" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 6, marginBottom: 10 }}>
              <Info size={15} color="var(--amber)" />
              <span style={{ fontSize: 14, fontWeight: 650 }}>变化预警：哪项指标离状态切换门槛最近？</span>
            </div>
            <p className="card-guide" style={{ marginTop: 0, marginBottom: 12 }}>
              {checkup.proximity.headline}
            </p>
            <div className="prox-list">
              {checkup.proximity.rows.map((row) => (
                <div className={`prox-card ${row.closeness === "near" ? "near" : ""}`} key={row.key}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                    <strong style={{ fontSize: 13.5, color: "var(--ink)" }}>{row.name}</strong>
                    <span className={`badge ${row.closeness === "near" ? "badge-neutral" : "badge-na"}`}>
                      {row.closeness === "near" ? "接近变盘线" : row.rating}
                    </span>
                  </div>
                  <div className="num" style={{ fontSize: 12.5, color: "var(--ink-secondary)" }}>
                    当前：{row.current}
                  </div>
                  <div style={{ fontSize: 12.5, color: "var(--ink-muted)" }}>{row.distance}</div>
                </div>
              ))}
            </div>
          </div>
        )}
      </section>
    </div>
  );
}
