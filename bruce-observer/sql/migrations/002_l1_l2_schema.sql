-- Phase 2: L1 环境层、L2 结构层原始表、派生表、禁打分体检表与四句话自动失效审计表 DDL
-- 架构来源：docs/ARCHITECTURE.md 第 5.3 节

-- 1. 央行政策利率锚与临时正逆回购走廊版本表（防跨年拿错基准）
CREATE TABLE IF NOT EXISTS ref_policy_rate_anchors (
    effective_date DATE PRIMARY KEY,
    omo_7d_rate DOUBLE NOT NULL,         -- 主要政策利率：7天逆回购利率（%）
    corridor_floor_bp DOUBLE,            -- 2024-07 起为 -20bp（临时正回购）
    corridor_ceiling_bp DOUBLE,          -- 2024-07 起为 +50bp（临时逆回购）
    corridor_floor_rate DOUBLE,          -- omo_7d_rate + floor_bp / 100
    corridor_ceiling_rate DOUBLE,        -- omo_7d_rate + ceiling_bp / 100
    anchor_regime VARCHAR NOT NULL,      -- mlf_dual | omo_7d_corridor
    note VARCHAR
);

-- 2. 统一宏观与结构层时间序列原始表（EAV + 严格溯源）
CREATE TABLE IF NOT EXISTS raw_macro_series (
    series_id VARCHAR NOT NULL,          -- 如 cn_10y_cgb, us_10y_ust, dr007, ncd_1y_aaa,
                                         -- omo_net_injection, usdcnh, cnh_hibor_on, cnh_hibor_1w,
                                         -- hs300_pe_ttm, full_a_pe_equal, full_a_pe_cap,
                                         -- full_a_total_mktcap_yi, cn_gdp_ttm_yi, hsi_close, hstech_close
    obs_date DATE NOT NULL,
    value DOUBLE,
    unit VARCHAR NOT NULL,               -- pct | bp | ratio | cny_yi | points | multiple
    source VARCHAR NOT NULL,
    published_at TIMESTAMP,              -- 记录真实发布时间，避免回测前视偏差
    ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (series_id, obs_date)
);

-- 3. 国家队季度持仓表（按股数与占总股本比例，严禁按市值或家数判增减）
CREATE TABLE IF NOT EXISTS raw_national_team_holdings (
    report_period DATE NOT NULL,         -- 季度末日期：03-31 / 06-30 / 09-30 / 12-31
    disclosure_deadline DATE NOT NULL,   -- 04-30 / 08-31 / 10-31 / 次年 04-30
    holder_group VARCHAR NOT NULL,       -- huijin | csf (中央汇金 / 中证金融)
    thscode VARCHAR NOT NULL,
    shares_held BIGINT NOT NULL,         -- 持股数量（股）
    pct_total_shares DOUBLE,             -- 占总股本比例（%）
    market_value_cny DOUBLE,             -- 仅作参考，不作增减仓判据
    source VARCHAR NOT NULL,
    ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (report_period, holder_group, thscode)
);

-- 4. 19 只宽基 ETF 池配置与清洗后日频份额表
CREATE TABLE IF NOT EXISTS ref_etf_pool (
    thscode VARCHAR PRIMARY KEY,         -- 如 510300.SH
    name VARCHAR NOT NULL,
    index_family VARCHAR NOT NULL,       -- hs300 | csi500 | csi1000 | sse50 | chinext | star50 | a500
    weight DOUBLE NOT NULL DEFAULT 1.0,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    calibrated_version VARCHAR DEFAULT 'draft_v0'
);

