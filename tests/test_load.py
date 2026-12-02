"""Loading: header matching, header-row detection and file types."""

import pandas as pd
import pytest

from helpers import make_records, stay
from outcomes.load import DataFormatError, load, load_raw
from outcomes.schema import match_headers


def test_headers_match_with_line_breaks_and_hints():
    messy = ["Hospital", "Beneficiary DOB", "Admission Date of Index Stay", "Discharge Date of Index Stay",
             "Number of TKAs Performed \n(0, 1, or 2)", "Number of THAs Performed \n(0, 1, or 2)",
             "Patient Had a Complication (Yes/No)", "Excluded (Yes/No)", "Complication",
             "Inclusion/\nExclusion Indicator", "Complication Excluded Due to COVID-19 (Yes/No)"]
    mapping, missing = match_headers(messy)
    assert missing == []
    assert mapping["Inclusion/\nExclusion Indicator"] == "inclusion_exclusion"
    assert mapping["Complication"] == "complication"
    assert mapping["Complication Excluded Due to COVID-19 (Yes/No)"] == "covid_excluded"
    assert mapping["Excluded (Yes/No)"] == "excluded"


def test_missing_required_column_is_reported():
    _, missing = match_headers(["Hospital", "Measure"])
    assert "admission_date" in missing


def test_excel_with_title_rows_above_headers(tmp_path):
    records = make_records([stay(), stay(dob="05/05/1951")])
    path = tmp_path / "export.xlsx"
    with pd.ExcelWriter(path) as xl:
        pd.DataFrame([["Report title"], [""]]).to_excel(xl, sheet_name="Notes", index=False, header=False)
        frame = pd.concat([pd.DataFrame([["Discharge-level report"] + [""] * (records.shape[1] - 1)],
                                        columns=records.columns), records.columns.to_frame().T, records])
        frame.to_excel(xl, sheet_name="Data", index=False, header=False)
    df = load(path)
    assert len(df) == 2
    assert df["admission_date"].notna().all()


def test_unrecognized_file_raises(tmp_path):
    path = tmp_path / "other.csv"
    pd.DataFrame({"a": [1]}).to_csv(path, index=False)
    with pytest.raises(DataFormatError):
        load(path)


def test_load_raw_keeps_the_file_as_delivered(tmp_path):
    """For the drift check: no type conversion, unknown columns kept, blanks missing."""
    records = make_records([stay(), stay(dob="05/05/1951", tka=0, tha=1)])
    records["Notes  column "] = ["x", ""]                       # a column the dashboard doesn't know
    records.iloc[1, records.columns.get_loc("Number of TKAs Performed (0, 1, or 2)")] = "one"
    path = tmp_path / "raw.csv"
    records.to_csv(path, index=False)

    raw = load_raw(path)
    assert "Notes column" in raw.columns                        # header kept, extra spaces removed
    assert raw["n_tka"].tolist() == ["1", "one"]               # load() would have turned "one" into 0
    assert raw["Notes column"].isna().tolist() == [False, True]
    assert len(raw) == len(load(path)) == 2


# Procedure counts: only 0, 1 or 2 (the header says so), blank as 0, anything else counted

def _load_counts(tmp_path, tka, tha):
    path = tmp_path / "counts.csv"
    make_records([stay(tka=tka, tha=tha)]).to_csv(path, index=False)
    return load(path)


@pytest.mark.parametrize("tka, tha, expected", [
    ("1", "0", (1, 0)), ("2", "", (2, 0)), (" 1 ", "1.0", (1, 1)), ("0", "2", (0, 2)),
])
def test_valid_procedure_counts_load(tmp_path, tka, tha, expected):
    records = _load_counts(tmp_path, tka, tha)
    assert tuple(records.loc[0, ["n_tka", "n_tha"]]) == expected
    assert "n_tka" not in records.attrs["unreadable"] and "n_tha" not in records.attrs["unreadable"]


@pytest.mark.parametrize("tka, tha, bad_column", [
    ("1", "One", "n_tha"),   # used to read as 0, so a two-procedure stay became knee-only
    ("1.7", "0", "n_tka"),   # used to read as 1
    ("1", "-1", "n_tha"),    # used to mean "no hip"
    ("3", "0", "n_tka"),     # more than the two sides
])
def test_unreadable_procedure_counts_are_counted_not_guessed(tmp_path, tka, tha, bad_column):
    records = _load_counts(tmp_path, tka, tha)
    assert records.attrs["unreadable"] == {bad_column: 1}


def test_a_ragged_csv_is_a_format_error_without_its_contents(tmp_path):
    path = tmp_path / "ragged.csv"
    make_records([stay(), stay(dob="05/05/1951")]).to_csv(path, index=False)
    lines = path.read_text().splitlines()
    lines[2] += ",Jane Example,extra"   # one row with more cells than the header
    path.write_text("\n".join(lines) + "\n")
    with pytest.raises(DataFormatError) as err:
        load(path)
    assert "ParserError" in str(err.value) and "Jane" not in str(err.value)


@pytest.mark.parametrize("content", [b"", b"\xff\xfe\x00H\x00o\x00s\x00p\x00\n\x00\xd8"])
def test_empty_and_undecodable_csvs_are_format_errors(tmp_path, content):
    path = tmp_path / "bad.csv"
    path.write_bytes(content)
    with pytest.raises(DataFormatError):
        load(path)


def test_a_damaged_workbook_is_a_format_error(tmp_path):
    path = tmp_path / "damaged.xlsx"
    path.write_bytes(b"not a zip file")
    with pytest.raises(DataFormatError, match="couldn't be read as Excel"):
        load(path)


def test_a_missing_sheet_name_is_a_format_error(tmp_path):
    path = tmp_path / "book.xlsx"
    make_records([stay()]).to_excel(path, index=False)
    with pytest.raises(DataFormatError, match="no sheet named 'Discharges'"):
        load(path, sheet="Discharges")
