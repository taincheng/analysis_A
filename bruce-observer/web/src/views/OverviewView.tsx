import { useState } from "react";
import {
  ArrowRight,
  ChevronDown,
  ChevronRight,
  Clock,
  Compass,
  FileText,
  History,
  Repeat,
  Shield,
  Sparkles,
  Target,
  Wallet,
} from "lucide-react";
import type { CheckupItemPlain, OverviewPayload, TabId } from "../api/types";

interface OverviewViewProps {
  data: OverviewPayload;
  onJumpTab: (tab: TabId, anchorId?: string) => void;
}

function deltaToneClass(val: number | null, invert: boolean): string {
  if (val === null || val === 0) return "";
  const positive = val > 0;
  if (invert) {
    return positive ? "tone-down" : "tone-up";
  }
  return positive ? "tone-up" : "tone-down";
}

function renderScenarioIcon(iconKey: string) {
  switch (iconKey) {
    case "compass":
      return <Compass size={16} />;
    case "repeat":
      return <Repeat size={16} />;
    case "shield":
      return <Shield size={16} />;
    case "wallet":
      return <Wallet size={16} />;
    default:
      return <Sparkles size={16} />;
  }
}

function meterToneClass(item: CheckupItemPlain): string {
  if (item.phase_pending || item.rating === "N/A") return "is-na";
  if (item.closeness === "near") return "is-near";
  if (item.rating === "偏高") return "is-high";
  if (item.rating === "偏低") return item.semantic_badge_class === "badge-info" ? "is-cold" : "is-low";
  return "is-mid";
}

