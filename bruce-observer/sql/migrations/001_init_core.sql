-- Phase 1 核心元数据、期货/期权原始表与 L2/L3 派生表 DDL
-- 架构来源：docs/ARCHITECTURE.md 第 5.2 节

-- 1. 系统迁移与采集批次追踪
CREATE TABLE IF NOT EXISTS _schema_migrations (
    version VARCHAR PRIMARY KEY,
    applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS etl_runs (
    run_id VARCHAR PRIMARY KEY,
    job_name VARCHAR NOT NULL,
    source VARCHAR NOT NULL,
    started_at TIMESTAMP NOT NULL,
    finished_at TIMESTAMP,
    status VARCHAR NOT NULL,             -- running | success | partial | failed
    rows_affected BIGINT DEFAULT 0,
    as_of_date DATE,
    error_message VARCHAR
);

-- 2. 期货合约目录与日频基差原始表（同花顺 REST）
CREATE TABLE IF NOT EXISTS dim_futures_contract (
    thscode VARCHAR PRIMARY KEY,         -- 如 IF2703.CFE
    ticker VARCHAR,
    name VARCHAR,
    exchange_code VARCHAR,
    variety_code VARCHAR NOT NULL,       -- IF / IH / IC / IM / T / TF / TL / TS
    list_date DATE,
    end_date DATE,
    last_trade_date DATE,
    last_delivery_date DATE,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS raw_futures_daily (
    thscode VARCHAR NOT NULL,
    trade_date DATE NOT NULL,
    open DOUBLE,
    high DOUBLE,
    low DOUBLE,
    close DOUBLE,
    settle DOUBLE,
    volume DOUBLE,
    amount DOUBLE,
    open_interest DOUBLE,
    source VARCHAR NOT NULL DEFAULT '同花顺金融数据 API',
    ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (thscode, trade_date)
);

CREATE TABLE IF NOT EXISTS raw_futures_basis (
    thscode VARCHAR NOT NULL,            -- 合约代码或主连代码（如 IFZL.CFE）
    trade_date DATE NOT NULL,
    spot_price DOUBLE,
    converted_spot_price DOUBLE,
    close_price DOUBLE,
    settle_price DOUBLE,
    raw_basis_f_minus_s DOUBLE,          -- 上游原始 close_basis = F - S
    settle_basis_f_minus_s DOUBLE,
    source VARCHAR NOT NULL DEFAULT '同花顺金融数据 API',
    ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (thscode, trade_date)
);

-- 3. 指数日线原始表（如 000300.SH / 000905.SH / 000852.SH，用于基差现货与回测基准）
CREATE TABLE IF NOT EXISTS raw_index_daily (
    thscode VARCHAR NOT NULL,
    trade_date DATE NOT NULL,
    open DOUBLE,
    high DOUBLE,
    low DOUBLE,
    close DOUBLE,
    volume DOUBLE,
    amount DOUBLE,
    source VARCHAR NOT NULL DEFAULT '同花顺金融数据 API',
    ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (thscode, trade_date)
);

-- 4. 期权合约目录与日频量仓表（同花顺 REST）
CREATE TABLE IF NOT EXISTS dim_options_contract (
    thscode VARCHAR PRIMARY KEY,
    ticker VARCHAR,
    name VARCHAR,
    exchange_code VARCHAR,
    variety_code VARCHAR NOT NULL,       -- IO / HO / MO / 510300O / 510500O / 159919O / 159922O
    underlying_group VARCHAR NOT NULL,   -- hs300_idx | hs300_etf | csi500_etf | sse50_etf | csi1000_idx | other
    option_type VARCHAR,                 -- call | put | NULL(待 detail 补全)
    strike_price DOUBLE,
    list_date DATE,
    end_date DATE,
    last_trade_date DATE,
    last_delivery_date DATE,
    parsed_by VARCHAR,                   -- rule | detail_api
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS raw_options_daily (
    thscode VARCHAR NOT NULL,
    trade_date DATE NOT NULL,
    close DOUBLE,
    settle DOUBLE,
    volume DOUBLE,
    amount DOUBLE,
    open_interest DOUBLE,
    source VARCHAR NOT NULL DEFAULT '同花顺金融数据 API',
    ingested_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (thscode, trade_date)
);

-- 5. L3 派生表：全市场微观结构（支持 all_a 与 sh_sz 双口径）
CREATE TABLE IF NOT EXISTS calc_l3_market_daily (
    trade_date DATE NOT NULL,
    universe VARCHAR NOT NULL,           -- all_a | sh_sz
    n_total INTEGER NOT NULL,            -- 有效参与计算家数（剔除停牌与无前收 IPO 首日）
    n_up INTEGER NOT NULL,
    n_down INTEGER NOT NULL,
    n_flat INTEGER NOT NULL,
    total_amount DOUBLE NOT NULL,        -- 元
    up_amount DOUBLE NOT NULL,
    down_amount DOUBLE NOT NULL,
    flat_amount DOUBLE NOT NULL,
    breadth DOUBLE,                      -- N_up / N_total
    up_amount_ratio DOUBLE,              -- V_up / V_total
    amount_price_spread DOUBLE,          -- V_up/V_total - N_up/N_total
    trin DOUBLE,                         -- (N_up/N_down)/(V_up/V_down)，分母为 0 必须为 NULL
    trin_status VARCHAR NOT NULL,        -- ok | na_zero_denom
    vol_ratio_5d DOUBLE,                 -- V_t / Mean(V_{t-5..t-1})
    vol_ratio_20d DOUBLE,                -- V_t / Mean(V_{t-20..t-1})
    vol_ratio_60d DOUBLE,                -- V_t / Mean(V_{t-60..t-1})
    breadth_spread_trin_regime VARCHAR,  -- 合并后的单一独立维度标签（禁止计为 3 维）
    calc_version VARCHAR NOT NULL DEFAULT 'v1',
    calculated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (trade_date, universe)
);

-- 6. L2 验证一派生表：IF 年化基差率（贴水为正）
CREATE TABLE IF NOT EXISTS calc_l2_if_basis_daily (
    trade_date DATE NOT NULL,
    thscode VARCHAR NOT NULL,            -- 具体合约代码（当月/次月/季月）
    contract_role VARCHAR NOT NULL,      -- near_1 | near_2 | quarter_1 | quarter_2 | main_continuous
    spot_close DOUBLE NOT NULL,
    futures_close DOUBLE NOT NULL,
    futures_settle DOUBLE,
    last_trade_date DATE,
    dte_calendar_days INTEGER,           -- 剩余到期自然日 = last_trade_date - trade_date
    raw_discount_rate DOUBLE,            -- (S - F) / S，贴水为正
    annualized_discount_rate DOUBLE,     -- ((S - F) / S) * (365.0 / dte)，dte <= 0 时为 NULL
    is_dividend_season BOOLEAN NOT NULL, -- MONTH(trade_date) IN (5, 6, 7, 8)
    is_near_expiry BOOLEAN NOT NULL,     -- dte_calendar_days <= 5
    data_quality_note VARCHAR,
    calculated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (trade_date, thscode)
);

-- 7. L3 指标五派生表：期权 PCR（品种隔离 + Volume/OI 严格隔离）
CREATE TABLE IF NOT EXISTS calc_l3_options_pcr_daily (
    trade_date DATE NOT NULL,
    variety_code VARCHAR NOT NULL,       -- IO | 510300O | 510500O | 159919O | 159922O | MO | HO
    underlying_group VARCHAR NOT NULL,   -- hs300_idx | hs300_etf | csi500_etf ...
    active_contracts_total INTEGER NOT NULL,
    active_contracts_fetched INTEGER NOT NULL,
    coverage_ratio DOUBLE NOT NULL,      -- fetched / total，低于 0.95 需告警
    call_volume DOUBLE,
    put_volume DOUBLE,
    volume_pcr DOUBLE,                   -- put_volume / call_volume，call_volume<=0 为 NULL
    call_oi DOUBLE,
    put_oi DOUBLE,
    oi_pcr DOUBLE,                       -- put_oi / call_oi，call_oi<=0 为 NULL
    volume_pcr_ma5 DOUBLE,
    oi_pcr_ma5 DOUBLE,
    is_expiry_week BOOLEAN NOT NULL,     -- 距当月主力到期日 <= 5 个自然日
    calculated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (trade_date, variety_code)
);
