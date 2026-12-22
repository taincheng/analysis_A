export type TabId = "overview" | "valuation" | "macro" | "tape" | "ops";
export type RangeKey = "90d" | "6m" | "1y" | "3y" | "5y" | "all";
export type UniverseKey = "sh_sz" | "all_a";

export interface AuthStatus {
  auth_enabled: boolean;
  authenticated: boolean;
}

export interface AvailableDatesPayload {
  latest_date: string | null;
  earliest_date: string | null;
  total_count: number;
  dates: string[];
}

export interface PillarCard {
  anchor: string;
  title: string;
  subtitle: string;
  status_label: string;
  badge_class: string;
  meta_pill: string;
  bullets: string[];
}

export interface PlainSummaryLeadPoint {
  label: string;
  tone: string;
  text: string;
}

export interface PlainSummary {
  headline: string;
  lead_paragraph: string;
  lead_points?: PlainSummaryLeadPoint[];
  freshness_note: string;
  pillars: PillarCard[];
}

export interface BenchmarkCard {
  name: string;
  sub_role: string;
  code: string;
  as_of: string;
  value: string;
  d1_val: number | null;
  d1_txt: string;
  d5_txt: string;
  d20_txt: string;
  d60_txt: string;
  invert_color: boolean;
  is_amount_card?: boolean;
}

export interface InsightItem {
  level: "info" | "warn" | "ok" | "danger" | string;
  tag: string;
  text: string;
}

export interface CheckupItemPlain {
  key: string;
  name: string;
  short_name: string;
  sub_desc: string;
  as_of_date: string;
  rating: string;
  rating_hint: string;
  summary: string;
  phase_pending: boolean;
}

export interface TriggerProximityRow {
  key: string;
  name: string;
  rating: string;
  current: string;
  threshold: string;
  distance: string;
  closeness: "near" | "mid" | "far" | string;
}

export interface AuditMemo {
  is_committed: boolean;
  created_date: string;
  status_label: string;
  status_badge_class: string;
  rows: { label: string; text: string }[];
}

export interface AuditHistoryRow {
  record_id: string;
  created_date: string;
  lifecycle_state: string;
  lifecycle_label: string;
  invalidation_reason: string;
}

export interface FreshnessRow {
  group: string;
  dataset: string;
  latest_date: string;
  age_days: number | null;
  sla_max_days: number;
  age_txt: string;
  status: string;
  status_label: string;
  status_class: string;
  row_count: number;
}

export interface PipelineRunLog {
  run_id: string;
  tier: string;
  started_at: string;
  finished_at: string;
  status: string;
  audit_alert_required?: boolean;
  steps?: { name: string; status: string; elapsed_seconds: number; returncode: number }[];
}

export interface HealthView {
  overall_status: string;
  overall_label: string;
  overall_badge_class: string;
  summary_note: string;
  reference_date: string;
  recent_sync_failed: number;
  recent_sync_failures: { job_name: string; started_at: string; error_message: string }[];
  recent_pipeline_runs: PipelineRunLog[];
  freshness: FreshnessRow[];
}

export interface L1Data {
  as_of_date: string;
  overall_regime: string;
  overall_regime_plain: string;
  overall_regime_class: string;
  regime_streak_days: number;
  dr007_spread_d5: string;
  cn10y_d20: string;
  cn_us_d20: string;
  usdcnh_d60: string;
  val_rate_plain_label: string;
  val_rate_badge_class: string;
  hs300_pe: string;
  hs300_pe_pct_5y: string;
  hs300_pe_pct_10y: string;
  cn_10y_cgb: string;
  cn_10y_trend_60d: string;
  dr007: string;
  dr007_20d_avg: string;
  omo_anchor: string;
  anchor_effective: string;
  corridor_range: string;
  dr007_spread_pct: string;
  ceiling_touches: number;
  ncd_1y_aaa: string;
  omo_net_5d: string;
  cn_us_spread_pct: string;
  usdcnh: string;
  cnh_hibor_1w: string;
  fx_regime_shift: boolean;
}

export interface MacroPlainPoint {
  title: string;
  text: string;
}

export interface TapeLatest {
  trade_date: string;
  n_total: number;
  n_up: number;
  n_down: number;
  n_flat: number;
  total_amount_yi: number;
  amount_d1_pct: string;
  breadth_val: number | null;
  breadth_pct: string;
  breadth_d1_txt: string;
  spread_val: number | null;
  spread_pct: string;
  spread_d1_txt: string;
  spread_positive: boolean;
  spread_plain: string;
  trin_val: number | null;
  trin: string;
  trin_plain: string;
  vol_ratio_5d: string;
  vol_ratio_20d: string;
  vol_ratio_60d: string;
  vol_compare_text: string;
  regime_plain: string;
  quadrant: string;
  tape_sentence: string;
}

