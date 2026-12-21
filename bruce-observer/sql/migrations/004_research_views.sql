-- Phase 3 Slice 3.2: 十年多层级无前视偏差研究与回测视图（严格按 published_at / disclosure_deadline 对齐）
-- 架构红线：
-- 1. 国家队季度持仓严格按 `disclosure_deadline <= trade_date` 对齐，杜绝财报前视偏差；
-- 2. 锚一估值位置已在 calc_l2_valuation_position 落库前按 GDP `published_at <= as_of_date` 对齐；
-- 3. 严禁引入任何打分字段，仅保留枚举状态与客观统计切片。

-- 1. 沪深 300 基准指数前瞻 5/10/60/120 交易日简单收益率视图
CREATE OR REPLACE VIEW v_research_benchmark_forward AS
SELECT
    trade_date,
    close AS bench_close,
    LEAD(close, 5) OVER (ORDER BY trade_date) / NULLIF(close, 0) - 1.0 AS fwd_5d_ret,
    LEAD(close, 10) OVER (ORDER BY trade_date) / NULLIF(close, 0) - 1.0 AS fwd_10d_ret,
    LEAD(close, 60) OVER (ORDER BY trade_date) / NULLIF(close, 0) - 1.0 AS fwd_60d_ret,
    LEAD(close, 120) OVER (ORDER BY trade_date) / NULLIF(close, 0) - 1.0 AS fwd_120d_ret
FROM raw_index_daily
WHERE thscode = '000300.SH'
  AND close IS NOT NULL
  AND close > 0;

-- 2. IF 股指期货验证一每日主合约枚举评级视图（与 l2_checkup.py 保持唯一口径）
CREATE OR REPLACE VIEW v_research_if_basis_rating_daily AS
WITH ranked AS (
    SELECT
        trade_date,
        thscode,
        contract_role,
        annualized_discount_rate,
        is_dividend_season,
        ROW_NUMBER() OVER (
            PARTITION BY trade_date
            ORDER BY
                CASE contract_role
                    WHEN 'near_2' THEN 1
                    WHEN 'quarter_1' THEN 2
                    WHEN 'quarter_2' THEN 3
                    ELSE 9
                END,
                dte_calendar_days ASC
        ) AS rn
    FROM calc_l2_if_basis_daily
    WHERE annualized_discount_rate IS NOT NULL
)
SELECT
    trade_date,
    thscode,
    contract_role,
    annualized_discount_rate,
    is_dividend_season,
    CASE
        WHEN is_dividend_season AND annualized_discount_rate >= 0.12 THEN '偏低'
        WHEN (NOT is_dividend_season) AND annualized_discount_rate >= 0.08 THEN '偏低'
        WHEN annualized_discount_rate <= -0.02 THEN '偏高'
        ELSE '中性'
    END AS rating
FROM ranked
WHERE rn = 1;

