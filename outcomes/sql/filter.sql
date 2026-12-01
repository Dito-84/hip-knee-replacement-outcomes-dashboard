-- The stays for one combination of dashboard filters, with the outcome columns for the chosen
-- population. Numerator and denominator of every rate come from this one table (corrections 3 and 4):
-- the exclusion-adjusted view drops excluded stays from both.
CREATE TEMP TABLE filtered AS
SELECT
    hospital, beneficiary_dob, admission_date, discharge_date,
    has_tha, has_tka, year, los_days, age,
    CASE WHEN :population = 'adjusted' THEN complication_adjusted ELSE complication_all END AS complication,
    CASE WHEN :population = 'adjusted' THEN death_adjusted ELSE death_all END               AS death,
    CASE WHEN :population = 'adjusted' THEN readmit_days_adjusted ELSE readmit_days_all END AS readmit_days
FROM stays
WHERE (:hospital = 'All' OR hospital = :hospital)
  AND (:procedure = 'All' OR (:procedure = 'THA' AND has_tha) OR (:procedure = 'TKA' AND has_tka))
  AND (:population = 'all' OR excluded = 0);
