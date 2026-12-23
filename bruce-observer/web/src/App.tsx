import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, setUnauthorizedHandler } from "./api/client";
import type {
  AuthStatus,
  AvailableDatesPayload,
  MacroChartsPayload,
  OpsStatusPayload,
  OverviewPayload,
  RangeKey,
  SectorRadarPayload,
  SyncStatusPayload,
  TabId,
  TapeChartsPayload,
  UniverseKey,
  ValuationChartsPayload,
} from "./api/types";
import { HeaderNav } from "./components/HeaderNav";
import { LoginGate } from "./components/LoginGate";
import { MacroView } from "./views/MacroView";
import { OpsView } from "./views/OpsView";
import { OverviewView } from "./views/OverviewView";
import { SectorRadarView } from "./views/SectorRadarView";
import { TapeView } from "./views/TapeView";
import { ValuationView } from "./views/ValuationView";

function readInitialTab(): TabId {
  const hash = window.location.hash.replace("#", "");
  if (
    hash === "overview" ||
    hash === "valuation" ||
    hash === "macro" ||
    hash === "tape" ||
    hash === "sector_radar" ||
    hash === "ops"
  ) {
    return hash;
  }
  return "overview";
}

export function App() {
  const [auth, setAuth] = useState<AuthStatus | null>(null);
  const [authError, setAuthError] = useState<string | null>(null);

  const [activeTab, setActiveTab] = useState<TabId>(readInitialTab);
  const [selectedDate, setSelectedDate] = useState<string | null>(null);
  const [datesMeta, setDatesMeta] = useState<AvailableDatesPayload>({
    latest_date: null,
    earliest_date: null,
    total_count: 0,
    dates: [],
  });

  const [valRange, setValRange] = useState<RangeKey>("1y");
  const [macroRange, setMacroRange] = useState<RangeKey>("1y");
  const [tapeRange, setTapeRange] = useState<RangeKey>("90d");
  const [universe, setUniverse] = useState<UniverseKey>("sh_sz");
  const [hs300Overlay, setHs300Overlay] = useState(false);

  const [overview, setOverview] = useState<OverviewPayload | null>(null);
  const [valuation, setValuation] = useState<ValuationChartsPayload | null>(null);
  const [macro, setMacro] = useState<MacroChartsPayload | null>(null);
  const [tape, setTape] = useState<TapeChartsPayload | null>(null);
  const [sectorRadar, setSectorRadar] = useState<SectorRadarPayload | null>(null);
  const [ops, setOps] = useState<OpsStatusPayload | null>(null);
  const [syncStatus, setSyncStatus] = useState<SyncStatusPayload | null>(null);
  const [syncSubmitting, setSyncSubmitting] = useState(false);
  const [syncBanner, setSyncBanner] = useState<{ tone: "info" | "ok" | "err"; text: string } | null>(null);

  const [loadingTab, setLoadingTab] = useState(false);
  const [pageError, setPageError] = useState<string | null>(null);
  const [focusAnchor, setFocusAnchor] = useState<string | null>(null);
  const [anchorSeq, setAnchorSeq] = useState(0);
  const overviewReqSeq = useRef(0);
  const tabReqSeq = useRef(0);
  const prevSyncRunningRef = useRef(false);

  // 全局 401 自动切回登录页
  useEffect(() => {
    setUnauthorizedHandler(() => {
      setAuth({ auth_enabled: true, authenticated: false });
    });
  }, []);

  // 启动检查鉴权状态
  const checkAuth = useCallback(async () => {
    setAuthError(null);
    try {
      const status = await api.getAuthStatus();
      setAuth(status);
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : "无法连接后端服务");
    }
  }, []);

  useEffect(() => {
    void checkAuth();
  }, [checkAuth]);

  // 同步 URL hash 并支持从总览精准下钻滚动到详情页指定图表
  const handleTabChange = (tab: TabId, anchorId?: string) => {
    setActiveTab(tab);
    window.history.replaceState(null, "", `#${tab}`);
    if (anchorId) {
      setFocusAnchor(anchorId);
      setAnchorSeq((n) => n + 1);
    } else {
      setFocusAnchor(null);
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  };

  // 目标详情页加载完成后平滑滚动到锚点并短暂高亮边框
  useEffect(() => {
    if (!focusAnchor || loadingTab) return;
    let clearFlashTimer: number | undefined;
    const scrollTimer = window.setTimeout(() => {
      const el = document.getElementById(focusAnchor);
      if (!el) return;
      el.scrollIntoView({ behavior: "smooth", block: "start" });
      el.classList.remove("anchor-flash");
      // 强制回流以重启动画
      void el.offsetWidth;
      el.classList.add("anchor-flash");
      clearFlashTimer = window.setTimeout(() => {
        el.classList.remove("anchor-flash");
      }, 1800);
    }, 120);
    return () => {
      window.clearTimeout(scrollTimer);
      if (clearFlashTimer !== undefined) window.clearTimeout(clearFlashTimer);
    };
  }, [activeTab, loadingTab, focusAnchor, anchorSeq, valuation, macro, tape, ops]);

  // 认证通过后拉取可选日期和同步/定时状态
  const refreshSyncStatus = useCallback(async () => {
    try {
      const st = await api.getSyncStatus();
      setSyncStatus(st);
      return st;
    } catch {
      return null;
    }
  }, []);

  useEffect(() => {
    if (!auth?.authenticated) return;
    let cancelled = false;
    api
      .getDates(260)
      .then((res) => {
        if (!cancelled) setDatesMeta(res);
      })
      .catch(() => {
        /* handled gracefully */
      });
    void refreshSyncStatus();
    return () => {
      cancelled = true;
    };
  }, [auth?.authenticated, refreshSyncStatus]);

  const loadOverview = useCallback(async (dt: string | null) => {
    const seq = ++overviewReqSeq.current;
    try {
      const res = await api.getOverview(dt);
      if (seq === overviewReqSeq.current) {
        setOverview(res);
      }
    } catch (err) {
      if (seq === overviewReqSeq.current && !(err instanceof ApiError && err.status === 401)) {
        setPageError(err instanceof Error ? err.message : "加载今日总览失败");
      }
    }
  }, []);

  // 非总览页切换日期时，也同步刷新顶栏健康状态与总览快照
  useEffect(() => {
    if (!auth?.authenticated || activeTab === "overview") return;
    setPageError(null);
    void loadOverview(selectedDate);
  }, [auth?.authenticated, activeTab, selectedDate, loadOverview]);

  // 按需加载当前激活页签数据（带请求序号防并发乱序覆盖）
  const loadActiveTab = useCallback(async () => {
    if (!auth?.authenticated) return;
    const seq = ++tabReqSeq.current;
    setLoadingTab(true);
    setPageError(null);
    try {
      if (activeTab === "overview") {
        const ovSeq = ++overviewReqSeq.current;
        const res = await api.getOverview(selectedDate);
        if (seq === tabReqSeq.current && ovSeq === overviewReqSeq.current) {
          setOverview(res);
        }
      } else if (activeTab === "valuation") {
        const res = await api.getValuationCharts(selectedDate, valRange);
        if (seq === tabReqSeq.current) setValuation(res);
      } else if (activeTab === "macro") {
        const res = await api.getMacroCharts(selectedDate, macroRange);
        if (seq === tabReqSeq.current) setMacro(res);
      } else if (activeTab === "tape") {
        const res = await api.getTapeCharts(selectedDate, tapeRange, universe);
        if (seq === tabReqSeq.current) setTape(res);
      } else if (activeTab === "sector_radar") {
        const res = await api.getSectorRadar(selectedDate);
        if (seq === tabReqSeq.current) setSectorRadar(res);
      } else if (activeTab === "ops") {
        const res = await api.getOpsStatus(selectedDate);
        if (seq === tabReqSeq.current) setOps(res);
      }
    } catch (err) {
      if (seq === tabReqSeq.current && !(err instanceof ApiError && err.status === 401)) {
        setPageError(err instanceof Error ? err.message : "加载数据失败");
      }
    } finally {
      if (seq === tabReqSeq.current) {
        setLoadingTab(false);
      }
    }
  }, [auth?.authenticated, activeTab, selectedDate, valRange, macroRange, tapeRange, universe]);

  useEffect(() => {
    void loadActiveTab();
  }, [loadActiveTab]);

  // 顶栏「一键全部同步」触发逻辑
  const handleSyncAll = useCallback(async () => {
    if (syncSubmitting || syncStatus?.sync_job.running) return;
    setSyncSubmitting(true);
    setSyncBanner(null);
    try {
      const res = await api.triggerSync("all", true);
      setSyncStatus((prev) =>
        prev
          ? { ...prev, sync_job: res.sync_job }
          : {
              allow_manual_sync: true,
              sync_job: res.sync_job,
              scheduler: {
                enabled: false,
                running: false,
                mode: "disabled",
                timezone: "Asia/Shanghai",
                pending_tiers: [],
                next_run: null,
                jobs: [],
              },
            },
      );
      setSyncBanner({
        tone: "info",
        text: "已启动后台「一键全部同步」（全市场盘面 + 宏观 + 估值/宽基ETF + 18只行业雷达），完成后将自动刷新页面数据…",
      });
    } catch (err) {
      setSyncBanner({
        tone: "err",
        text: err instanceof ApiError ? err.message : "启动一键全部同步失败，请稍后重试。",
      });
    } finally {
      setSyncSubmitting(false);
    }
  }, [syncSubmitting, syncStatus?.sync_job.running]);

  // 全局轮询后台同步进度（每 3 秒一次，无论当前在哪个页签，完成后自动刷新全站数据）
  useEffect(() => {
    if (!auth?.authenticated) return;
    const isRunning = Boolean(syncStatus?.sync_job.running);
    if (prevSyncRunningRef.current && !isRunning) {
      const last = syncStatus?.sync_job.last_result;
      if (last) {
        if (last.status === "failed") {
          setSyncBanner({
            tone: "err",
            text: `后台同步（${last.tier}）执行失败：${last.error ?? "请前往「数据与复盘」页查看详情"}`,
          });
        } else {
          const srcTxt = last.trigger_source === "auto" ? "服务端定时自动同步" : "后台同步";
          setSyncBanner({
            tone: "ok",
            text: `${srcTxt}（${last.tier}）已完成（状态：${last.status}），页面数据已自动刷新为最新版本。`,
          });
        }
      }
      void api.getDates(260).then(setDatesMeta).catch(() => {});
      void loadOverview(selectedDate);
      void loadActiveTab();
    }
    prevSyncRunningRef.current = isRunning;

    const intervalMs = isRunning ? 3000 : 30000;
    const timer = window.setInterval(() => {
      void refreshSyncStatus();
    }, intervalMs);
    return () => window.clearInterval(timer);
  }, [
    auth?.authenticated,
    syncStatus?.sync_job.running,
    syncStatus?.sync_job.last_result,
    selectedDate,
    loadOverview,
    loadActiveTab,
    refreshSyncStatus,
  ]);

  const handleLogout = async () => {
    try {
      await api.logout();
    } finally {
      setAuth({ auth_enabled: true, authenticated: false });
      setOverview(null);
      setValuation(null);
      setMacro(null);
      setTape(null);
      setSectorRadar(null);
      setOps(null);
      setSyncStatus(null);
      setSyncBanner(null);
    }
  };

  if (authError) {
    return (
      <div className="login-shell">
        <div className="login-card">
          <h2 className="card-title">暂时无法连接到数据服务</h2>
          <div className="error-box">{authError}</div>
          <button type="button" className="pill-btn primary" onClick={() => void checkAuth()}>
            重新连接
          </button>
        </div>
      </div>
    );
  }

  if (auth === null) {
    return <div className="loading-box">正在连接市场数据看板...</div>;
  }

  if (auth.auth_enabled && !auth.authenticated) {
    return <LoginGate onSuccess={() => setAuth({ auth_enabled: true, authenticated: true })} />;
  }

  const isHistorical = Boolean(selectedDate && datesMeta.latest_date && selectedDate !== datesMeta.latest_date);

  return (
    <>
      <HeaderNav
        activeTab={activeTab}
        onTabChange={handleTabChange}
        dates={datesMeta.dates}
        selectedDate={selectedDate}
        latestDate={datesMeta.latest_date}
        onDateChange={setSelectedDate}
        health={overview?.health ?? ops?.health ?? null}
        syncStatus={syncStatus}
        syncSubmitting={syncSubmitting}
        onSyncAll={() => void handleSyncAll()}
        authEnabled={auth.auth_enabled}
        onLogout={() => void handleLogout()}
      />

      <main className={`app-main ${loadingTab ? "updating-dim" : ""}`}>
        {syncBanner && (
          <div
            className={`callout-note ${syncBanner.tone === "err" ? "warn" : ""}`}
            style={{
              marginBottom: 14,
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              gap: 12,
              background:
                syncBanner.tone === "ok"
                  ? "var(--teal-bg)"
                  : syncBanner.tone === "err"
                    ? "var(--vermilion-bg)"
                    : undefined,
              color:
                syncBanner.tone === "ok"
                  ? "var(--teal)"
                  : syncBanner.tone === "err"
                    ? "var(--vermilion)"
                    : undefined,
            }}
          >
            <span>{syncBanner.text}</span>
            <button
              type="button"
              className="pill-btn"
              style={{ minHeight: 30, padding: "0 10px", fontSize: 12 }}
              onClick={() => setSyncBanner(null)}
            >
              关闭
            </button>
          </div>
        )}
        {isHistorical && (
          <div className="history-banner" style={{ marginBottom: 16 }}>
            <span>
              {loadingTab
                ? `正在切换并还原 ${selectedDate} 当日的市场数据快照...`
                : (
                  <>
                    当前正在回看历史日期 <strong>{selectedDate}</strong> 的市场状态快照（最新可用日期：{datesMeta.latest_date}）
                  </>
                )}
            </span>
            <button
              type="button"
              className="pill-btn"
              style={{ minHeight: 34 }}
              onClick={() => setSelectedDate(null)}
            >
              切回最新数据
            </button>
          </div>
        )}

        {pageError && (
          <div className="error-box" style={{ marginBottom: 16 }}>
            {pageError}
          </div>
        )}

        {activeTab === "overview" &&
          (overview ? (
            <OverviewView data={overview} onJumpTab={handleTabChange} />
          ) : (
            <div className="loading-box">正在整理今日大白话数据结论...</div>
          ))}

        {activeTab === "valuation" &&
          (valuation ? (
            <ValuationView
              data={valuation}
              range={valRange}
              hs300Overlay={hs300Overlay}
              onRangeChange={setValRange}
              onToggleHs300={() => setHs300Overlay((v) => !v)}
              onBackOverview={() => handleTabChange("overview")}
            />
          ) : (
            <div className="loading-box">{loadingTab ? "正在加载估值与大资金图表..." : "暂无数据"}</div>
          ))}

        {activeTab === "macro" &&
          (macro ? (
            <MacroView
              data={macro}
              range={macroRange}
              hs300Overlay={hs300Overlay}
              onRangeChange={setMacroRange}
              onToggleHs300={() => setHs300Overlay((v) => !v)}
              onBackOverview={() => handleTabChange("overview")}
            />
          ) : (
            <div className="loading-box">{loadingTab ? "正在加载资金面与利率走势..." : "暂无数据"}</div>
          ))}

        {activeTab === "tape" &&
          (tape ? (
            <TapeView
              data={tape}
              range={tapeRange}
              universe={universe}
              focusAnchor={focusAnchor}
              hs300Overlay={hs300Overlay}
              onRangeChange={setTapeRange}
              onUniverseChange={setUniverse}
              onToggleHs300={() => setHs300Overlay((v) => !v)}
              onBackOverview={() => handleTabChange("overview")}
            />
          ) : (
            <div className="loading-box">{loadingTab ? "正在加载盘面与期权情绪..." : "暂无数据"}</div>
          ))}

        {activeTab === "sector_radar" &&
          (sectorRadar ? (
            <SectorRadarView
              data={sectorRadar}
              selectedDate={selectedDate}
              onBackOverview={() => handleTabChange("overview")}
            />
          ) : (
            <div className="loading-box">{loadingTab ? "正在加载 18 只行业 ETF 拥挤度雷达..." : "暂无数据"}</div>
          ))}

        {activeTab === "ops" &&
          (ops ? (
            <OpsView
              data={ops}
              onRefresh={() => {
                void loadActiveTab();
                void refreshSyncStatus();
              }}
            />
          ) : (
            <div className="loading-box">{loadingTab ? "正在检查数据更新明细..." : "暂无数据"}</div>
          ))}
      </main>

      <footer className="app-footer">
        <span>
          数据来源：{overview?.compliance.source ?? "同花顺金融数据 API 及公开市场统计"} ·{" "}
          <strong>{overview?.compliance.principle ?? "状态描述 ≠ 择时指令"}</strong>
        </span>
        <span>
          {overview?.compliance.disclaimer ??
            "本看板仅用于客观市场状态追踪与复盘参考，不构成任何投资建议或买卖择时指令。"}
        </span>
      </footer>
    </>
  );
}
