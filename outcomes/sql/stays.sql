-- Correction 1 in SQL: rates are per surgery, not per record.
-- A patient with two complications has two records. These views collapse the records to one row
-- per index stay, keyed the same way as outcomes.metrics.build_stays (the file has no patient ID):
-- hospital, birth date, admission date and discharge date.

-- One row per counted complication record, with days from discharge to its readmission.
CREATE VIEW complications AS
SELECT
    hospital, beneficiary_dob, admission_date, discharge_date,
    complication,
    during_index_stay,
    covid_excluded,
    CASE
        WHEN during_index_stay = 1 THEN NULL
        -- A readmission dated before discharge is a data error, not day 0 or earlier: never counted.
        WHEN julianday(complication_admit_date) < julianday(discharge_date) THEN NULL
        ELSE CAST(julianday(complication_admit_date) - julianday(discharge_date) AS INTEGER)
    END AS readmit_days
FROM records
WHERE had_complication = 1
  AND complication IS NOT NULL
  AND complication <> '';

-- One row per index stay, with outcome flags for both populations:
--   _all       every complication record
--   _adjusted  ignoring complications flagged as excluded due to COVID-19
CREATE VIEW stays AS
WITH stay AS (
    SELECT
        hospital, beneficiary_dob, admission_date, discharge_date,
        MAX(n_tha) > 0 AS has_tha,
        MAX(n_tka) > 0 AS has_tka,
        MAX(excluded)  AS excluded
    FROM records
    GROUP BY hospital, beneficiary_dob, admission_date, discharge_date
),
outcome AS (
    SELECT
        hospital, beneficiary_dob, admission_date, discharge_date,
        1                                                              AS complication_all,
        MAX(covid_excluded = 0)                                        AS complication_adjusted,
        MAX(complication = 'Death')                                    AS death_all,
        MAX(complication = 'Death' AND covid_excluded = 0)             AS death_adjusted,
        MIN(readmit_days)                                              AS readmit_days_all,
        MIN(CASE WHEN covid_excluded = 0 THEN readmit_days END)        AS readmit_days_adjusted
    FROM complications
    GROUP BY hospital, beneficiary_dob, admission_date, discharge_date
)
SELECT
    s.hospital, s.beneficiary_dob, s.admission_date, s.discharge_date,
    s.has_tha, s.has_tka, s.excluded,
    CAST(strftime('%Y', s.admission_date) AS INTEGER)                  AS year,
    CAST(julianday(s.discharge_date) - julianday(s.admission_date) AS INTEGER) AS los_days,
    -- Age at admission (correction 5), less one if the birthday hasn't come yet that year
    CAST(strftime('%Y', s.admission_date) AS INTEGER) - CAST(strftime('%Y', s.beneficiary_dob) AS INTEGER)
        - (strftime('%m-%d', s.admission_date) < strftime('%m-%d', s.beneficiary_dob)) AS age,
    COALESCE(o.complication_all, 0)      AS complication_all,
    COALESCE(o.complication_adjusted, 0) AS complication_adjusted,
    COALESCE(o.death_all, 0)             AS death_all,
    COALESCE(o.death_adjusted, 0)        AS death_adjusted,
    o.readmit_days_all,
    o.readmit_days_adjusted
FROM stay AS s
-- IS, not =, so a stay with a missing birth date still finds its outcomes (NULL = NULL is never true)
LEFT JOIN outcome AS o
    ON  o.hospital IS s.hospital
    AND o.beneficiary_dob IS s.beneficiary_dob
    AND o.admission_date = s.admission_date
    AND o.discharge_date = s.discharge_date;
