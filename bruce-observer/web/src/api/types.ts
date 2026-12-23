export type TabId = "overview" | "valuation" | "macro" | "tape" | "sector_radar" | "ops";
export type SyncTierKey = "all" | "daily" | "sector_evening" | "sector_preopen" | "weekly" | "biweekly";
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
  semantic_label?: string;
  semantic_badge_class?: string;
  compact_reading?: string;
  summary: string;
  phase_pending: boolean;
  closeness?: "near" | "mid" | "far" | "na" | string;
  closeness_pct?: number;
  proximity_note?: string;
  threshold_note?: string;
  jump_tab?: TabId;
  jump_anchor?: string;
}

export interface BriefingLayerItem {
  step: string;
  horizon: string;
  status: string;
  tone: string;
  implication: string;
  jump_tab: TabId;
  jump_anchor: string;
}

export interface BriefingHistoryAnchor {
  available: boolean;
  cohort_label: string;
  win_rate_3m: string;
  mean_ret_3m: string;
  median_ret_3m: string;
  mean_mdd_3m: string;
  sample_note: string;
  contrast_note: string;
  jump_tab: TabId;
  jump_anchor: string;
}

export interface BriefingDeltaEvent {
  kind: string;
  tone: string;
  title: string;
  detail: string;
  jump_tab: TabId;
  jump_anchor: string;
  jump_label: string;
}

export interface BriefingWatchTrigger {
  badge: string;
  tone: string;
  condition: string;
  outcome: string;
  jump_tab: TabId;
  jump_anchor: string;
}

export interface BriefingScenarioCard {
  id: string;
  icon: "compass" | "repeat" | "shield" | "wallet" | string;
  role_title: string;
  horizon_pill: string;
  stance_label: string;
  stance_badge_class: string;
  summary: string;
  checklist: { label: string; text: string }[];
  jump_tab: TabId;
  jump_anchor: string;
  jump_label: string;
}

