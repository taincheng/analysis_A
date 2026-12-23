-- Phase 4: 19 只宽基 ETF 日频行情表（用于固定报表的估算资金净流入/流出金额口径）
-- 数据来源：同花顺金融数据 API (/api/fund/market/historical-batch，前复权日线)

CREATE TABLE IF NOT EXISTS raw_etf_prices_daily (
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
