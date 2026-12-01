-- Headline measures for the filtered stays. Same names as outcomes.metrics.kpis.
-- 30-day complication readmission (correction 2): day 30 counts, day 31 doesn't.
SELECT
    COUNT(*)                                                    AS stays,
    COALESCE(SUM(complication), 0)                              AS complications,
    1.0 * SUM(complication) / NULLIF(COUNT(*), 0)               AS complication_rate,
    COALESCE(SUM(readmit_days <= 30), 0)                        AS readmit30,
    1.0 * SUM(readmit_days <= 30) / NULLIF(COUNT(*), 0)         AS readmit30_rate,
    COALESCE(SUM(death), 0)                                     AS deaths,
    1.0 * SUM(death) / NULLIF(COUNT(*), 0)                      AS mortality_rate,
    AVG(los_days)                                               AS avg_los,
    AVG(age)                                                    AS avg_age
FROM filtered;
