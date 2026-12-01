"""The headline measures again, in SQL (SQLite, from the standard library).

The SQL lives in outcomes/sql/ as plain .sql files, so it reads and runs like queries an analyst
would hand over. It follows the same rules as outcomes/metrics.py (per surgery, not per record;
numerator and denominator from one filtered set; age at admission; a 30-day complication
readmission window) and tests/test_sql_measures.py checks that both give the same numbers for every
filter combination.

    python -m outcomes.sql_measures                 # synthetic data
    python -m outcomes.sql_measures private/<file>  # a real export: prints aggregates only

The database is in memory only and never written to disk, so record-level data stays in the
process. The printed tables are aggregates. For any file other than the synthetic data, counts of
1 to 10 and every figure computed from one are hidden by default (`--suppress-under`, the CMS
cell-size rule); that's primary suppression only, so review the printout before sharing it.
"""

import argparse
import sqlite3
from pathlib import Path

import pandas as pd

from .load import load

SQL_DIR = Path(__file__).resolve().parent / "sql"
DEFAULT_DATA = Path(__file__).resolve().parent.parent / "data" / "synthetic_discharges.csv"

RECORD_COLUMNS = ["hospital", "beneficiary_dob", "admission_date", "discharge_date", "additional_record",
                  "covid_excluded", "n_tka", "n_tha", "had_complication", "excluded", "complication",
                  "during_index_stay", "complication_admit_date", "death_date"]
DATE_COLUMNS = ["beneficiary_dob", "admission_date", "discharge_date", "complication_admit_date", "death_date"]
FLAG_COLUMNS = ["additional_record", "covid_excluded", "had_complication", "excluded", "during_index_stay"]


def sql(name):
    return (SQL_DIR / f"{name}.sql").read_text()


def _rows(records):
    """Cleaned records as plain Python values: ISO date strings, 0/1 flags, None for blanks."""
    df = records[RECORD_COLUMNS].copy()
    for col in DATE_COLUMNS:
        df[col] = df[col].dt.strftime("%Y-%m-%d")
    for col in FLAG_COLUMNS:
        df[col] = df[col].astype(bool).astype(int)
    df = df.astype(object).where(df.notna(), None)
    return list(df.itertuples(index=False, name=None))


def connect(records):
    """An in-memory database holding `records` (from outcomes.load.load) and the stay views."""
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(sql("schema"))
    placeholders = ", ".join("?" * len(RECORD_COLUMNS))
    con.executemany(f"INSERT INTO records ({', '.join(RECORD_COLUMNS)}) VALUES ({placeholders})",
                    _rows(records))
    con.executescript(sql("stays"))
    return con


def apply_filter(con, hospital="All", procedure="All", population="all"):
    """(Re)build the temp table `filtered` that the measure queries read."""
    if procedure not in ("All", "THA", "TKA"):
        raise ValueError(f"procedure must be All, THA or TKA, not {procedure!r}")
    if population not in ("all", "adjusted"):
        raise ValueError(f"population must be all or adjusted, not {population!r}")
    con.execute("DROP TABLE IF EXISTS temp.filtered")
    con.execute(sql("filter"), {"hospital": hospital, "procedure": procedure, "population": population})


def query(con, name, **params):
    """Run outcomes/sql/<name>.sql and return the rows as dicts."""
    return [dict(row) for row in con.execute(sql(name), params)]


def kpis(con, hospital="All", procedure="All", population="all"):
    apply_filter(con, hospital, procedure, population)
    return query(con, "kpis")[0]


def by_year(con, hospital="All", procedure="All", population="all"):
    apply_filter(con, hospital, procedure, population)
    return query(con, "by_year")


def by_hospital(con, procedure="All", population="all", min_stays=1):
    apply_filter(con, "All", procedure, population)
    return query(con, "by_hospital", min_stays=min_stays)


