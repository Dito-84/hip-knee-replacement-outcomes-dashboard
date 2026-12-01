"""The SQL measures (outcomes/sql/) must give the same numbers as the Python ones (outcomes/metrics.py).

Parity runs on the synthetic data for every hospital x procedure x population combination. The small
made-up cases pin the corrections down in SQL too, each with an answer worked out by hand.
"""

import sqlite3
from itertools import product

import pandas as pd
import pytest

from helpers import ROOT, make_records, stay
from outcomes import metrics
from outcomes import sql_measures as sqlm
from outcomes.load import load

POPULATIONS = ["all", "adjusted"]
PROCEDURES = ["All", "THA", "TKA"]


@pytest.fixture(scope="module")
def synthetic():
    records = load(ROOT / "data" / "synthetic_discharges.csv")
    stays, comps = metrics.build_stays(records)
    con = sqlm.connect(records)
    yield con, stays, comps
    con.close()


def _combos(stays):
    hospitals = ["All", *sorted(stays["hospital"].unique())]
    return list(product(hospitals, PROCEDURES, POPULATIONS))


@pytest.fixture
def connect_rows(tmp_path):
    """Load made-up rows like a real export into a fresh database (closed after the test)."""
    opened = []

    def connect(rows):
        path = tmp_path / "case.csv"
        make_records(rows).to_csv(path, index=False)
        opened.append(sqlm.connect(load(path)))
        return opened[-1]

    yield connect
    for con in opened:
        con.close()


def test_kpis_match_python_for_every_filter(synthetic):
    con, stays, _ = synthetic
    for hospital, procedure, population in _combos(stays):
        expected = metrics.kpis(metrics.filter_stays(stays, hospital, procedure, population), population)
        assert sqlm.kpis(con, hospital, procedure, population) == pytest.approx(expected), \
            (hospital, procedure, population)


def test_year_trend_matches_python_for_every_filter(synthetic):
    con, stays, comps = synthetic
    for hospital, procedure, population in _combos(stays):
        expected = metrics.summarize(stays, comps, hospital, procedure, population)["by_year"]
        rows = sqlm.by_year(con, hospital, procedure, population)
        assert [r["year"] for r in rows] == expected["year"]
        assert [r["stays"] for r in rows] == expected["stays"]
        assert [r["complications"] for r in rows] == expected["complications"]
        assert [r["complication_rate"] for r in rows] == pytest.approx(expected["complication_rate"])


def test_rate_by_type_matches_python_for_every_filter(synthetic):
    con, stays, comps = synthetic
    for hospital, procedure, population in _combos(stays):
        expected = {r["type"]: r for r in metrics.summarize(stays, comps, hospital, procedure,
                                                            population)["rate_by_type"]}
        rows = {r["type"]: r for r in sqlm.rate_by_type(con, hospital, procedure, population)}
        # SQL leaves out types with no complications; Python lists them as 0
        assert {t for t, r in expected.items() if r["stays"]} == set(rows)
        for t, r in rows.items():
            assert r["stays"] == expected[t]["stays"]
            assert r["rate"] == pytest.approx(expected[t]["rate"])


def test_hospital_volumes_and_rates_match_python(synthetic):
    con, stays, _ = synthetic
    for procedure, population in product(PROCEDURES, POPULATIONS):
        expected = {r["hospital"]: r for r in metrics.hospital_table(stays, procedure, population)}
        rows = sqlm.by_hospital(con, procedure, population)
        assert {r["hospital"] for r in rows} == set(expected)
        for r in rows:
            assert r["stays"] == expected[r["hospital"]]["stays"]
            assert r["complication_rate"] == pytest.approx(expected[r["hospital"]]["complication_rate"])
        assert sum(r["share_of_stays"] for r in rows) == pytest.approx(1.0)
        assert [r["volume_rank"] for r in rows] == sorted(r["volume_rank"] for r in rows)


def test_records_vs_surgeries_reproduces_the_readme_numbers(synthetic):
    con, stays, _ = synthetic
    result = sqlm.records_vs_surgeries(con)
    assert result["surgeries"] == len(stays) < result["records"]
    complications = int(stays["complication_all"].sum())
    assert result["per_surgery_rate"] == pytest.approx(complications / len(stays))
    assert result["per_record_rate"] > result["per_surgery_rate"]    # the original's way: overstated
    assert f"{result['per_record_rate']:.2%}" == "3.41%"
    assert f"{result['per_surgery_rate']:.2%}" == "3.08%"



