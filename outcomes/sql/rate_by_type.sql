-- Share of surgeries with at least one complication of each type.
-- COUNT(DISTINCT stay) makes it per surgery: two infection records on one stay count once.
-- Types with no complications in the filtered stays don't appear (outcomes.metrics lists them as 0).
WITH typed AS (
    SELECT DISTINCT
        c.complication,
        c.hospital, c.beneficiary_dob, c.admission_date, c.discharge_date
    FROM complications AS c
    JOIN filtered AS f
        ON  f.hospital IS c.hospital
        AND f.beneficiary_dob IS c.beneficiary_dob
        AND f.admission_date = c.admission_date
        AND f.discharge_date = c.discharge_date
    WHERE :population = 'all' OR c.covid_excluded = 0
)
SELECT
    complication                                            AS type,
    COUNT(*)                                                AS stays,
    1.0 * COUNT(*) / (SELECT COUNT(*) FROM filtered)        AS rate
FROM typed
GROUP BY complication
ORDER BY stays DESC, type;