-- 3. 十年多层级日频点位对齐研究宽表（Point-in-Time ASOF JOIN，零前视偏差）
CREATE OR REPLACE VIEW v_research_multilayer_daily AS
WITH aligned AS (
    SELECT
        b.trade_date,
        b.bench_close,
        b.fwd_5d_ret,
        b.fwd_10d_ret,
        b.fwd_60d_ret,
        b.fwd_120d_ret,
        l1.as_of_date AS l1_as_of_date,
        l1.overall_regime AS l1_regime,
        -- 六项 L2 观察点（仅当数据截点在有效回溯窗口内才视为有效，防止跨越断档无限沿用）
        CASE
            WHEN v.as_of_date IS NOT NULL AND date_diff('day', v.as_of_date, b.trade_date) <= 60
            THEN v.rating ELSE 'N/A'
        END AS l2_anchor1_rating,
        CASE
            WHEN e.as_of_date IS NOT NULL AND date_diff('day', e.as_of_date, b.trade_date) <= 60
            THEN e.rating ELSE 'N/A'
        END AS l2_anchor2_rating,
        -- 严格按法定披露截止日 disclosure_deadline <= trade_date 对齐国家队持仓，杜绝季报前视偏差！
        CASE
            WHEN nt.disclosure_deadline IS NOT NULL AND date_diff('day', nt.report_period, b.trade_date) <= 220
            THEN nt.rating ELSE 'N/A'
        END AS l2_anchor3_rating,
        CASE
            WHEN ifb.trade_date IS NOT NULL AND date_diff('day', ifb.trade_date, b.trade_date) <= 10
            THEN ifb.rating ELSE 'N/A'
        END AS l2_validator1_rating,
        CASE
            WHEN etf.trade_date IS NOT NULL AND date_diff('day', etf.trade_date, b.trade_date) <= 10
            THEN etf.rating ELSE 'N/A'
        END AS l2_validator2_rating,
        CASE
            WHEN hk.trade_date IS NOT NULL AND date_diff('day', hk.trade_date, b.trade_date) <= 10
            THEN hk.rating ELSE 'N/A'
        END AS l2_validator3_rating
    FROM v_research_benchmark_forward b
    ASOF LEFT JOIN calc_l1_environment l1
        ON b.trade_date >= l1.as_of_date
    ASOF LEFT JOIN calc_l2_valuation_position v
        ON b.trade_date >= v.as_of_date
    ASOF LEFT JOIN calc_l2_erp_daily e
        ON b.trade_date >= e.as_of_date
    ASOF LEFT JOIN calc_l2_national_team_quarterly nt
        ON b.trade_date >= nt.disclosure_deadline
    ASOF LEFT JOIN v_research_if_basis_rating_daily ifb
        ON b.trade_date >= ifb.trade_date
    ASOF LEFT JOIN calc_l2_etf_flow_daily etf
        ON b.trade_date >= etf.trade_date
    ASOF LEFT JOIN calc_l2_hk_trend_daily hk
        ON b.trade_date >= hk.trade_date
),
counted AS (
    SELECT
        *,
        (CASE WHEN l2_anchor1_rating <> 'N/A' THEN 1 ELSE 0 END
         + CASE WHEN l2_anchor2_rating <> 'N/A' THEN 1 ELSE 0 END
         + CASE WHEN l2_anchor3_rating <> 'N/A' THEN 1 ELSE 0 END
         + CASE WHEN l2_validator1_rating <> 'N/A' THEN 1 ELSE 0 END
         + CASE WHEN l2_validator2_rating <> 'N/A' THEN 1 ELSE 0 END
         + CASE WHEN l2_validator3_rating <> 'N/A' THEN 1 ELSE 0 END) AS l2_valid_count,
        (CASE WHEN l2_anchor1_rating = '偏高' THEN 1 ELSE 0 END
         + CASE WHEN l2_anchor2_rating = '偏高' THEN 1 ELSE 0 END
         + CASE WHEN l2_anchor3_rating = '偏高' THEN 1 ELSE 0 END
         + CASE WHEN l2_validator1_rating = '偏高' THEN 1 ELSE 0 END
         + CASE WHEN l2_validator2_rating = '偏高' THEN 1 ELSE 0 END
         + CASE WHEN l2_validator3_rating = '偏高' THEN 1 ELSE 0 END) AS l2_high_count,
        (CASE WHEN l2_anchor1_rating = '中性' THEN 1 ELSE 0 END
         + CASE WHEN l2_anchor2_rating = '中性' THEN 1 ELSE 0 END
         + CASE WHEN l2_anchor3_rating = '中性' THEN 1 ELSE 0 END
         + CASE WHEN l2_validator1_rating = '中性' THEN 1 ELSE 0 END
         + CASE WHEN l2_validator2_rating = '中性' THEN 1 ELSE 0 END
         + CASE WHEN l2_validator3_rating = '中性' THEN 1 ELSE 0 END) AS l2_neutral_count,
        (CASE WHEN l2_anchor1_rating = '偏低' THEN 1 ELSE 0 END
         + CASE WHEN l2_anchor2_rating = '偏低' THEN 1 ELSE 0 END
         + CASE WHEN l2_anchor3_rating = '偏低' THEN 1 ELSE 0 END
         + CASE WHEN l2_validator1_rating = '偏低' THEN 1 ELSE 0 END
         + CASE WHEN l2_validator2_rating = '偏低' THEN 1 ELSE 0 END
         + CASE WHEN l2_validator3_rating = '偏低' THEN 1 ELSE 0 END) AS l2_low_count
    FROM aligned
)
SELECT
    *,
    CASE
        WHEN l2_valid_count < 4 THEN '仅观察(覆盖不足)'
        WHEN l2_high_count >= 4 THEN '多数一致(偏高)'
        WHEN l2_neutral_count >= 4 THEN '多数一致(中性)'
        WHEN l2_low_count >= 4 THEN '多数一致(偏低)'
        ELSE '分歧'
    END AS l2_consensus_strict
FROM counted
ORDER BY trade_date ASC;

-- 4. L3 波动层极端假红 5–10 交易日均值回归研究视图（含 L1 相位上下文）
CREATE OR REPLACE VIEW v_research_l3_fake_red_daily AS
SELECT
    m.trade_date,
    m.universe,
    m.breadth,
    m.amount_price_spread,
    m.trin,
    m.vol_ratio_5d,
    m.vol_ratio_20d,
    m.breadth_spread_trin_regime,
    LEAD(m.breadth, 5) OVER (PARTITION BY m.universe ORDER BY m.trade_date) AS fwd_5d_breadth,
    LEAD(m.breadth, 10) OVER (PARTITION BY m.universe ORDER BY m.trade_date) AS fwd_10d_breadth,
    LEAD(m.amount_price_spread, 5) OVER (PARTITION BY m.universe ORDER BY m.trade_date) AS fwd_5d_spread,
    LEAD(m.amount_price_spread, 10) OVER (PARTITION BY m.universe ORDER BY m.trade_date) AS fwd_10d_spread,
    b.bench_close,
    b.fwd_5d_ret,
    b.fwd_10d_ret,
    l1.overall_regime AS l1_regime
FROM calc_l3_market_daily m
LEFT JOIN v_research_benchmark_forward b
    ON m.trade_date = b.trade_date
ASOF LEFT JOIN calc_l1_environment l1
    ON m.trade_date >= l1.as_of_date
ORDER BY m.universe, m.trade_date;