def test_two_complication_records_are_one_surgery(connect_rows):
    con = connect_rows([
        stay(),
        stay(dob="03/03/1940", had_complication="Yes", complication="Infection",
             during_index_stay="No", complication_admit_date="03/13/2020"),
        stay(dob="03/03/1940", had_complication="Yes", complication="Infection", additional_record="Yes",
             during_index_stay="No", complication_admit_date="03/20/2020"),
    ])
    k = sqlm.kpis(con)
    assert (k["stays"], k["complications"], k["complication_rate"]) == (2, 1, 0.5)
    assert sqlm.rate_by_type(con) == [{"type": "Infection", "stays": 1, "rate": 0.5}]
    # First readmission is day 10 (discharged 03/03), so it's a 30-day complication readmission
    assert k["readmit30"] == 1


def test_readmission_window_includes_day_30_and_not_day_31(connect_rows):
    con = connect_rows([
        stay(dob="01/01/1950", had_complication="Yes", complication="Pneumonia",
             during_index_stay="No", complication_admit_date="04/02/2020"),   # 30 days after 03/03
        stay(dob="02/02/1950", had_complication="Yes", complication="Pneumonia",
             during_index_stay="No", complication_admit_date="04/03/2020"),   # 31 days
        stay(dob="03/03/1950", had_complication="Yes", complication="Pneumonia",
             during_index_stay="No", complication_admit_date="03/01/2020"),   # before discharge: data error
    ])
    assert sqlm.kpis(con)["readmit30"] == 1


def test_adjusted_view_drops_excluded_stays_from_numerator_and_denominator(connect_rows):
    con = connect_rows([
        stay(),
        stay(dob="02/02/1950", excluded="Yes", had_complication="Yes", complication="Death",
             during_index_stay="No", complication_admit_date="03/10/2020"),
        stay(dob="03/03/1950", had_complication="Yes", complication="Sepsis", covid_excluded="Yes",
             during_index_stay="Yes"),
    ])
    everything = sqlm.kpis(con, population="all")
    adjusted = sqlm.kpis(con, population="adjusted")
    assert (everything["stays"], everything["deaths"], everything["complications"]) == (3, 1, 2)
    # Excluded stay gone from both halves; the COVID-flagged sepsis no longer counts
    assert (adjusted["stays"], adjusted["deaths"], adjusted["complications"]) == (2, 0, 0)


def test_knee_rate_uses_knee_surgeries_as_denominator(connect_rows):
    con = connect_rows([
        stay(tka=1, tha=0, had_complication="Yes", complication="AMI", during_index_stay="Yes"),
        stay(dob="02/02/1950", tka=1, tha=0),
        stay(dob="03/03/1950", tka=0, tha=1),
        stay(dob="04/04/1950", tka=0, tha=1),
        stay(dob="05/05/1950", tka=0, tha=1),
    ])
    assert sqlm.kpis(con, procedure="TKA")["complication_rate"] == 0.5
    assert sqlm.kpis(con, procedure="THA")["complication_rate"] == 0.0


def test_age_is_at_admission_with_the_birthday_counted(connect_rows):
    con = connect_rows([
        stay(dob="03/01/1950", admit="03/01/2020", discharge="03/05/2020"),   # birthday on admission: 70
        stay(dob="03/02/1950", admit="03/01/2020", discharge="03/05/2020"),   # birthday during the stay: 69
    ])
    ages = sorted(r["age"] for r in con.execute("SELECT age FROM stays"))
    assert ages == [69, 70]


def test_stay_with_missing_birth_date_keeps_its_complication(connect_rows):
    con = connect_rows([
        stay(dob="", had_complication="Yes", complication="Infection", during_index_stay="Yes"),
        stay(),
    ])
    k = sqlm.kpis(con)
    assert (k["stays"], k["complications"]) == (2, 1)


def test_having_drops_small_hospitals(connect_rows):
    rows = [stay(hospital="Big", dob=f"01/{d:02d}/1950") for d in range(1, 12)]
    rows.append(stay(hospital="Small"))
    con = connect_rows(rows)
    assert [r["hospital"] for r in sqlm.by_hospital(con, min_stays=11)] == ["Big"]
    assert [r["hospital"] for r in sqlm.by_hospital(con)] == ["Big", "Small"]


def test_empty_filter_gives_no_rates_rather_than_dividing_by_zero(connect_rows):
    con = connect_rows([stay(tka=1, tha=0)])
    k = sqlm.kpis(con, procedure="THA")
    assert k["stays"] == 0 and k["complication_rate"] is None and k["avg_los"] is None