export interface IfContractRow {
  trade_date: string;
  thscode: string;
  contract_role: string;
  role_cn: string;
  spot_close: number | null;
  futures_close: number | null;
  dte_calendar_days: number | null;
  raw_discount_rate: number | null;
  raw_discount_txt: string;
  annualized_discount_rate: number | null;
  annualized_txt: string;
  is_dividend_season: boolean;
  is_near_expiry: boolean;
}

export interface PcrLatest {
  trade_date: string;
  coverage_pct: string;
  coverage_ok: boolean;
  contracts_txt: string;
  volume_pcr: number | null;
  volume_pcr_ma5: number | null;
  oi_pcr: number | null;
  oi_pcr_ma5: number | null;
  is_expiry_week: boolean;
}

export interface OverviewPayload {
  version: string;
  generated_at: string;
  report_date: string;
  is_historical?: boolean;
  compliance: {
    source: string;
    principle: string;
    disclaimer: string;
  };
  plain_summary: PlainSummary;
  benchmark_strip: BenchmarkCard[];
  insights: InsightItem[];
  checkup: {
    consensus_label: string;
    consensus_badge_class: string;
    valid_count: number;
    counts: { high: number; neutral: number; low: number; na: number };
    date_span_note: string;
    items: CheckupItemPlain[];
    proximity: {
      headline: string;
      rows: TriggerProximityRow[];
    };
  };
  macro_summary: {
    latest: L1Data | null;
    points: MacroPlainPoint[];
  };
  tape_summary: {
    sh_sz: TapeLatest | null;
    all_a: TapeLatest | null;
    pcr: { variety_code: string; title: string; group_tag: string; latest: PcrLatest | null }[];
    futures_if: IfContractRow[];
  };
  audit: {
    memo: AuditMemo;
    history: AuditHistoryRow[];
  };
  health: HealthView | null;
}

export interface ValuationChartsPayload {
  report_date: string;
  is_historical?: boolean;
  range: string;
  valuation_dispersion: {
    as_of_date: string | null;
    items: {
      label: string;
      value_text: string;
      pct_10y: number | null;
      pct_5y: number | null;
    }[];
  };
  erp: {
    dates: string[];
    erp_pct: (number | null)[];
    mean_pct: (number | null)[];
    upper_band: (number | null)[];
    lower_band: (number | null)[];
    earnings_yield_pct: (number | null)[];
    cn_10y_cgb_pct: (number | null)[];
    ey_contrib: (number | null)[];
    bond_contrib: (number | null)[];
    latest: {
      as_of_date: string | null;
      erp_pct: string;
      mean_pct?: string;
      dev_pct?: string;
      ey_pct: string;
      cgb_pct: string;
      ey_contrib: string;
      bond_contrib: string;
      dominant_driver: string;
      rating: string;
    } | null;
  };
  etf_flow: {
    dates: string[];
    rate_5d: (number | null)[];
    rate_20d: (number | null)[];
    rate_20d_cum?: (number | null)[];
    upper_band: (number | null)[];
    lower_band: (number | null)[];
    latest: {
      trade_date: string | null;
      active_etf_count: number;
      pool_size: number;
      rate_5d_smooth: number | null;
      rate_20d_smooth: number | null;
      smooth_window: number;
      band_sigma: number;
    } | null;
    families: {
      family: string;
      label: string;
      etf_count: number;
      weight_pct: string;
      rate_5d: number | null;
      rate_20d: number | null;
      rate_5d_txt: string;
      rate_20d_txt: string;
    }[];
  };
  hk_trend: {
    dates: string[];
    hsi_close: (number | null)[];
    hsi_ma60: (number | null)[];
    hsi_ma120: (number | null)[];
    hsi_low60: number | null;
    hstech_close: (number | null)[];
    hstech_ma60: (number | null)[];
    hstech_ma120: (number | null)[];
    hstech_low60: number | null;
    latest: {
      trade_date: string | null;
      hsi_close: number | null;
      hsi_ma60: number | null;
      hsi_structure: string;
      hstech_close: number | null;
      hstech_ma60: number | null;
      hstech_structure: string;
    } | null;
  };
  if_basis: {
    dates: string[];
    near_2: (number | null)[];
    quarter_1: (number | null)[];
    near_1: (number | null)[];
    latest_contracts: IfContractRow[];
  };
  national_team: {
    periods: string[];
    disclosure_deadlines?: (string | null)[];
    total_shares_yi: (number | null)[];
    common_stock_count?: (number | null)[];
    qoq_pct: (number | null)[];
    yoy_4q_pct: (number | null)[];
    latest: {
      report_period: string | null;
      disclosure_deadline: string | null;
      total_shares_yi: string;
      common_shares_qoq_pct: number | null;
      common_shares_4q_pct: number | null;
    } | null;
  };
}

