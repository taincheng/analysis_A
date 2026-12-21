-- Phase 2 Slice 2.3: L2 结构层三锚 + 其余两验证派生表 DDL（严禁任何打分 score 字段）
-- 说明：验证一（IF 年化基差率）已在 001_init_core.sql 的 calc_l2_if_basis_daily 落库，
-- 本迁移补齐锚一（估值位置）、锚二（双因子 ERP）、锚三（国家队股数趋势）、验证二（ETF 清洗份额速率）、验证三（港股中期趋势）。

-- 1. 【锚一】全市场估值位置（总市值/TTM GDP + 全 A 等权/中位 PE 5Y/10Y 分位）
CREATE TABLE IF NOT EXISTS calc_l2_valuation_position (
    as_of_date DATE PRIMARY KEY,
    full_a_total_mktcap_yi DOUBLE,
    cn_gdp_ttm_yi DOUBLE,
    gdp_obs_date DATE,                   -- 严格按 published_at <= as_of_date 对齐的 GDP 季末日
    mktcap_to_gdp DOUBLE,                -- full_a_total_mktcap_yi / cn_gdp_ttm_yi
    mktcap_to_gdp_pct_5y DOUBLE,         -- [0.0, 1.0]，混频去偏
    mktcap_to_gdp_pct_10y DOUBLE,        -- [0.0, 1.0]，混频去偏
    full_a_pe_equal DOUBLE,
    full_a_pe_equal_pct_5y DOUBLE,
    full_a_pe_equal_pct_10y DOUBLE,
    full_a_pe_median DOUBLE,
    full_a_pe_median_pct_5y DOUBLE,
    full_a_pe_median_pct_10y DOUBLE,
    rating VARCHAR NOT NULL,             -- 偏高 | 中性 | 偏低 | N/A（严禁打分）
    window_label VARCHAR NOT NULL,
    rationale VARCHAR NOT NULL,
    calculated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 2. 【锚二】股债利差 ERP（含均值±2σ 轨与盈利/利率双因子精确拆解）
CREATE TABLE IF NOT EXISTS calc_l2_erp_daily (
    as_of_date DATE PRIMARY KEY,
    full_a_pe_cap DOUBLE,
    earnings_yield_pct DOUBLE,           -- 100.0 / full_a_pe_cap（%）
    cn_10y_cgb_pct DOUBLE,               -- 中债 10Y 收益率（%）
    erp_pct DOUBLE,                      -- earnings_yield_pct - cn_10y_cgb_pct（百分点）
    rolling_window_years INTEGER NOT NULL,
    erp_mean_pct DOUBLE,
    erp_std_pct DOUBLE,
    erp_upper_2sigma_pct DOUBLE,         -- mean + 2σ（上穿判 偏低：股票便宜）
    erp_lower_2sigma_pct DOUBLE,         -- mean - 2σ（下穿判 偏高：股票偏贵）
    erp_zscore DOUBLE,
    ey_contribution_pp DOUBLE,           -- 分子盈利收益率贡献：EY - mean(EY)
    bond_contribution_pp DOUBLE,         -- 分母国债利率贡献：-(Y10Y - mean(Y10Y))
    dominant_driver VARCHAR NOT NULL,    -- earnings_yield | bond_yield | balanced | na
    band_position VARCHAR NOT NULL,      -- above_upper_2sigma | within_bands | below_lower_2sigma | na
    rating VARCHAR NOT NULL,             -- 偏高 | 中性 | 偏低 | N/A（轨内强制 中性）
    rationale VARCHAR NOT NULL,
    calculated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 3. 【锚三】国家队稳定资金季报持仓趋势（严格按股数与占总股本比例，严禁按市值或家数判增减）
CREATE TABLE IF NOT EXISTS calc_l2_national_team_quarterly (
    report_period DATE PRIMARY KEY,
    disclosure_deadline DATE NOT NULL,
    huijin_shares BIGINT NOT NULL,
    csf_shares BIGINT NOT NULL,
    total_shares BIGINT NOT NULL,
    huijin_stock_count INTEGER NOT NULL,
    csf_stock_count INTEGER NOT NULL,
    total_stock_count INTEGER NOT NULL,
    weighted_pct_total_shares DOUBLE,    -- 按持股股数加权的占总股本比例（%），与股价涨跌无关
    common_stock_count INTEGER,          -- 与上季共现标的数量（防挤出前十大伪减仓）
    common_shares_qoq_pct DOUBLE,        -- 同标的交集持股数量环比（%）
    total_shares_qoq_pct DOUBLE,         -- 全量披露持股数量环比（%）
    common_shares_4q_pct DOUBLE,         -- 同标的交集 4 季滚动股数变动（%）
    consecutive_increase_quarters INTEGER NOT NULL DEFAULT 0,
    consecutive_decrease_quarters INTEGER NOT NULL DEFAULT 0,
    coverage_drop_warning BOOLEAN NOT NULL DEFAULT FALSE,
    rating VARCHAR NOT NULL,             -- 偏高 | 中性 | 偏低 | N/A
    rationale VARCHAR NOT NULL,
    calculated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 4. 【验证二】19 只宽基 ETF 清洗后份额变化速率初版（严禁使用成交量）
CREATE TABLE IF NOT EXISTS calc_l2_etf_flow_daily (
    trade_date DATE PRIMARY KEY,
    active_etf_count INTEGER NOT NULL,
    pool_size INTEGER NOT NULL,
    coverage_ratio DOUBLE NOT NULL,
    anomaly_count INTEGER NOT NULL DEFAULT 0,
    weighted_daily_rate DOUBLE,          -- 加权清洗日份额变化率（剔除拆分与异常跳变）
    rate_5d_smooth DOUBLE,
    rate_20d_smooth DOUBLE,
    rate_mean DOUBLE,
    rate_std DOUBLE,
    upper_band DOUBLE,
    lower_band DOUBLE,
    band_status VARCHAR NOT NULL,        -- above_upper | within_bands | below_lower | insufficient_history
    rating VARCHAR NOT NULL,             -- 偏高 | 中性 | 偏低 | N/A（接近区间≠见底/顶）
    rationale VARCHAR NOT NULL,
    calculated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 5. 【验证三】恒生指数 & 恒生科技中期趋势（只看香港；仅作外部风险偏好验证器而非因果）
CREATE TABLE IF NOT EXISTS calc_l2_hk_trend_daily (
    trade_date DATE PRIMARY KEY,
    hsi_close DOUBLE,
    hsi_ma60 DOUBLE,
    hsi_ma120 DOUBLE,
    hsi_high_60d DOUBLE,
    hsi_low_60d DOUBLE,
    hsi_structure VARCHAR NOT NULL,      -- uptrend | consolidation | downtrend | breakdown | na
    hstech_close DOUBLE,
    hstech_ma60 DOUBLE,
    hstech_ma120 DOUBLE,
    hstech_high_60d DOUBLE,
    hstech_low_60d DOUBLE,
    hstech_structure VARCHAR NOT NULL,   -- uptrend | consolidation | downtrend | breakdown | na
    rating VARCHAR NOT NULL,             -- 偏高 | 中性 | 偏低 | N/A
    rationale VARCHAR NOT NULL,
    calculated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