export function OverviewView({ data, onJumpTab }: OverviewViewProps) {
  const { plain_summary, briefing, benchmark_strip, checkup } = data;
  const isHist = Boolean(data.is_historical);
  const [expandedKeys, setExpandedKeys] = useState<Record<string, boolean>>({});

  const allExpanded =
    checkup.items.length > 0 && checkup.items.every((it) => Boolean(expandedKeys[it.key]));

  const toggleRow = (key: string) => {
    setExpandedKeys((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  const toggleAllRows = () => {
    if (allExpanded) {
      setExpandedKeys({});
    } else {
      const next: Record<string, boolean> = {};
      for (const it of checkup.items) next[it.key] = true;
      setExpandedKeys(next);
    }
  };

  const histAnchor = briefing?.history_anchor;
  const deltaEvents = briefing?.delta_events ?? [];
  const watchTriggers = briefing?.watch_triggers ?? [];
  const scenarioCards = briefing?.scenario_cards ?? [];
  const layers = briefing?.layers ?? [];

  return (
    <div className="view-stack brief-stack">
      {/* 1. 首屏相位定调卡：3 秒定大局 + 三层嵌套标尺 + 10 年历史赔率锚 */}
      <section className="hero-card brief-hero stagger stagger-1">
        <div className="hero-eyebrow">
          <div className="brief-eyebrow-left">
            {briefing && (
              <span className={`badge ${briefing.phase_badge_class}`}>{briefing.phase_tag}</span>
            )}
            <span className="num">
              {isHist ? `历史回看截点 ${data.report_date}` : `数据截点 ${data.report_date}`}
            </span>
            {isHist && <span className="badge badge-neutral">历史快照</span>}
          </div>
          <div className="brief-eyebrow-right">
            <button
              type="button"
              className="brief-text-btn"
              onClick={() => onJumpTab("ops", "sec-ops-audit")}
            >
              <FileText size={13} />
              查看四句话观察纪要
              <ArrowRight size={13} />
            </button>
          </div>
        </div>

        <h1 className="hero-headline brief-headline">
          {briefing?.headline || plain_summary.headline}
        </h1>
        {briefing?.one_liner && <p className="brief-oneliner">{briefing.one_liner}</p>}

        {/* 三层嵌套相位标尺（宏观水位 -> 中期位置 -> 今日浪花） */}
        {layers.length > 0 && (
          <div className="phase-rail" aria-label="三周期嵌套相位标尺">
            {layers.map((layer) => (
              <button
                key={layer.step}
                type="button"
                className="phase-node"
                onClick={() => onJumpTab(layer.jump_tab, layer.jump_anchor)}
              >
                <div className="phase-node-top">
                  <span className="phase-step num">{layer.step}</span>
                  <span className="phase-horizon">{layer.horizon}</span>
                  <ArrowRight size={13} className="phase-arrow" />
                </div>
                <div className="phase-node-mid">
                  <span className={`badge ${layer.tone}`}>{layer.status}</span>
                </div>
                <div className="phase-implication">{layer.implication}</div>
              </button>
            ))}
          </div>
        )}

        {/* 10 年历史赔率锚 */}
        {histAnchor?.available && (
          <div className="odds-strip">
            <div className="odds-main">
              <span className="odds-label">
                <History size={13} />
                10 年历史赔率参照
              </span>
              <span className="odds-cohort">{histAnchor.cohort_label}</span>
              <span className="odds-metrics num">
                <span>
                  后 3 月胜率 <strong>{histAnchor.win_rate_3m}</strong>
                </span>
                <span>
                  均值 <strong>{histAnchor.mean_ret_3m}</strong>
                </span>
                <span>
                  均最大回撤 <strong>{histAnchor.mean_mdd_3m}</strong>
                </span>
              </span>
            </div>
            <div className="odds-bottom">
              <span className="odds-contrast">{histAnchor.contrast_note}</span>
              <button
                type="button"
                className="brief-text-btn"
                onClick={() => onJumpTab(histAnchor.jump_tab, histAnchor.jump_anchor)}
              >
                看完整 10 年回测
                <ArrowRight size={13} />
              </button>
            </div>
          </div>
        )}

        {plain_summary.freshness_note && (
          <div className="hero-freshness" style={{ marginTop: 12 }}>
            <Clock size={13} />
            <span>{plain_summary.freshness_note}</span>
          </div>
        )}
      </section>

      {/* 2. 今日边际变化 × 未来变盘开关（15 秒抓住“刚变了什么 + 接下来盯什么”） */}
      {(deltaEvents.length > 0 || watchTriggers.length > 0) && (
        <section className="card brief-split-card stagger stagger-2" aria-label="边际变化与变盘开关">
          <div className="brief-split-grid">
            <div className="brief-split-col">
              <div className="brief-col-head">
                <div className="brief-col-title">
                  <Sparkles size={15} color="var(--cobalt)" />
                  <h2>昨日 → 今日刚发生的变化</h2>
                </div>
                <span className="brief-col-hint">只提炼跨日翻牌与剧烈跳变</span>
              </div>
              <div className="delta-list">
                {deltaEvents.map((ev, idx) => (
                  <div className="delta-item" key={`${ev.kind}-${idx}`}>
                    <div className="delta-item-top">
                      <span className={`badge delta-badge ${ev.tone}`}>{ev.kind}</span>
                      <button
                        type="button"
                        className="insight-jump"
                        onClick={() => onJumpTab(ev.jump_tab, ev.jump_anchor)}
                      >
                        {ev.jump_label}
                        <ArrowRight size={12} />
                      </button>
                    </div>
                    <div className="delta-title num">{ev.title}</div>
                    <p className="delta-detail">{ev.detail}</p>
                  </div>
                ))}
              </div>
            </div>

            <div className="brief-split-col brief-split-col-right">
              <div className="brief-col-head">
                <div className="brief-col-title">
                  <Target size={15} color="var(--amber)" />
                  <h2>接下来只盯这几个开关</h2>
                </div>
                <span className="brief-col-hint">没亮灯就按兵不动</span>
              </div>
              <div className="trigger-list">
                {watchTriggers.map((tr, idx) => (
                  <button
                    type="button"
                    className="trigger-item"
                    key={`${tr.badge}-${idx}`}
                    onClick={() => onJumpTab(tr.jump_tab, tr.jump_anchor)}
                  >
                    <div className="trigger-item-top">
                      <span className={`badge delta-badge ${tr.tone}`}>{tr.badge}</span>
                      <ArrowRight size={13} className="trigger-arrow" />
                    </div>
                    <div className="trigger-cond num">
                      <span className="trigger-prefix">若：</span>
                      {tr.condition}
                    </div>
                    <div className="trigger-outcome">
                      <span className="trigger-prefix">则：</span>
                      {tr.outcome}
                    </div>
                  </button>
                ))}
              </div>
            </div>
          </div>
        </section>
      )}

      {/* 3. B 档核心：4 大投资者持仓情景对照（2×2 轻量卡片，直接对号入座） */}
      {scenarioCards.length > 0 && (
        <section className="card stagger stagger-3" aria-label="投资者持仓情景对照">
          <div className="card-header" style={{ marginBottom: 14 }}>
            <div>
              <h2 className="card-title">投资者持仓情景对照</h2>
              <p className="card-guide">
                按中长线配置、风格轮动、做 T 控回撤与机动现金四类场景对号入座（客观状态与纪律提示，非买卖指令）
              </p>
            </div>
          </div>
          <div className="scenario-grid">
            {scenarioCards.map((sc) => (
              <article className={`scenario-card scenario-${sc.id}`} key={sc.id}>
                <div className="scenario-head">
                  <div className="scenario-role-wrap">
                    <span className="scenario-icon" aria-hidden="true">
                      {renderScenarioIcon(sc.icon)}
                    </span>
                    <div>
                      <h3 className="scenario-role">{sc.role_title}</h3>
                      <div className="scenario-horizon">{sc.horizon_pill}</div>
                    </div>
                  </div>
                  <span className={`badge ${sc.stance_badge_class}`}>{sc.stance_label}</span>
                </div>

                <p className="scenario-summary num">{sc.summary}</p>

                <ul className="scenario-checks">
                  {sc.checklist.map((ck, ci) => (
                    <li key={ci}>
                      <span className="scenario-ck-label">{ck.label}</span>
                      <span className="scenario-ck-text num">{ck.text}</span>
                    </li>
                  ))}
                </ul>

                <div className="scenario-foot">
                  <button
                    type="button"
                    className="pillar-link"
                    onClick={() => onJumpTab(sc.jump_tab, sc.jump_anchor)}
                  >
                    {sc.jump_label}
                    <ArrowRight size={13} />
                  </button>
                </div>
              </article>
            ))}
          </div>
        </section>
      )}

      {/* 4. 紧凑行情温度带（单行 6 格微缩条，保留近 3 月背景） */}
      {benchmark_strip.length > 0 && (
        <section className="card brief-bench-card stagger stagger-3" aria-label="核心行情温度带">
          <div className="brief-bench-head">
            <h2 className="brief-bench-title">
              {isHist ? `${data.report_date} 核心行情温度带` : "核心行情温度带"}
            </h2>
            <span className="brief-col-hint">当日变动 + 近 3 月大背景速查</span>
          </div>
          <div className="bench-strip-compact">
            {benchmark_strip.map((card) => (
              <div className="bench-mini" key={card.code}>
                <div className="bench-mini-top">
                  <span className="bench-mini-name">{card.name}</span>
                  <span className="bench-mini-date num">{card.as_of.slice(5)}</span>
                </div>
                <div className="bench-mini-val-row">
                  <span className="bench-mini-val num">{card.value}</span>
                  <span className={`bench-mini-d1 num ${deltaToneClass(card.d1_val, card.invert_color)}`}>
                    {card.d1_txt}
                  </span>
                </div>
                <div className="bench-mini-meta num">
                  {card.is_amount_card ? (
                    <>
                      <span>{card.sub_role}</span>
                      <span>{card.d20_txt}</span>
                    </>
                  ) : (
                    <>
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

      {/* 5. 中长期 6 项核心指标体检（轻态紧凑条，点击展开详情，行尾直达对应图表） */}
      <section className="card stagger stagger-4" aria-label="中长期6项核心指标体检">
        <div className="card-header">
          <div>
            <h2 className="card-title">中长期 6 项核心指标体检</h2>
            <p className="card-guide">
              严禁打分 · 至少 4 项同向才视作一致 · {checkup.date_span_note}（点击任意一行可展开完整依据）
            </p>
          </div>
          <div className="checkup-header-actions">
            <span className={`badge ${checkup.consensus_badge_class}`}>
              综合：{checkup.consensus_label}
            </span>
            <span className="badge badge-info num">
              {briefing?.counts_plain ??
                `有效 ${checkup.valid_count}/6（偏低 ${checkup.counts.low} · 中性 ${checkup.counts.neutral} · 偏贵 ${checkup.counts.high}）`}
            </span>
            <button type="button" className="brief-text-btn" onClick={toggleAllRows}>
              {allExpanded ? "收起详情" : "全部展开"}
            </button>
          </div>
        </div>

        <div className="checkup-list">
          {checkup.items.map((item) => {
            const isOpen = Boolean(expandedKeys[item.key]);
            const badgeText = item.semantic_label || item.rating_hint || item.rating;
            const badgeCls = item.semantic_badge_class || "badge-na";
            const pct = item.closeness_pct ?? 0;
            return (
              <div
                className={`checkup-item-box ${isOpen ? "is-open" : ""} ${item.closeness === "near" ? "is-near" : ""}`}
                key={item.key}
              >
                <div
                  className="checkup-row"
                  role="button"
                  tabIndex={0}
                  aria-expanded={isOpen}
                  onClick={() => toggleRow(item.key)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      toggleRow(item.key);
                    }
                  }}
                >
                  <span className="checkup-chevron" aria-hidden="true">
                    {isOpen ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
                  </span>

                  <div className="checkup-name-col">
                    <span className="checkup-name">{item.name}</span>
                    <span className="checkup-date num">{item.as_of_date}</span>
                  </div>

                  <div className="checkup-badge-col">
                    <span className={`badge ${badgeCls}`}>{badgeText}</span>
                  </div>

                  <div className="checkup-reading num">
                    {item.compact_reading || item.summary}
                  </div>

                  <div className="checkup-meter-col">
                    {!item.phase_pending && pct > 0 ? (
                      <>
                        <div className="checkup-meter-track" title={item.proximity_note || undefined}>
                          <div
                            className={`checkup-meter-fill ${meterToneClass(item)}`}
                            style={{ width: `${Math.min(100, Math.max(8, pct))}%` }}
                          />
                        </div>
                        <span className="checkup-meter-label">
                          {item.closeness === "near" ? "接近变盘线" : item.rating === "中性" ? "轨内常态" : "已处极端区"}
                        </span>
                      </>
                    ) : (
                      <span className="checkup-meter-label">暂不计入</span>
                    )}
                  </div>

                  <button
                    type="button"
                    className="insight-jump checkup-jump"
                    onClick={(e) => {
                      e.stopPropagation();
                      onJumpTab(item.jump_tab || "valuation", item.jump_anchor);
                    }}
                  >
                    进图
                    <ArrowRight size={12} />
                  </button>
                </div>

                {isOpen && (
                  <div className="checkup-expand">
                    <p className="checkup-expand-summary num">{item.summary}</p>
                    {(item.proximity_note || item.threshold_note) && (
                      <div className="checkup-expand-meta num">
                        {item.proximity_note && (
                          <span>
                            <strong>变盘距离：</strong>
                            {item.proximity_note}
                          </span>
                        )}
                        {item.threshold_note && (
                          <span>
                            <strong>判定门槛：</strong>
                            {item.threshold_note}
                          </span>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </section>
    </div>
  );
}