export interface MacroChartsPayload {
  report_date: string;
  is_historical?: boolean;
  range: string;
  summary: {
    latest: L1Data | null;
    points: MacroPlainPoint[];
  };
  corridor: {
    dates: string[];
    dr007: (number | null)[];
    dr007_20d: (number | null)[];
    ncd_1y_aaa: (number | null)[];
    cn_10y_cgb: (number | null)[];
    anchor: (number | null)[];
    floor: (number | null)[];
    ceiling: (number | null)[];
    regimes: string[];
    plain_regimes: string[];
  };
  fx: {
    dates: string[];
    cn_us_spread_pct: (number | null)[];
    usdcnh: (number | null)[];
    cnh_hibor_1w: (number | null)[];
  };
}

export interface TapeChartsPayload {
  report_date: string;
  is_historical?: boolean;
  range: string;
  universe: UniverseKey;
  universe_label: string;
  sample_days: number;
  latest: TapeLatest | null;
  series: {
    dates: string[];
    breadth_pct: (number | null)[];
    spread_pct: (number | null)[];
    trin: (number | null)[];
    total_amount_yi: (number | null)[];
    vol_ratio_5d: (number | null)[];
    vol_ratio_20d: (number | null)[];
    vol_ratio_60d: (number | null)[];
    n_up: (number | null)[];
    n_down: (number | null)[];
    regime_plain: string[];
  };
  quadrant: {
    date: string;
    vol_ratio_20d: number;
    breadth_pct: number;
    amount_yi: number | null;
    is_latest: boolean;
  }[];
  pcr: {
    variety_code: string;
    title: string;
    group_tag: string;
    latest: PcrLatest | null;
    dates: string[];
    volume_pcr: (number | null)[];
    volume_pcr_ma5: (number | null)[];
    oi_pcr: (number | null)[];
    oi_pcr_ma5: (number | null)[];
  }[];
  spread_history: {
    has_data: boolean;
    sample_days: number;
    bin_labels: string[];
    counts: number[];
    stats: { mean: string; p5: string; p50: string; p95: string } | null;
    extreme_neg: {
      trade_date: string;
      spread: string;
      large_up: string;
      large_ret: string;
      small_up: string;
      small_ret: string;
    }[];
    extreme_pos: {
      trade_date: string;
      spread: string;
      large_up: string;
      large_ret: string;
      small_up: string;
      small_ret: string;
    }[];
  };
  research_baselines: {
    has_backtest: boolean;
    current_match_note: string | null;
    l1_l2_rows: {
      cohort_id: string;
      label: string;
      days_ep: string;
      h1_mean: string;
      h1_median: string;
      h1_win: string;
      h1_mdd: string;
      h1_worst_mdd: string;
      h2_mean: string;
      h2_win: string;
      h2_worst_mdd: string;
      is_match: boolean;
    }[];
    l3_rows: {
      cohort_id: string;
      label: string;
      days_ep: string;
      h1_mean: string;
      h1_median: string;
      h1_win: string;
      h2_mean: string;
      h2_win: string;
      is_match: boolean;
    }[];
  };
}

export interface SyncJobStatus {
  running: boolean;
  active_tier: string | null;
  started_at: string | null;
  last_result: {
    run_id?: string;
    tier: string;
    status: string;
    started_at?: string;
    finished_at?: string;
    error?: string;
    audit_alert_required?: boolean;
    audit_alert_message?: string | null;
    steps: { name: string; status: string; elapsed_seconds: number; returncode: number }[];
  } | null;
}

export interface OpsStatusPayload {
  report_date: string;
  is_historical?: boolean;
  generated_at: string;
  health: HealthView | null;
  audit: {
    memo: AuditMemo;
    history: AuditHistoryRow[];
  };
  storage: {
    primary_db: { exists: boolean; size_mb: number; updated_at: string | null };
    serve_db: { exists: boolean; size_mb: number; updated_at: string | null };
    serving_isolated: boolean;
  };
  allow_manual_sync: boolean;
  sync_job: SyncJobStatus;
}
