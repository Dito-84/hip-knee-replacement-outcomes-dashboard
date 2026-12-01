-- The cleaned discharge file, one row per complication record, as outcomes.load.load() returns it.
-- Dates are ISO text (YYYY-MM-DD); Yes/No fields are 0/1. The CHECKs reject anything else, so a
-- query can never quietly read a malformed value. Dates are checked with IS, not =: date() returns
-- NULL for text that isn't an ISO date, and a CHECK that comes out NULL passes.

CREATE TABLE records (
    hospital                TEXT,
    beneficiary_dob         TEXT CHECK (date(beneficiary_dob) IS beneficiary_dob),
    admission_date          TEXT NOT NULL CHECK (date(admission_date) IS admission_date),
    discharge_date          TEXT NOT NULL CHECK (date(discharge_date) IS discharge_date),
    additional_record       INTEGER NOT NULL CHECK (additional_record IN (0, 1)),
    covid_excluded          INTEGER NOT NULL CHECK (covid_excluded IN (0, 1)),
    n_tka                   INTEGER NOT NULL CHECK (n_tka BETWEEN 0 AND 2),
    n_tha                   INTEGER NOT NULL CHECK (n_tha BETWEEN 0 AND 2),
    had_complication        INTEGER NOT NULL CHECK (had_complication IN (0, 1)),
    excluded                INTEGER NOT NULL CHECK (excluded IN (0, 1)),
    complication            TEXT,
    during_index_stay       INTEGER NOT NULL CHECK (during_index_stay IN (0, 1)),
    complication_admit_date TEXT CHECK (date(complication_admit_date) IS complication_admit_date),
    death_date              TEXT CHECK (date(death_date) IS death_date)
);