def rate_by_type(con, hospital="All", procedure="All", population="all"):
    apply_filter(con, hospital, procedure, population)
    return query(con, "rate_by_type", population=population)


def records_vs_surgeries(con):
    return query(con, "records_vs_surgeries")[0]


# Counts and the figures computed from them, hidden together when the count is small
DERIVED = {"complications": ["complication_rate", "change_from_prior_year", "per_surgery_rate"],
           "complication_records": ["per_record_rate"],
           "readmit30": ["readmit30_rate"], "deaths": ["mortality_rate"]}
LABELS = {"year", "hospital", "type", "volume_rank"}


def suppress(rows, threshold):
    """Hide counts of 1 to threshold - 1, and everything computed from one (CMS cell-size rule).

    Like outcomes/suppression.py: zero is shown, a stay count under the threshold hides the
    whole row except its label, and it's primary suppression only. A year-on-year change is
    hidden when either year's rate is.
    """
    if threshold <= 1:
        return rows
    out = [dict(r) for r in rows]
    for r in out:
        if 0 < (r.get("stays") or 0) < threshold:
            for key in r:
                if key not in LABELS:
                    r[key] = None
            continue
        for count, derived in DERIVED.items():
            if 0 < (r.get(count) or 0) < threshold:
                r[count] = None
                for key in derived:
                    if key in r:
                        r[key] = None
    for prev, r in zip(out, out[1:]):
        if "change_from_prior_year" in r and prev.get("complication_rate") is None:
            r["change_from_prior_year"] = None
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("data", nargs="?", default=DEFAULT_DATA, type=Path,
                        help="discharge file (CSV or Excel); default: the synthetic data")
    parser.add_argument("--suppress-under", type=int, default=None, metavar="N",
                        help="hide counts of 1 to N-1 and figures computed from them; default 11 for any "
                             "file other than the synthetic data, off for the synthetic data")
    args = parser.parse_args(argv)
    threshold = args.suppress_under
    if threshold is None:
        threshold = 0 if Path(args.data).resolve() == DEFAULT_DATA.resolve() else 11
    con = connect(load(args.data))
    try:
        _report(con, threshold)
    finally:
        con.close()


def _report(con, threshold=0):
    pd.set_option("display.width", 120)

    def pct(x):
        return "–" if x is None or pd.isna(x) else f"{x:.2%}"

    def number(x):
        return "–" if x is None or pd.isna(x) else f"{x:.2f}"

    def points(x):
        return "" if x is None or pd.isna(x) else f"{x * 100:+.2f} pts"

    def table(rows, formatters):
        """Rows as text, with hidden values shown as –."""
        df = pd.DataFrame(suppress(rows, threshold)).astype(object)
        for col in df:
            fmt = formatters.get(col, lambda x: x)
            df[col] = [("" if col == "change_from_prior_year" else "–") if v is None or pd.isna(v) else fmt(v)
                       for v in df[col]]
        return df.to_string(index=False)

    if threshold > 1:
        print(f"Counts of 1 to {threshold - 1}, and figures computed from them, are hidden (–). "
              "Primary suppression only: review before sharing.\n")
    print("Correction 1: counting records instead of surgeries")
    print(table([records_vs_surgeries(con)], {"per_record_rate": pct, "per_surgery_rate": pct}))
    print("\nHeadline measures, all hospitals and procedures, exclusion-adjusted")
    print(table([kpis(con, population="adjusted")], {"complication_rate": pct, "readmit30_rate": pct,
                                                     "mortality_rate": pct, "avg_los": number, "avg_age": number}))
    print("\nComplication rate by year, exclusion-adjusted")
    print(table(by_year(con, population="adjusted"), {"complication_rate": pct, "change_from_prior_year": points}))
    print("\nBy hospital (11 or more surgeries), exclusion-adjusted")
    print(table(by_hospital(con, population="adjusted", min_stays=11), {"complication_rate": pct,
                                                                        "share_of_stays": pct}))

if __name__ == "__main__":
    main()
