-- Volume and observed complication rate by hospital, with each hospital's share of all surgeries
-- and its rank by volume (window functions over the grouped rows).
-- HAVING drops hospitals below :min_stays surgeries. Pass 11 to follow the CMS cell-size rule for
-- public data; that's primary suppression only (see outcomes/suppression.py).
-- Run it with the hospital filter set to 'All'; rates are observed, not risk-standardized.
SELECT
    hospital,
    COUNT(*)                                                AS stays,
    SUM(complication)                                       AS complications,
    1.0 * SUM(complication) / COUNT(*)                      AS complication_rate,
    1.0 * COUNT(*) / SUM(COUNT(*)) OVER ()                  AS share_of_stays,
    RANK() OVER (ORDER BY COUNT(*) DESC)                    AS volume_rank
FROM filtered
GROUP BY hospital
HAVING COUNT(*) >= :min_stays
ORDER BY volume_rank, hospital;
