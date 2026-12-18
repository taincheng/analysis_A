-- L89 额价差假说十年实证校验：按日拆分成交额前 10%（大盘高成交）vs 后 70%（中小盘低成交）
-- 参数占位符：$1 = universe ('sh_sz' 或 'all_a')
-- 架构来源：docs/ARCHITECTURE.md 第 7.3 节

WITH base AS (
    SELECT
        thscode,
        split_part(thscode, '.', 2) AS exchange,
        date AS trade_date,
        close AS hfq_close,
        LAG(close) OVER (PARTITION BY thscode ORDER BY date) AS prev_hfq_close,
        volume,
        amount
    FROM fuyao_raw.v_daily_hfq
    WHERE volume > 0 AND amount > 0
),
filtered AS (
    SELECT
        trade_date,
        thscode,
        amount,
        (hfq_close - prev_hfq_close) / prev_hfq_close AS pct_ret,
        CASE
            WHEN ABS(hfq_close - prev_hfq_close) <= 1e-9 * prev_hfq_close THEN 'flat'
            WHEN hfq_close > prev_hfq_close THEN 'up'
            ELSE 'down'
        END AS dir
    FROM base
    WHERE prev_hfq_close IS NOT NULL
      AND prev_hfq_close > 0
      AND ($1 = 'all_a' OR exchange IN ('SH', 'SZ'))
),
ranked AS (
    SELECT
        trade_date,
        amount,
        pct_ret,
        dir,
        ROW_NUMBER() OVER (PARTITION BY trade_date ORDER BY amount DESC, thscode ASC) AS amt_rank,
        COUNT(*) OVER (PARTITION BY trade_date) AS n_day,
        SUM(amount) OVER (PARTITION BY trade_date) AS day_total_amount
    FROM filtered
),
segmented AS (
    SELECT
        trade_date,
        COUNT(*) FILTER (WHERE amt_rank <= CEIL(n_day * 0.10))::INTEGER AS large_n,
        COUNT(*) FILTER (WHERE amt_rank <= CEIL(n_day * 0.10) AND dir = 'up')::DOUBLE
            / NULLIF(COUNT(*) FILTER (WHERE amt_rank <= CEIL(n_day * 0.10)), 0) AS large_up_ratio,
        AVG(pct_ret) FILTER (WHERE amt_rank <= CEIL(n_day * 0.10)) AS large_avg_ret,
        COALESCE(SUM(amount) FILTER (WHERE amt_rank <= CEIL(n_day * 0.10)), 0.0)
            / NULLIF(MAX(day_total_amount), 0) AS large_amt_share,
        AVG(amount) FILTER (WHERE dir = 'up') AS avg_up_amount,
        AVG(amount) FILTER (WHERE dir = 'down') AS avg_down_amount,
        COUNT(*) FILTER (WHERE amt_rank > FLOOR(n_day * 0.30))::INTEGER AS small_n,
        COUNT(*) FILTER (WHERE amt_rank > FLOOR(n_day * 0.30) AND dir = 'up')::DOUBLE
            / NULLIF(COUNT(*) FILTER (WHERE amt_rank > FLOOR(n_day * 0.30)), 0) AS small_up_ratio,
        AVG(pct_ret) FILTER (WHERE amt_rank > FLOOR(n_day * 0.30)) AS small_avg_ret,
        COALESCE(SUM(amount) FILTER (WHERE amt_rank > FLOOR(n_day * 0.30)), 0.0)
            / NULLIF(MAX(day_total_amount), 0) AS small_amt_share
    FROM ranked
    GROUP BY trade_date
)
SELECT
    c.trade_date,
    c.universe,
    c.n_total,
    c.n_up,
    c.n_down,
    c.n_flat,
    c.total_amount,
    c.breadth,
    c.up_amount_ratio,
    c.amount_price_spread,
    c.trin,
    c.trin_status,
    c.vol_ratio_20d,
    c.breadth_spread_trin_regime,
    -- 剔除平盘后的纯二元额价差（严格验证 (spread_ex_flat > 0) <=> (trin < 1)）
    CASE
        WHEN (c.n_up + c.n_down) = 0 OR (c.up_amount + c.down_amount) <= 0 THEN NULL
        ELSE (c.up_amount / (c.up_amount + c.down_amount))
           - (c.n_up::DOUBLE / (c.n_up + c.n_down)::DOUBLE)
    END AS spread_ex_flat,
    s.large_n,
    s.large_up_ratio,
    s.large_avg_ret,
    s.large_amt_share,
    s.small_n,
    s.small_up_ratio,
    s.small_avg_ret,
    s.small_amt_share,
    s.avg_up_amount,
    s.avg_down_amount
FROM calc_l3_market_daily c
INNER JOIN segmented s ON c.trade_date = s.trade_date
WHERE c.universe = $1
ORDER BY c.trade_date;
