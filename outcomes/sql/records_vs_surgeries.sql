-- Correction 1, side by side: the complication rate counted the original way (per record) and
-- the right way (per surgery). Extra complication records add to the top and the bottom of the
-- per-record fraction, which overstates the rate. All records, no filters.
SELECT
    (SELECT COUNT(*) FROM records)                                       AS records,
    (SELECT SUM(had_complication) FROM records)                          AS complication_records,
    (SELECT 1.0 * SUM(had_complication) / COUNT(*) FROM records)        AS per_record_rate,
    (SELECT COUNT(*) FROM stays)                                         AS surgeries,
    (SELECT SUM(complication_all) FROM stays)                            AS complications,
    (SELECT 1.0 * SUM(complication_all) / COUNT(*) FROM stays)          AS per_surgery_rate;
