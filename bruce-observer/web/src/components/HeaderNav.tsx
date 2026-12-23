import {
  Activity,
  BarChart3,
  ChevronLeft,
  ChevronRight,
  Compass,
  Landmark,
  LogOut,
  Radar,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  TrendingUp,
} from "lucide-react";
import type { HealthView, SyncStatusPayload, TabId } from "../api/types";

interface HeaderNavProps {
  activeTab: TabId;
  onTabChange: (tab: TabId) => void;
  dates: string[];
  selectedDate: string | null;
  latestDate: string | null;
  onDateChange: (dt: string | null) => void;
  health: HealthView | null;
  syncStatus: SyncStatusPayload | null;
  syncSubmitting: boolean;
  onSyncAll: () => void;
  authEnabled: boolean;
  onLogout: () => void;
}

const TABS: { id: TabId; label: string; icon: typeof Compass }[] = [
  { id: "overview", label: "今日总览", icon: Compass },
  { id: "valuation", label: "估值与大资金", icon: BarChart3 },
  { id: "macro", label: "资金面与利率", icon: Landmark },
  { id: "tape", label: "盘面与期权", icon: Activity },
  { id: "sector_radar", label: "板块拥挤雷达", icon: Radar },
  { id: "ops", label: "数据与复盘", icon: ShieldCheck },
];

export function HeaderNav({
  activeTab,
  onTabChange,
  dates,
  selectedDate,
  latestDate,
  onDateChange,
  health,
  syncStatus,
  syncSubmitting,
  onSyncAll,
  authEnabled,
  onLogout,
}: HeaderNavProps) {
  const effectiveDate = selectedDate ?? latestDate ?? "";
  const currentIdx = dates.indexOf(effectiveDate);
  const canPrev = currentIdx >= 0 && currentIdx < dates.length - 1;
  const canNext = currentIdx > 0;
  const isHistorical = Boolean(selectedDate && latestDate && selectedDate !== latestDate);
  const isSyncing = Boolean(syncSubmitting || syncStatus?.sync_job.running);
  const activeTier = syncStatus?.sync_job.active_tier;
  const allowManualSync = syncStatus?.allow_manual_sync ?? true;
  const nextAuto = syncStatus?.scheduler?.next_run;
  const autoRunning = Boolean(syncStatus?.scheduler?.enabled && syncStatus?.scheduler?.running);

  const syncTitle = isSyncing
    ? `后台正在同步（${activeTier ?? "all"}），完成后会自动刷新页面数据`
    : nextAuto
      ? `一键同步全部数据（行情/宏观/估值/宽基ETF/18只行业雷达）｜服务端自动定时已开启，下次：${nextAuto.scheduled_at}（${nextAuto.label}）`
      : "一键同步全部数据（行情/宏观/估值/宽基ETF/18只行业雷达）";

  return (
    <header className="app-header">
      <div className="header-inner">
        <div className="header-top">
          <div className="brand-group">
            <div className="brand-mark" aria-hidden="true">
              <TrendingUp size={18} />
            </div>
            <div>
              <div className="brand-title">A 股市场状态与数据结论看板</div>
              <div className="brand-sub">
                大白话市场状态追踪 · 状态描述 ≠ 择时指令
                {autoRunning && nextAuto && (
                  <span className="num" style={{ marginLeft: 8, color: "var(--teal)", fontWeight: 550 }}>
                    · 自动定时已开启（下次 {nextAuto.scheduled_at.slice(5)}）
                  </span>
                )}
              </div>
            </div>
          </div>

          <div className="header-controls">
            {allowManualSync && (
              <button
                type="button"
                className="pill-btn primary"
                disabled={isSyncing}
                onClick={onSyncAll}
                title={syncTitle}
              >
                <RefreshCw size={14} className={isSyncing ? "spin" : undefined} />
                {isSyncing ? (activeTier === "all" ? "全部同步中…" : "后台同步中…") : "一键全部同步"}
              </button>
            )}
            {dates.length > 0 && (
              <div className="date-picker-group" aria-label="历史交易日切换">
                <button
                  type="button"
                  className="icon-btn"
                  title="前一个交易日"
                  aria-label="前一个交易日"
                  disabled={!canPrev}
                  onClick={() => canPrev && onDateChange(dates[currentIdx + 1])}
                >
                  <ChevronLeft size={16} />
                </button>
                <select
                  className="date-select"
                  aria-label="选择查看日期"
                  value={effectiveDate}
                  onChange={(e) => {
                    const val = e.target.value;
                    onDateChange(val === latestDate ? null : val);
                  }}
                >
                  {dates.map((d) => (
                    <option key={d} value={d}>
                      {d === latestDate ? `${d}（最新）` : d}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  className="icon-btn"
                  title="后一个交易日"
                  aria-label="后一个交易日"
                  disabled={!canNext}
                  onClick={() => {
                    if (!canNext) return;
                    const nextDt = dates[currentIdx - 1];
                    onDateChange(nextDt === latestDate ? null : nextDt);
                  }}
                >
                  <ChevronRight size={16} />
                </button>
              </div>
            )}

            {isHistorical && (
              <button type="button" className="pill-btn" onClick={() => onDateChange(null)}>
                <RotateCcw size={14} />
                回到最新
              </button>
            )}

            {health && (
              <button
                type="button"
                className="pill-btn"
                onClick={() => onTabChange("ops")}
                title={health.summary_note}
              >
                <span className={`badge ${health.overall_badge_class}`} style={{ padding: "2px 8px" }}>
                  {health.overall_label}
                </span>
              </button>
            )}

            {authEnabled && (
              <button type="button" className="pill-btn" onClick={onLogout} title="退出登录">
                <LogOut size={14} />
                退出
              </button>
            )}
          </div>
        </div>

        <nav className="nav-tabs" aria-label="主视图导航">
          {TABS.map((t) => {
            const Icon = t.icon;
            const active = activeTab === t.id;
            return (
              <button
                key={t.id}
                type="button"
                className={`nav-tab ${active ? "active" : ""}`}
                aria-current={active ? "page" : undefined}
                onClick={() => onTabChange(t.id)}
              >
                <Icon size={15} />
                {t.label}
              </button>
            );
          })}
        </nav>
      </div>
    </header>
  );
}
