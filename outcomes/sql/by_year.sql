-- Complication rate by admission year, with the change from the year before (LAG).
-- The change is descriptive: the dashboard's confidence bands show which changes could be chance.
WITH yearly AS (
    SELECT
        year,
        COUNT(*)                         AS stays,
        SUM(complication)                AS complications,
        1.0 * SUM(complication) / COUNT(*) AS complication_rate
    FROM filtered
    GROUP BY year
)
SELECT
    year, stays, complications, complication_rate,
    complication_rate - LAG(complication_rate) OVER (ORDER BY year) AS change_from_prior_year
FROM yearly
ORDER BY year;