def test_bad_filter_values_are_refused(synthetic):
    con, _, _ = synthetic
    with pytest.raises(ValueError, match="procedure"):
        sqlm.kpis(con, procedure="Hip")
    with pytest.raises(ValueError, match="population"):
        sqlm.kpis(con, population="covid")


@pytest.mark.parametrize("column, value", [
    ("admission_date", "03/01/2020"),      # not ISO: date() gives NULL, which a plain = would let through
    ("complication_admit_date", "soon"),
    ("excluded", 2),
    ("n_tha", 3),
])
def test_schema_rejects_values_that_are_not_clean(request, column, value):
    con = sqlite3.connect(":memory:")
    request.addfinalizer(con.close)
    con.executescript(sqlm.sql("schema"))
    row = {"admission_date": "2020-03-01", "discharge_date": "2020-03-03", "additional_record": 0,
           "covid_excluded": 0, "n_tka": 1, "n_tha": 0, "had_complication": 0, "excluded": 0,
           "during_index_stay": 0, "complication_admit_date": None}
    insert = f"INSERT INTO records ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})"
    con.execute(insert, list(row.values()))                  # the clean row goes in
    with pytest.raises(sqlite3.IntegrityError):
        con.execute(insert, list({**row, column: value}.values()))


def test_command_line_prints_the_comparison(capsys):
    sqlm.main([])
    out = capsys.readouterr().out
    assert "3.41%" in out and "3.08%" in out
    assert "By hospital" in out


def test_frame_conversion_leaves_no_pandas_missing_values(synthetic):
    records = load(ROOT / "data" / "synthetic_discharges.csv")
    values = {type(v) for row in sqlm._rows(records) for v in row}
    assert values <= {str, int, type(None)}
    assert not any(v is pd.NA or v is pd.NaT for row in sqlm._rows(records) for v in row)


def test_suppression_hides_small_counts_and_what_is_computed_from_them():
    rows = [
        {"year": 2019, "stays": 500, "complications": 12, "complication_rate": 0.024, "change_from_prior_year": None},
        {"year": 2020, "stays": 400, "complications": 4, "complication_rate": 0.01, "change_from_prior_year": -0.014},
        {"year": 2021, "stays": 450, "complications": 0, "complication_rate": 0.0, "change_from_prior_year": -0.01},
        {"year": 2022, "stays": 7, "complications": 0, "complication_rate": 0.0, "change_from_prior_year": 0.0},
    ]
    out = sqlm.suppress(rows, 11)
    assert out[0]["complications"] == 12                                   # 11 or more: shown
    assert out[1]["complications"] is None and out[1]["complication_rate"] is None
    assert out[1]["change_from_prior_year"] is None
    assert out[2]["complications"] == 0                                    # zero is shown, as the rule allows
    assert out[2]["change_from_prior_year"] is None                        # the year before is hidden
    assert out[3] == {"year": 2022, "stays": None, "complications": None, "complication_rate": None,
                      "change_from_prior_year": None}                      # small stay count: whole row
    assert rows[1]["complications"] == 4                                   # the input isn't changed
    assert sqlm.suppress(rows, 0) is rows


def test_kpi_counts_are_suppressed_with_their_rates():
    k = {"stays": 300, "complications": 5, "complication_rate": 0.0167, "readmit30": 20, "readmit30_rate": 0.067,
         "deaths": 3, "mortality_rate": 0.01, "avg_los": 2.0, "avg_age": 72.0}
    out = sqlm.suppress([k], 11)[0]
    assert (out["complications"], out["complication_rate"], out["deaths"], out["mortality_rate"]) == (
        None, None, None, None)
    assert (out["readmit30"], out["readmit30_rate"], out["stays"]) == (20, 0.067, 300)


def test_any_file_but_the_synthetic_data_is_suppressed_by_default(tmp_path, capsys):
    path = tmp_path / "other.csv"
    make_records([stay(dob=f"01/{d:02d}/1950", had_complication="Yes" if d < 4 else "No",
                       complication="AMI" if d < 4 else "", during_index_stay="Yes" if d < 4 else "")
                  for d in range(1, 21)]).to_csv(path, index=False)
    sqlm.main([str(path)])
    out = capsys.readouterr().out
    assert "are hidden" in out and "15.00%" not in out        # 3 complications in 20 stays: hidden
    sqlm.main([str(path), "--suppress-under", "0"])
    assert "15.00%" in capsys.readouterr().out
    sqlm.main([])                                              # synthetic data: off
    assert "are hidden" not in capsys.readouterr().out
