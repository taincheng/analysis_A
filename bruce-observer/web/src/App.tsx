import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, setUnauthorizedHandler } from "./api/client";
import type {
  AuthStatus,
  AvailableDatesPayload,
  MacroChartsPayload,
  OpsStatusPayload,
  OverviewPayload,
  RangeKey,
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
import { TapeView } from "./views/TapeView";
import { ValuationView } from "./views/ValuationView";

function readInitialTab(): TabId {
  const hash = window.location.hash.replace("#", "");
  if (hash === "overview" || hash === "valuation" || hash === "macro" || hash === "tape" || hash === "ops") {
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

  const [overview, setOverview] = useState<OverviewPayload | null>(null);
  const [valuation, setValuation] = useState<ValuationChartsPayload | null>(null);
  const [macro, setMacro] = useState<MacroChartsPayload | null>(null);
  const [tape, setTape] = useState<TapeChartsPayload | null>(null);
  const [ops, setOps] = useState<OpsStatusPayload | null>(null);

  const [loadingTab, setLoadingTab] = useState(false);
  const [pageError, setPageError] = useState<string | null>(null);
  const overviewReqSeq = useRef(0);
  const tabReqSeq = useRef(0);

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

  // 同步 URL hash 方便前进后退与分享书签
  const handleTabChange = (tab: TabId) => {
    setActiveTab(tab);
    window.history.replaceState(null, "", `#${tab}`);
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  // 认证通过后拉取可选日期和总览数据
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
    return () => {
      cancelled = true;
    };
  }, [auth?.authenticated]);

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

  // 当运维页正在运行同步任务时，每 5 秒自动轮询一次状态
  useEffect(() => {
    if (!auth?.authenticated || activeTab !== "ops" || !ops?.sync_job.running) return;
    const timer = window.setInterval(() => {
      api
        .getOpsStatus(selectedDate)
        .then((res) => {
          setOps(res);
          if (!res.sync_job.running) {
            void loadOverview(selectedDate);
            void api.getDates(260).then(setDatesMeta);
          }
        })
        .catch(() => {
          /* ignore transient poll errors */
        });
    }, 5000);
    return () => window.clearInterval(timer);
  }, [auth?.authenticated, activeTab, ops?.sync_job.running, selectedDate, loadOverview]);

  const handleLogout = async () => {
    try {
      await api.logout();
    } finally {
      setAuth({ auth_enabled: true, authenticated: false });
      setOverview(null);
      setValuation(null);
      setMacro(null);
      setTape(null);
      setOps(null);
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
        authEnabled={auth.auth_enabled}
        onLogout={() => void handleLogout()}
      />

      <main className={`app-main ${loadingTab ? "updating-dim" : ""}`}>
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
            <ValuationView data={valuation} range={valRange} onRangeChange={setValRange} />
          ) : (
            <div className="loading-box">{loadingTab ? "正在加载估值与大资金图表..." : "暂无数据"}</div>
          ))}

        {activeTab === "macro" &&
          (macro ? (
            <MacroView data={macro} range={macroRange} onRangeChange={setMacroRange} />
          ) : (
            <div className="loading-box">{loadingTab ? "正在加载资金面与利率走势..." : "暂无数据"}</div>
          ))}

        {activeTab === "tape" &&
          (tape ? (
            <TapeView
              data={tape}
              range={tapeRange}
              universe={universe}
              onRangeChange={setTapeRange}
              onUniverseChange={setUniverse}
            />
          ) : (
            <div className="loading-box">{loadingTab ? "正在加载盘面与期权情绪..." : "暂无数据"}</div>
          ))}

        {activeTab === "ops" &&
          (ops ? (
            <OpsView data={ops} onRefresh={() => void loadActiveTab()} />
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
