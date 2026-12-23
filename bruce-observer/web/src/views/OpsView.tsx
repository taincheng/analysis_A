import { useState } from "react";
import { Clock, Database, Play, RefreshCw } from "lucide-react";
import { api, ApiError } from "../api/client";
import type { OpsStatusPayload, SyncTierKey } from "../api/types";

interface OpsViewProps {
  data: OpsStatusPayload;
  onRefresh: () => void;
}

const SYNC_TIERS: { tier: SyncTierKey; title: string; desc: string; schedule: string }[] = [
  {
    tier: "all",
    title: "一键全部同步（全层全量）",
    desc: "顺序拉取全市场盘面、期货期权、宏观资金面、估值与宽基ETF、18只行业雷达全部数据并重算发布",
    schedule: "随时按需手动一键触发（忽略周末跳过保护）",
  },
  {
    tier: "daily",
    title: "16:30 盘后主同步（全市场 + 行业雷达初筛）",
    desc: "更新全市场个股、期货、期权、宽基ETF/港股及 18 只行业 ETF 盘后初筛",
    schedule: "服务端默认每个工作日 16:30 自动执行",
  },
  {
    tier: "sector_evening",
    title: "21:30 行业雷达晚间清算（份额 + 净值 + 港股）",
    desc: "拉取当日上深交所官方 ETF 份额、净值快照与港股收盘，更新晚间无两融拥挤预警",
    schedule: "服务端默认每个工作日 21:30 自动执行",
  },
  {
    tier: "sector_preopen",
    title: "08:50 行业雷达盘前终审（重仓两融 + 补漏份额）",
    desc: "拉取前一交易日重仓股两融明细并补全份额，生成完整综合拥挤 Z 与 6/6 熔断终审",
    schedule: "服务端默认每个工作日 08:50 自动执行",
  },
  {
    tier: "weekly",
    title: "同步宏观资金与利率汇率",
    desc: "更新 DR007、央行逆回购、10年国债、中美利差与离岸人民币",
    schedule: "服务端默认每周六 10:00 自动执行",
  },
  {
    tier: "biweekly",
    title: "同步估值、宽基 ETF、港股与季报重仓",
    desc: "更新全A估值、股债性价比、19只宽基ETF份额、国家队、恒指恒科与18只行业ETF季报重仓",
    schedule: "服务端默认每月 1 / 15 / 28 日 10:30 自动执行",
  },
];