CREATE TABLE IF NOT EXISTS raw_etf_shares_daily (
    thscode VARCHAR NOT NULL,
    trade_date DATE NOT NULL,
    raw_shares DOUBLE,                   -- 交易所公布原始份额（份）
    split_adj_factor DOUBLE DEFAULT 1.0, -- 基于同花顺 fund dividends / 拆分公告构建
    adjusted_shares DOUBLE,              -- 剔除拆分/合并后的可比份额
    nav DOUBLE,
    is_anomaly_flagged BOOLEAN DEFAULT FALSE,
    anomaly_reason VARCHAR,              -- 如 split_event | feeder_conversion
    source VARCHAR NOT NULL,
    ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (thscode, trade_date)
);

-- 5. L1 环境层日/周频派生定性表
CREATE TABLE IF NOT EXISTS calc_l1_environment (
    as_of_date DATE PRIMARY KEY,
    hs300_pe DOUBLE,
    hs300_pe_pct_5y DOUBLE,
    hs300_pe_pct_10y DOUBLE,
    cn_10y_cgb DOUBLE,
    cn_10y_trend_60d VARCHAR,            -- down | flat | up | na
    dr007 DOUBLE,
    dr007_20d_avg DOUBLE,
    omo_7d_anchor DOUBLE,
    dr007_spread_bp DOUBLE,              -- (dr007 - omo_7d_anchor) * 100
    corridor_ceiling_touch_20d INTEGER,  -- 近20日触及/逼近临时逆回购上限天数
    ncd_1y_aaa DOUBLE,
    cn_us_10y_spread_bp DOUBLE,
    usdcnh DOUBLE,
    cnh_hibor_1w DOUBLE,
    fx_regime_shift_flag BOOLEAN,        -- 倒挂加深但汇率走强且 HIBOR 宽松（2025-04+ 范式）
    overall_regime VARCHAR NOT NULL,     -- 偏松 | 紧平衡 | 偏紧 | 数据不足
    rationale VARCHAR NOT NULL,
    calculated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 6. L2 结构层禁打分体检表快照（严禁出现任何 score 字段）
CREATE TABLE IF NOT EXISTS l2_checkup_snapshots (
    snapshot_id VARCHAR PRIMARY KEY,
    checkup_date DATE NOT NULL,
    window_label VARCHAR NOT NULL DEFAULT '2-3个月',
    valid_count INTEGER NOT NULL,        -- 有效项数（0..6）
    high_count INTEGER NOT NULL,
    neutral_count INTEGER NOT NULL,
    low_count INTEGER NOT NULL,
    na_count INTEGER NOT NULL,
    min_item_as_of_date DATE,            -- 6 项中最老数据日期
    max_item_as_of_date DATE,            -- 6 项中最新数据日期
    cross_section_span_days INTEGER,     -- 横截面最大日期跨度（自然日）
    consensus_status VARCHAR NOT NULL,   -- 仅观察(覆盖不足) | 多数一致(偏高) | 多数一致(中性) | 多数一致(偏低) | 分歧
    items_json VARCHAR NOT NULL,         -- 6 项明细 JSON：[{key, role, rating, as_of_date, summary, metric_value, window}]
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 7. L2 四句话标准审计记录与自动失效状态机
CREATE TABLE IF NOT EXISTS l2_audit_records (
    record_id VARCHAR PRIMARY KEY,
    snapshot_id VARCHAR NOT NULL REFERENCES l2_checkup_snapshots(snapshot_id),
    created_date DATE NOT NULL,
    horizon_days_min INTEGER NOT NULL DEFAULT 60,
    horizon_days_max INTEGER NOT NULL DEFAULT 180,
    sentence_1_status VARCHAR NOT NULL,       -- 【状态】
    sentence_2_horizon VARCHAR NOT NULL,      -- 【期限】
    sentence_3_evidence VARCHAR NOT NULL,     -- 【依据】含各项评级与截面日期跨度
    sentence_4_invalidation VARCHAR NOT NULL, -- 【失效条件】结构化触发条件
    lifecycle_state VARCHAR NOT NULL DEFAULT 'active', -- active | invalidated | expired
    invalidated_at TIMESTAMP,
    invalidation_reason VARCHAR,
    superseded_by_record_id VARCHAR
);
