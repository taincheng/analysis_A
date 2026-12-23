import type {
  AuthStatus,
  AvailableDatesPayload,
  EtfReportSortKey,
  MacroChartsPayload,
  OpsStatusPayload,
  OverviewPayload,
  RangeKey,
  SectorRadarDetailPayload,
  SectorRadarPayload,
  SyncStatusPayload,
  SyncTierKey,
  TapeChartsPayload,
  UniverseKey,
  ValuationChartsPayload,
} from "./types";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

let unauthorizedHandler: (() => void) | null = null;

export function setUnauthorizedHandler(fn: () => void): void {
  unauthorizedHandler = fn;
}

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(url, {
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
    ...init,
  });

  if (resp.status === 401) {
    let msg = "请先登录后查看";
    try {
      const data = (await resp.json()) as { detail?: string };
      if (data.detail) msg = data.detail;
    } catch {
      /* ignore */
    }
    if (!url.includes("/auth/login") && unauthorizedHandler) {
      unauthorizedHandler();
    }
    throw new ApiError(401, msg);
  }

  if (!resp.ok) {
    let msg = `请求失败 (${resp.status})`;
    try {
      const data = (await resp.json()) as { detail?: string };
      if (data.detail) msg = data.detail;
    } catch {
      /* ignore */
    }
    throw new ApiError(resp.status, msg);
  }

  return (await resp.json()) as T;
}

function buildQuery(params: Record<string, string | null | undefined>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== null && v !== undefined && v !== "") {
      sp.set(k, v);
    }
  }
  const s = sp.toString();
  return s ? `?${s}` : "";
}

export const api = {
  getAuthStatus: () => requestJson<AuthStatus>("/api/v1/auth/status"),
  login: (password: string) =>
    requestJson<AuthStatus>("/api/v1/auth/login", {
      method: "POST",
      body: JSON.stringify({ password }),
    }),
  logout: () => requestJson<AuthStatus>("/api/v1/auth/logout", { method: "POST" }),
  getDates: (limit = 260) => requestJson<AvailableDatesPayload>(`/api/v1/meta/dates?limit=${limit}`),
  getOverview: (date?: string | null) =>
    requestJson<OverviewPayload>(`/api/v1/overview${buildQuery({ date })}`),
  getValuationCharts: (date?: string | null, range: RangeKey = "1y") =>
    requestJson<ValuationChartsPayload>(`/api/v1/charts/valuation${buildQuery({ date, range })}`),
  getMacroCharts: (date?: string | null, range: RangeKey = "1y") =>
    requestJson<MacroChartsPayload>(`/api/v1/charts/macro${buildQuery({ date, range })}`),
  getTapeCharts: (date?: string | null, range: RangeKey = "90d", universe: UniverseKey = "sh_sz") =>
    requestJson<TapeChartsPayload>(`/api/v1/charts/tape${buildQuery({ date, range, universe })}`),
  getSectorRadar: (date?: string | null) =>
    requestJson<SectorRadarPayload>(`/api/v1/sector-radar${buildQuery({ date })}`),
  getSectorRadarDetail: (thscode: string, date?: string | null, days = 60) =>
    requestJson<SectorRadarDetailPayload>(
      `/api/v1/sector-radar/${encodeURIComponent(thscode)}${buildQuery({ date, days: String(days) })}`,
    ),
  getOpsStatus: (date?: string | null) =>
    requestJson<OpsStatusPayload>(`/api/v1/ops/status${buildQuery({ date })}`),
  getSyncStatus: () => requestJson<SyncStatusPayload>("/api/v1/ops/sync/status"),
  triggerSync: (tier: SyncTierKey, forceWeekend = false) =>
    requestJson<{ accepted: boolean; sync_job: OpsStatusPayload["sync_job"] }>("/api/v1/ops/sync", {
      method: "POST",
      body: JSON.stringify({ tier, force_weekend: forceWeekend }),
    }),
  getEtfReportExportUrl: (
    format: "md" | "csv",
    date?: string | null,
    sort: EtfReportSortKey = "flow_5d",
  ) => `/api/v1/reports/etf-flows.${format}${buildQuery({ date, sort })}`,
};