export function OpsView({ data, onRefresh }: OpsViewProps) {
  const [triggering, setTriggering] = useState<string | null>(null);
  const [forceWeekend, setForceWeekend] = useState(false);
  const [msg, setMsg] = useState<{ type: "ok" | "err"; text: string } | null>(null);

  const handleSync = async (tier: SyncTierKey) => {
    setTriggering(tier);
    setMsg(null);
    try {
      await api.triggerSync(tier, forceWeekend);
      setMsg({ type: "ok", text: `已启动后台同步任务（${tier}），完成后网页数据会自动切换为最新版本。` });
      onRefresh();
    } catch (err) {
      setMsg({
        type: "err",
        text: err instanceof ApiError ? err.message : "触发同步失败，请稍后重试。",
      });
    } finally {
      setTriggering(null);
    }
  };

  const { audit, health, storage, sync_job, scheduler } = data;

  return (
    <div className="view-stack">
      <div className="toolbar stagger stagger-1">
        <div>
          <h1 style={{ fontFamily: "var(--font-serif)", fontSize: 22 }}>数据更新状态与复盘观察纪要</h1>
          <p className="card-guide" style={{ marginTop: 2 }}>
            核对 10 项基础数据是否及时更新、查阅纪律化复盘记录，或手动触发一次数据同步
          </p>
        </div>
        <button type="button" className="pill-btn" onClick={onRefresh}>
          <RefreshCw size={14} />
          刷新状态
        </button>
      </div>

      {/* 本期市场观察纪要 */}
      <section className="card stagger stagger-1" id="sec-ops-audit">
        <div className="card-header">
          <div>
            <h2 className="card-title">{data.is_historical ? `${data.report_date} 历史观察纪要快照` : "本期市场观察纪要"}</h2>
            <p className="card-guide">
              记录日期：{audit.memo.created_date} ·{" "}
              {data.is_historical
                ? "按所选历史截点还原，不含之后日期的归档记录"
                : audit.memo.is_committed
                  ? "已正式归档追踪（若核心体检结论跳变会自动提示重评）"
                  : "当前为实时观察快照（若核心体检结论跳变会自动提示重评）"}
            </p>
          </div>
          <span className={`badge ${audit.memo.status_badge_class}`}>{audit.memo.status_label}</span>
        </div>
        <div className="memo-grid">
          {(audit.memo.rows ?? []).map((s) => (
            <div className="memo-item" key={s.label}>
              <div className="memo-label">{s.label}</div>
              <p style={{ fontSize: 13.5, color: "var(--ink-secondary)", lineHeight: 1.6 }}>{s.text}</p>
            </div>
          ))}
        </div>
      </section>

      {/* 手动同步控制台 + 数据库读写隔离状态 */}
      <div className="grid-2 stagger stagger-2">
        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">后台同步控制台</h2>
              <p className="card-guide">
                定时任务按日/周/双周自动在服务器运行；需要临时补数时也可在这里手动触发
              </p>
            </div>
            {sync_job.running && <span className="badge badge-neutral">正在后台同步：{sync_job.active_tier}</span>}
          </div>

          {!data.allow_manual_sync ? (
            <p style={{ fontSize: 13.5, color: "var(--ink-muted)" }}>
              当前服务端已关闭网页端手动触发（`BRUCE_WEB_ALLOW_SYNC=false`），由服务器定时任务统一维护更新。
            </p>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              {SYNC_TIERS.map((item) => (
                <div
                  key={item.tier}
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    gap: 12,
                    padding: "12px 14px",
                    borderRadius: "var(--radius-md)",
                    background: "var(--surface-tint)",
                    boxShadow: "0 0 0 1px var(--hairline)",
                  }}
                >
                  <div>
                    <div style={{ fontWeight: 600, fontSize: 14 }}>{item.title}</div>
                    <div style={{ fontSize: 12.5, color: "var(--ink-muted)", marginTop: 2 }}>{item.desc}</div>
                    <div style={{ fontSize: 11.5, color: "var(--ink-muted)", marginTop: 2 }}>{item.schedule}</div>
                  </div>
                  <button
                    type="button"
                    className="pill-btn primary"
                    disabled={sync_job.running || triggering !== null}
                    onClick={() => handleSync(item.tier)}
                    style={{ flexShrink: 0 }}
                  >
                    <Play size={13} />
                    {sync_job.running && sync_job.active_tier === item.tier ? "同步中" : "立即同步"}
                  </button>
                </div>
              ))}

              <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12.5, color: "var(--ink-muted)" }}>
                <input
                  type="checkbox"
                  checked={forceWeekend}
                  onChange={(e) => setForceWeekend(e.target.checked)}
                />
                周末/休市日也强制执行（忽略非交易日跳过保护）
              </label>

              {msg && (
                <div
                  style={{
                    padding: "10px 12px",
                    borderRadius: "var(--radius-md)",
                    fontSize: 13,
                    background: msg.type === "ok" ? "var(--teal-bg)" : "var(--vermilion-bg)",
                    color: msg.type === "ok" ? "var(--teal)" : "var(--vermilion)",
                  }}
                >
                  {msg.text}
                </div>
              )}

              {sync_job.last_result && (
                <div
                  style={{
                    padding: "10px 12px",
                    borderRadius: "var(--radius-md)",
                    background: "var(--surface-soft)",
                    fontSize: 12.5,
                    color: "var(--ink-secondary)",
                  }}
                >
                  <strong>最近一次网页触发结果：</strong>
                  {sync_job.last_result.tier} · 状态 <b>{sync_job.last_result.status}</b>
                  {sync_job.last_result.finished_at && `（完成于 ${sync_job.last_result.finished_at.slice(0, 19)}）`}
                  {sync_job.last_result.error && (
                    <div style={{ color: "var(--vermilion)", marginTop: 4 }}>{sync_job.last_result.error}</div>
                  )}
                </div>
              )}
            </div>
          )}
        </section>

        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">只读展示库隔离状态</h2>
              <p className="card-guide">
                网站全程读取只读副本，与后台同步写入完全物理隔离，避免查库与写库互相锁死
              </p>
            </div>
            <span className={`badge ${storage.serving_isolated ? "badge-ok" : "badge-neutral"}`}>
              <Database size={13} />
              {storage.serving_isolated ? "读写已隔离" : "直接读取主库"}
            </span>
          </div>

          <div className="grid-2" style={{ marginBottom: 14 }}>
            <div className="kpi-tile">
              <span className="kpi-label">只读展示副本 (bruce_serve.duckdb)</span>
              <span className="kpi-value num">
                {storage.serve_db.exists ? `${storage.serve_db.size_mb.toFixed(1)} MB` : "未生成"}
              </span>
              <span className="kpi-sub num">{storage.serve_db.updated_at ?? "将在下次同步后自动发布"}</span>
            </div>
            <div className="kpi-tile">
              <span className="kpi-label">计算主分析库 (bruce.duckdb)</span>
              <span className="kpi-value num">
                {storage.primary_db.exists ? `${storage.primary_db.size_mb.toFixed(1)} MB` : "缺失"}
              </span>
              <span className="kpi-sub num">{storage.primary_db.updated_at ?? "—"}</span>
            </div>
          </div>

          {audit.history.length > 0 && (
            <div>
              <div style={{ fontWeight: 650, fontSize: 14, marginBottom: 8 }}>历史观察纪要归档</div>
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>记录日期</th>
                      <th>状态</th>
                      <th>变动说明</th>
                    </tr>
                  </thead>
                  <tbody>
                    {audit.history.slice(0, 6).map((h) => (
                      <tr key={h.record_id}>
                        <td className="num" style={{ whiteSpace: "nowrap" }}>
                          {h.created_date}
                        </td>
                        <td>
                          <span className={`badge ${h.lifecycle_state === "active" ? "badge-ok" : "badge-na"}`}>
                            {h.lifecycle_label}
                          </span>
                        </td>
                        <td>{h.invalidation_reason}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </section>
      </div>

      {/* 服务端内置定时自动同步任务面板 */}
      {scheduler && (
        <section className="card stagger stagger-2">
          <div className="card-header">
            <div>
              <h2 className="card-title">
                <Clock size={15} style={{ verticalAlign: "-2px", marginRight: 6 }} />
                服务端定时自动同步计划（{scheduler.timezone}）
              </h2>
              <p className="card-guide">
                {scheduler.enabled && scheduler.running
                  ? scheduler.next_run
                    ? `后台定时调度器已随服务自动启动，下次触发：${scheduler.next_run.scheduled_at}（${scheduler.next_run.label}）`
                    : "后台定时调度器运行中，到点自动拉数并刷新展示库"
                  : scheduler.mode === "external_cron"
                    ? "当前为只读 Web 容器模式，定时同步由独立的 scheduler 容器自动托管"
                    : "当前已通过配置关闭内嵌定时调度（可设置 BRUCE_WEB_AUTO_SCHEDULE=true 开启）"}
              </p>
            </div>
            <span
              className={`badge ${
                scheduler.enabled && scheduler.running
                  ? "badge-ok"
                  : scheduler.mode === "external_cron"
                    ? "badge-info"
                    : "badge-na"
              }`}
            >
              {scheduler.enabled && scheduler.running
                ? "自动定时运行中"
                : scheduler.mode === "external_cron"
                  ? "外部容器托管"
                  : "已关闭"}
            </span>
          </div>
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>定时任务</th>
                  <th>触发周期</th>
                  <th>下次自动触发</th>
                  <th>最近自动执行</th>
                </tr>
              </thead>
              <tbody>
                {scheduler.jobs.map((job) => (
                  <tr
                    key={job.tier}
                    className={scheduler.next_run?.tier === job.tier ? "row-highlight" : undefined}
                  >
                    <td style={{ fontWeight: 600, color: "var(--ink)" }}>{job.label}</td>
                    <td className="num">{job.schedule_text}</td>
                    <td className="num" style={{ fontWeight: 600 }}>
                      {job.next_run_at}
                    </td>
                    <td className="num" style={{ color: "var(--ink-muted)" }}>
                      {job.last_triggered_at ?? "本次启动后尚未到点"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* 10 项核心数据更新明细 */}
      {health && (
        <section className="card stagger stagger-3">
          <div className="card-header">
            <div>
              <h2 className="card-title">
                {data.is_historical
                  ? `截至 ${data.report_date} 的 10 项基础数据时效快照`
                  : "10 项基础数据新鲜度明细"}
              </h2>
              <p className="card-guide">{health.summary_note}</p>
            </div>
            <span className={`badge ${health.overall_badge_class}`}>{health.overall_label}</span>
          </div>
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>所属维度</th>
                  <th>数据项目</th>
                  <th>最新日期</th>
                  <th>时效说明</th>
                  <th>状态</th>
                  <th>记录数</th>
                </tr>
              </thead>
              <tbody>
                {health.freshness.map((f) => (
                  <tr key={`${f.group}-${f.dataset}`}>
                    <td>{f.group}</td>
                    <td style={{ fontWeight: 550, color: "var(--ink)" }}>{f.dataset}</td>
                    <td className="num">{f.latest_date}</td>
                    <td className="num">{f.age_txt}</td>
                    <td>
                      <span className={`badge ${f.status_class}`}>{f.status_label}</span>
                    </td>
                    <td className="num">{f.row_count.toLocaleString()}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* 近期后台流水线执行记录 */}
      {health && health.recent_pipeline_runs.length > 0 && (
        <section className="card stagger stagger-4">
          <div className="card-header">
            <div>
              <h2 className="card-title">近期后台同步记录</h2>
              <p className="card-guide">记录每次自动或手动同步的耗时与执行结果</p>
            </div>
          </div>
          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>同步类型</th>
                  <th>开始时间</th>
                  <th>完成时间</th>
                  <th>状态</th>
                  <th>步骤明细</th>
                </tr>
              </thead>
              <tbody>
                {health.recent_pipeline_runs.map((run) => (
                  <tr key={run.run_id}>
                    <td style={{ fontWeight: 600 }}>{run.tier}</td>
                    <td className="num">{run.started_at.slice(0, 19).replace("T", " ")}</td>
                    <td className="num">{run.finished_at.slice(0, 19).replace("T", " ")}</td>
                    <td>
                      <span
                        className={`badge ${
                          run.status === "success"
                            ? "badge-ok"
                            : run.status === "failed"
                              ? "badge-high"
                              : "badge-neutral"
                        }`}
                      >
                        {run.status}
                      </span>
                    </td>
                    <td className="num" style={{ fontSize: 12.5 }}>
                      {(run.steps ?? []).map((s) => `${s.name}(${s.status}, ${s.elapsed_seconds}s)`).join(" · ") || "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}