export interface InvestorBriefing {
  phase_code: string;
  phase_tag: string;
  phase_badge_class: string;
  headline: string;
  one_liner: string;
  layers: BriefingLayerItem[];
  history_anchor: BriefingHistoryAnchor;
  delta_events: BriefingDeltaEvent[];
  watch_triggers: BriefingWatchTrigger[];
  scenario_cards: BriefingScenarioCard[];
  counts_plain: string;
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
  briefing?: InvestorBriefing;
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

export interface ChartMilestone {
  date: string;
  orig_date: string;
  label: string;
}

export type EtfReportSortKey = "flow_5d" | "flow_1d" | "flow_20d" | "rate_5d" | "rate_20d" | "aum";

export interface EtfReportMember {
  rank: number | null;
  thscode: string;
  name: string;
  family: string;
  family_label: string;
  weight: number;
  weight_pct: number;
  as_of_date: string | null;
  is_stale: boolean;
  stale_days: number | null;
  latest_price: number | null;
  price_source: string;
  shares_yi: number | null;
  aum_yi: number | null;
  flow_1d_yi: number | null;
  shares_1d_yi: number | null;
  rate_1d_pct: number | null;
  flow_5d_yi: number | null;
  shares_5d_yi: number | null;
  rate_5d_pct: number | null;
  flow_20d_yi: number | null;
  shares_20d_yi: number | null;
  rate_20d_pct: number | null;
  single_day_spike: boolean;
  notes: string[];
}

export interface EtfReportFamilySummary {
  family: string;
  label: string;
  etf_count: number;
  aum_yi: number | null;
  flow_1d_yi: number | null;
  flow_5d_yi: number | null;
  flow_20d_yi: number | null;
  rate_5d_pct: number | null;
  rate_20d_pct: number | null;
}

export interface EtfFlowMemberReport {
  as_of_date: string | null;
  report_date: string | null;
  sort_by: EtfReportSortKey;
  sort_label: string;
  has_price_data: boolean;
  windows: {
    d1: string | null;
    d5: string | null;
    d20: string | null;
  };
  totals: {
    as_of_date: string | null;
    pool_size: number;
    fresh_count: number;
    stale_count: number;
    price_coverage_count: number;
    total_aum_yi: number | null;
    flow_1d_yi: number | null;
    flow_5d_yi: number | null;
    flow_20d_yi: number | null;
    inflow_count_1d: number;
    outflow_count_1d: number;
    inflow_count_5d: number;
    outflow_count_5d: number;
    inflow_count_20d: number;
    outflow_count_20d: number;
  };
  families: EtfReportFamilySummary[];
  members: EtfReportMember[];
  highlights: string[];
  sources: {
    shares: string;
    prices: string;
  };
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
    hs300_close?: (number | null)[];
    milestones?: ChartMilestone[];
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
    hs300_close?: (number | null)[];
    milestones?: ChartMilestone[];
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
    member_report?: EtfFlowMemberReport;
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
    hs300_close?: (number | null)[];
    milestones?: ChartMilestone[];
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
      total_stock_count?: number | null;
      coverage_drop_warning?: boolean;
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
    hs300_close?: (number | null)[];
    milestones?: ChartMilestone[];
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
    hs300_close?: (number | null)[];
    milestones?: ChartMilestone[];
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
  trigger_source?: "manual" | "auto" | string | null;
  started_at: string | null;
  last_result: {
    run_id?: string;
    tier: string;
    trigger_source?: "manual" | "auto" | string | null;
    status: string;
    started_at?: string;
    finished_at?: string;
    error?: string;
    audit_alert_required?: boolean;
    audit_alert_message?: string | null;
    steps: { name: string; status: string; elapsed_seconds: number; returncode: number }[];
  } | null;
}

export interface AutoSchedulerJob {
  tier: string;
  label: string;
  schedule_text: string;
  next_run_at: string;
  last_triggered_at: string | null;
}

export interface AutoSchedulerStatus {
  enabled: boolean;
  running: boolean;
  mode: "embedded_server" | "external_cron" | "disabled" | string;
  timezone: string;
  pending_tiers: string[];
  next_run: {
    tier: string;
    label: string;
    schedule_text: string;
    scheduled_at: string;
  } | null;
  jobs: AutoSchedulerJob[];
}

export interface SyncStatusPayload {
  allow_manual_sync: boolean;
  sync_job: SyncJobStatus;
  scheduler: AutoSchedulerStatus;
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
  scheduler?: AutoSchedulerStatus;
}

export interface SectorRadarEtfRow {
  thscode: string;
  name: string;
  sector_group: "tech" | "growth" | "fin_cyc" | string;
  sector_group_label: string;
  close: number | null;
  ret_1d: number | null;
  oc_ret: number | null;
  vol20: number | null;
  vr20: number | null;
  vr20_z: number | null;
  top10_wt: number | null;
  top2_wret: number | null;
  top2_oc: number | null;
  top10_fall50_cnt: number | null;
  top10_fall50_wt: number | null;
  f1_crowd: boolean;
  f2_leader: boolean;
  f3_exhaust: boolean;
  f5b_l3_pen: boolean;
  score_t0: number;
  sh_chg_1d: number | null;
  sh_chg_2d: number | null;
  sh_chg_5d: number | null;
  sh_5d_z: number | null;
  prem_pct: number | null;
  prem_chg_1d: number | null;
  c_vol: boolean;
  c_sh_in: boolean;
  c_prem_surge: boolean;
  crowd_no_rz_score: number;
  f4_redeem: boolean;
  top4_rz_z: number | null;
  top4_rz_bal_z: number | null;
  c_rz_bal: boolean;
  f5a_margin: boolean;
  crowd_z: number | null;
  score_preopen: number;
  stage: string;
  data_completeness: string;
  alert_level: string;
  alert_label: string;
  alert_badge_class: string;
  rationale: string;
}

export interface SectorDeclinerTop50Row {
  rank: number;
  thscode: string;
  stock_name: string;
  ret_1d: number | null;
  oc_ret: number | null;
  amount_yi: number | null;
  hit_etfs: { thscode: string; name: string }[];
}

export interface SectorRadarPayload {
  has_data: boolean;
  report_date: string | null;
  is_historical?: boolean;
  stage: string;
  stage_label: string;
  data_completeness: string;
  completeness_label: string;
  macro_gate: {
    mode: string;
    label: string;
    badge_class: string;
    l1_regime: string | null;
    hs300_pe_pct_5y: number | null;
    hs300_regime: string | null;
    hsi_structure: string | null;
    plain_note: string;
  };
  summary_counts: {
    red_blackswan: number;
    red_crowd: number;
    orange_crowd: number;
    yellow: number;
    pullback_release: number;
    low_crowd_uptrend: number;
    green: number;
    total: number;
  };
  etfs: SectorRadarEtfRow[];
  decliner_top50: SectorDeclinerTop50Row[];
  compliance: {
    source: string;
    principle: string;
    disclaimer: string;
  };
}

export interface SectorRadarHoldingRow {
  stock_code: string;
  stock_name: string;
  rank: number;
  report_end: string;
  effective_date: string;
  hold_ratio: number;
  drifted_weight: number;
  ret_1d: number | null;
  oc_ret: number | null;
  amount_yi: number | null;
  rz_bal_z: number | null;
  in_fall50: boolean;
}

export interface SectorRadarDetailPayload {
  found: boolean;
  thscode: string;
  name: string;
  sector_group: string;
  sector_group_label: string;
  report_date: string | null;
  alert_level: string;
  alert_label: string;
  rationale: string;
  history: {
    dates: (string | null)[];
    close: (number | null)[];
    ret_1d: (number | null)[];
    vr20: (number | null)[];
    sh_chg_5d: (number | null)[];
    top4_rz_bal_z: (number | null)[];
    crowd_z: (number | null)[];
    crowd_no_rz_score: number[];
    alert_level: string[];
    alert_label: string[];
  };
  holdings: SectorRadarHoldingRow[];
}
