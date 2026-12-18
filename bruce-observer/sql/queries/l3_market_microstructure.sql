-- L3 十年日频全市场微观结构核心计算 SQL（支持 all_a 与 sh_sz 双口径）
-- 数据底座：只读挂载的 fuyao_raw.v_daily_hfq（严禁使用全空的 v_daily.prev_close）
-- 架构来源：docs/ARCHITECTURE.md 第 7.1 节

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
classified AS (
    SELECT
        trade_date,
        exchange,
        amount,
        CASE
            WHEN ABS(hfq_close - prev_hfq_close) <= 1e-9 * prev_hfq_close THEN 'flat'
            WHEN hfq_close > prev_hfq_close THEN 'up'
            ELSE 'down'
        END AS dir
    FROM base
    WHERE prev_hfq_close IS NOT NULL AND prev_hfq_close > 0
),
universes AS (
    SELECT 'all_a' AS universe, trade_date, amount, dir FROM classified
    UNION ALL
    SELECT 'sh_sz' AS universe, trade_date, amount, dir FROM classified WHERE exchange IN ('SH', 'SZ')
),
daily_agg AS (
    SELECT
        trade_date,
        universe,
        COUNT(*)::INTEGER AS n_total,
        COUNT(*) FILTER (WHERE dir = 'up')::INTEGER AS n_up,
        COUNT(*) FILTER (WHERE dir = 'down')::INTEGER AS n_down,
        COUNT(*) FILTER (WHERE dir = 'flat')::INTEGER AS n_flat,
        SUM(amount) AS total_amount,
        COALESCE(SUM(amount) FILTER (WHERE dir = 'up'), 0.0) AS up_amount,
        COALESCE(SUM(amount) FILTER (WHERE dir = 'down'), 0.0) AS down_amount,
        COALESCE(SUM(amount) FILTER (WHERE dir = 'flat'), 0.0) AS flat_amount
    FROM universes
    GROUP BY trade_date, universe
),
metrics AS (
    SELECT
        trade_date,
        universe,
        n_total,
        n_up,
        n_down,
        n_flat,
        total_amount,
        up_amount,
        down_amount,
        flat_amount,
        n_up::DOUBLE / NULLIF(n_total, 0) AS breadth,
        up_amount / NULLIF(total_amount, 0) AS up_amount_ratio,
        (up_amount / NULLIF(total_amount, 0)) - (n_up::DOUBLE / NULLIF(n_total, 0)) AS amount_price_spread,
        CASE
            WHEN n_down = 0 OR up_amount <= 0 OR down_amount <= 0 THEN NULL
            ELSE (n_up::DOUBLE / n_down::DOUBLE) / (up_amount / down_amount)
        END AS trin,
        CASE
            WHEN n_down = 0 OR up_amount <= 0 OR down_amount <= 0 THEN 'na_zero_denom'
            ELSE 'ok'
        END AS trin_status,
        CASE
            WHEN COUNT(*) OVER (
                PARTITION BY universe ORDER BY trade_date ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING
            ) = 5 THEN
                total_amount / NULLIF(
                    AVG(total_amount) OVER (
                        PARTITION BY universe ORDER BY trade_date ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING
                    ),
                    0
                )
            ELSE NULL
        END AS vol_ratio_5d,
        CASE
            WHEN COUNT(*) OVER (
                PARTITION BY universe ORDER BY trade_date ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING
            ) = 20 THEN
                total_amount / NULLIF(
                    AVG(total_amount) OVER (
                        PARTITION BY universe ORDER BY trade_date ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING
                    ),
                    0
                )
            ELSE NULL
        END AS vol_ratio_20d,
        CASE
            WHEN COUNT(*) OVER (
                PARTITION BY universe ORDER BY trade_date ROWS BETWEEN 60 PRECEDING AND 1 PRECEDING
            ) = 60 THEN
                total_amount / NULLIF(
                    AVG(total_amount) OVER (
                        PARTITION BY universe ORDER BY trade_date ROWS BETWEEN 60 PRECEDING AND 1 PRECEDING
                    ),
                    0
                )
            ELSE NULL
        END AS vol_ratio_60d
    FROM daily_agg
)
SELECT
    trade_date,
    universe,
    n_total,
    n_up,
    n_down,
    n_flat,
    total_amount,
    up_amount,
    down_amount,
    flat_amount,
    breadth,
    up_amount_ratio,
    amount_price_spread,
    trin,
    trin_status,
    vol_ratio_5d,
    vol_ratio_20d,
    vol_ratio_60d,
    -- 合并广度/额价差/TRIN 为单一独立维度标签（严禁重复计为 3 维）
    CASE
        WHEN breadth IS NULL OR amount_price_spread IS NULL THEN '数据不足'
        WHEN breadth > 0.80 THEN
            CASE
                WHEN amount_price_spread > 0.05 THEN '普涨·大票领涨吸金'
                WHEN amount_price_spread < -0.05 THEN '普涨·中小票占优'
                ELSE '普涨·均衡参与'
            END
        WHEN breadth < 0.20 THEN
            CASE
                WHEN amount_price_spread > 0.05 THEN '普跌·权重局部护盘'
                WHEN amount_price_spread < -0.05 THEN '普跌·大票领跌失血'
                ELSE '普跌·均衡走弱'
            END
        ELSE
            CASE
                WHEN amount_price_spread >= 0.10 THEN '分化·显著假红（大票吸金）'
                WHEN amount_price_spread >= 0.05 THEN '分化·上涨侧偏大票'
                WHEN amount_price_spread <= -0.10 THEN '分化·大票显著失血（小票偏强）'
                WHEN amount_price_spread <= -0.05 THEN '分化·下跌侧占额偏高'
                ELSE '分化·额价均衡'
            END
    END AS breadth_spread_trin_regime
FROM metrics
ORDER BY universe, trade_date;
