-- Phase 5: L3.5 行业 ETF 拥挤度与脆性雷达（sector_radar）独立库表
-- 严格与 L2 宽基 19 ETF 池（ref_etf_pool / raw_etf_shares_daily / raw_etf_prices_daily）物理隔离

CREATE TABLE IF NOT EXISTS ref_sector_etf_pool (
    thscode VARCHAR PRIMARY KEY,
    name VARCHAR NOT NULL,
    sector_group VARCHAR NOT NULL,
    exchange VARCHAR NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    calibrated_version VARCHAR NOT NULL DEFAULT 'v1',
    note VARCHAR
);

CREATE TABLE IF NOT EXISTS raw_sector_etf_prices_daily (
    thscode VARCHAR NOT NULL,
    trade_date DATE NOT NULL,
    open DOUBLE,
    high DOUBLE,
    low DOUBLE,
    close DOUBLE NOT NULL,
    volume DOUBLE,
    turnover DOUBLE,
    adjust_mode VARCHAR NOT NULL DEFAULT 'forward',
    source VARCHAR NOT NULL,
    ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (thscode, trade_date)
);

CREATE TABLE IF NOT EXISTS raw_sector_etf_nav_daily (
    thscode VARCHAR NOT NULL,
    trade_date DATE NOT NULL,
    unit_nav DOUBLE,
    adj_nav DOUBLE,
    source VARCHAR NOT NULL,
    ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (thscode, trade_date)
);

CREATE TABLE IF NOT EXISTS raw_sector_etf_shares_daily (
    thscode VARCHAR NOT NULL,
    trade_date DATE NOT NULL,
    raw_shares DOUBLE NOT NULL,
    implied_split DOUBLE NOT NULL DEFAULT 1.0,
    adj_sh_chg_1d DOUBLE,
    is_anomaly BOOLEAN NOT NULL DEFAULT FALSE,
    source VARCHAR NOT NULL,
    ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (thscode, trade_date)
);

CREATE TABLE IF NOT EXISTS raw_sector_etf_holdings_q (
    etf_code VARCHAR NOT NULL,
    report_end DATE NOT NULL,
    effective_date DATE NOT NULL,
    stock_code VARCHAR NOT NULL,
    stock_name VARCHAR,
    hold_ratio DOUBLE NOT NULL,
    market_value DOUBLE,
    rank INTEGER NOT NULL,
    source VARCHAR NOT NULL,
    ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (etf_code, report_end, stock_code)
);

CREATE TABLE IF NOT EXISTS raw_stock_margin_daily (
    thscode VARCHAR NOT NULL,
    trade_date DATE NOT NULL,
    rzye DOUBLE,
    rzmre DOUBLE,
    rzche DOUBLE,
    source VARCHAR NOT NULL,
    ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (thscode, trade_date)
);

CREATE TABLE IF NOT EXISTS calc_sector_radar_daily (
    trade_date DATE NOT NULL,
    thscode VARCHAR NOT NULL,
    name VARCHAR NOT NULL,
    sector_group VARCHAR NOT NULL,
    -- 宏观门控快照（只读复用 L1/L2，严禁修改原层）
    macro_gate_mode VARCHAR NOT NULL,
    l1_regime VARCHAR,
    hs300_pe_pct_5y DOUBLE,
    hs300_regime VARCHAR,
    hsi_structure VARCHAR,
    -- Stage 1 (16:30 盘后 T0)
    close DOUBLE,
    ret_1d DOUBLE,
    oc_ret DOUBLE,
    vol20 DOUBLE,
    vr20 DOUBLE,
    vr20_z DOUBLE,
    top10_wt DOUBLE,
    top2_wret DOUBLE,
    top2_oc DOUBLE,
    top10_fall50_cnt INTEGER,
    top10_fall50_wt DOUBLE,
    f1_crowd BOOLEAN NOT NULL DEFAULT FALSE,
    f2_leader BOOLEAN NOT NULL DEFAULT FALSE,
    f3_exhaust BOOLEAN NOT NULL DEFAULT FALSE,
    f5b_l3_pen BOOLEAN NOT NULL DEFAULT FALSE,
    score_t0 INTEGER NOT NULL DEFAULT 0,
    -- Stage 2 (21:30 晚间清算)
    sh_chg_1d DOUBLE,
    sh_chg_2d DOUBLE,
    sh_chg_5d DOUBLE,
    sh_5d_z DOUBLE,
    prem_pct DOUBLE,
    prem_chg_1d DOUBLE,
    c_vol BOOLEAN NOT NULL DEFAULT FALSE,
    c_sh_in BOOLEAN NOT NULL DEFAULT FALSE,
    c_prem_surge BOOLEAN NOT NULL DEFAULT FALSE,
    crowd_no_rz_score INTEGER NOT NULL DEFAULT 0,
    f4_redeem BOOLEAN NOT NULL DEFAULT FALSE,
    -- Stage 3 (08:50 盘前终审)
    top4_rz_z DOUBLE,
    top4_rz_bal_z DOUBLE,
    c_rz_bal BOOLEAN NOT NULL DEFAULT FALSE,
    f5a_margin BOOLEAN NOT NULL DEFAULT FALSE,
    crowd_z DOUBLE,
    score_preopen INTEGER NOT NULL DEFAULT 0,
    -- 综合输出与 Fail-Closed 状态
    stage VARCHAR NOT NULL,
    data_completeness VARCHAR NOT NULL,
    alert_level VARCHAR NOT NULL,
    alert_label VARCHAR NOT NULL,
    rationale VARCHAR NOT NULL,
    top_holdings_json VARCHAR,
    calc_version VARCHAR NOT NULL DEFAULT 'v1',
    calculated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (trade_date, thscode)
);

CREATE TABLE IF NOT EXISTS calc_l3_decliner_top50_daily (
    trade_date DATE NOT NULL,
    rank INTEGER NOT NULL,
    thscode VARCHAR NOT NULL,
    stock_name VARCHAR,
    ret_1d DOUBLE,
    oc_ret DOUBLE,
    amount_yi DOUBLE,
    hit_etf_codes_json VARCHAR,
    calculated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (trade_date, rank)
);
