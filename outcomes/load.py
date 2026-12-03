"""Read a discharge-level file (CSV or Excel) into a clean DataFrame.

Works with the synthetic CSV in data/ and with an original Excel export,
whose header row may not be the first row and whose headers may contain
line breaks.
"""

import zipfile
from pathlib import Path

import pandas as pd
from openpyxl.utils.exceptions import InvalidFileException

from .schema import COLUMNS, COUNT_COLUMNS, DATE_COLUMNS, YES_NO_COLUMNS, match_headers


class DataFormatError(ValueError):
    pass


def _find_header_row(raw):
    """Index of the first row that contains the expected headers."""
    for i in range(min(len(raw), 25)):
        _, missing = match_headers(raw.iloc[i].astype(str).tolist())
        if not missing:
            return i
    return None


def _read_raw(path, sheet=None):
    """Every sheet's cells as text. A file that can't be parsed raises DataFormatError.

    The parser's own message is dropped: it can quote a line of the file, and this message
    reaches reports and logs (the data-check Lambda). Only the error's type is kept.
    """
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in (".csv", ".xlsx", ".xlsm", ".xls"):
        raise DataFormatError(f"Unsupported file type: {path.suffix} (use .csv or .xlsx)")
    try:
        if suffix == ".csv":
            return {"csv": pd.read_csv(path, header=None, dtype=object, keep_default_na=False)}
        return pd.read_excel(path, sheet_name=sheet if sheet is not None else None, header=None, dtype=object,
                             engine="openpyxl")
    except (FileNotFoundError, PermissionError, IsADirectoryError):
        raise
    except (ValueError, OSError, zipfile.BadZipFile, InvalidFileException) as err:
        # ValueError covers pandas' ParserError and EmptyDataError, and UnicodeDecodeError
        if sheet is not None and str(err).startswith("Worksheet named"):
            raise DataFormatError(f"The workbook has no sheet named {sheet!r}") from None
        kind = "CSV" if suffix == ".csv" else "Excel"
        raise DataFormatError(f"The file couldn't be read as {kind} ({type(err).__name__}); check that "
                              "every row has the same columns and the file isn't damaged") from None

YES = {"yes", "y", "true", "1", "1.0"}
NO = {"no", "n", "false", "0", "0.0"}


def _yes_no(series, required=False):
    """(True/False per row, how many values were neither Yes nor No).

    Blank means No in an optional column (no complication, no readmission). Anything that isn't
    a recognizable Yes or No, and a blank in a required column, is counted rather than guessed:
    "Unknown" used to read as No, so an Excluded (Yes/No) of "Unknown" counted the stay as included.
    """
    text = series.fillna("").astype(str).str.strip().str.lower()
    allowed = YES | NO | (set() if required else {""})
    return text.isin(YES), int((~text.isin(allowed)).sum())


# Dates in the export are US month/day/year text in a CSV, or real dates in Excel (which arrive
# as "2020-03-10 00:00:00"). Full ISO dates (2020-03-10) are unambiguous, so they're read too.
# Anything else is counted, not guessed: pandas would otherwise infer one format from the first
# value and blank out the rest. Each format must match the whole value first, because pandas'
# ISO 8601 mode also accepts partial dates ("2020" became January 1, "2020-03" March 1) and
# signed years ("-1" crashed the load); both were found by a mutation fuzz, December 3, 2026.
DATE_FORMATS = (
    (r"\d{1,2}/\d{1,2}/(\d{4})", "%m/%d/%Y"),
    (r"(\d{4})-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?)?", "ISO8601"),
)
# Outside these years a date is a typo, not a date of birth or a stay (and pandas can't hold year 1 or 9999)
YEARS = (1900, 2099)


def _dates(series):
    """(dates, how many filled values couldn't be read as a date). A time of day is dropped."""
    text = series.astype("string").str.strip()
    parsed = pd.Series(pd.NaT, index=series.index, dtype="datetime64[ns]")
    for pattern, fmt in DATE_FORMATS:
        year = pd.to_numeric(text.str.extract(f"^{pattern}$", expand=False), errors="coerce")
        todo = parsed.isna() & year.between(*YEARS)
        if todo.any():
            parsed[todo] = pd.to_datetime(text[todo], format=fmt, errors="coerce").dt.normalize()
    filled = text.notna() & (text != "")
    return parsed, int((filled & parsed.isna()).sum())


COUNTS = (0, 1, 2)   # the export's headers say "(0, 1, or 2)": one or both sides


def _count(series):
    """(procedure counts, how many filled values weren't 0, 1 or 2).

    Blank means 0 (no procedure of that kind). Anything else that isn't a whole 0, 1 or 2 is
    counted rather than guessed: "One" used to read as 0, "1.7" as 1 and -1 as no procedure, so a
    stay could quietly lose its hip or knee replacement. Unreadable values load as 0 and
    quality.run_checks() reports them as errors, so a build stops before using them.
    """
    text = series.astype("string").str.strip()
    blank = text.isna() | (text == "")
    numbers = pd.to_numeric(text.where(~blank), errors="coerce")
    valid = numbers.isin(COUNTS)
    counts = numbers.where(valid, 0).fillna(0).astype(int)
    return counts, int((~blank & ~valid).sum())


def _table(path, sheet=None):
    """The first sheet with the expected headers, as text, with every column it has.

    Known columns get their internal names; any others keep their header, stripped.
    Blank cells become missing and fully blank rows (common at the bottom of Excel
    exports) are dropped.
    """
    sheets = _read_raw(path, sheet)
    if isinstance(sheets, pd.DataFrame):
        sheets = {sheet: sheets}

    for raw in sheets.values():
        header_row = _find_header_row(raw)
        if header_row is None:
            continue
        headers = raw.iloc[header_row].astype(str).tolist()
        mapping, _ = match_headers(headers)
        df = raw.iloc[header_row + 1:].copy()
        df.columns = [mapping.get(h, " ".join(h.split())) for h in headers]
        df = df.loc[:, [c != "" and c.lower() not in ("nan", "none") for c in df.columns]]
        df = df.loc[:, ~df.columns.duplicated()]
        return df.replace(r"^\s*$", pd.NA, regex=True).dropna(how="all")

    _, missing = match_headers([])
    expected = ", ".join(COLUMNS[m][0] for m in missing)
    raise DataFormatError(f"No sheet in {path} has the expected headers: {expected}")


def load_raw(path, sheet=None):
    """The file's rows before any cleaning: every column, values as text, blanks missing.

    For checks that need to see the file as delivered (the drift check), since
    load() converts types, fills absent columns and drops unknown ones.
    """
    df = _table(path, sheet).astype("string")
    return df.apply(lambda col: col.str.strip()).reset_index(drop=True)


def load(path, sheet=None):
    """Load and clean a discharge file. Returns one row per complication record.

    `attrs["unreadable"]` counts, per column, the filled values that couldn't be read as a date,
    a Yes/No or a procedure count of 0, 1 or 2; quality.run_checks() reports them as errors.
    """
    df = _table(path, sheet)
    df = df[[c for c in df.columns if c in COLUMNS]]

    for col in COLUMNS:
        if col not in df:
            df[col] = pd.NA
    unreadable = {}   # column -> how many filled values couldn't be read (see quality.py)
    for col in DATE_COLUMNS:
        df[col], unreadable[col] = _dates(df[col])
    for col in YES_NO_COLUMNS:
        df[col], unreadable[col] = _yes_no(df[col], required=COLUMNS[col][1])
    for col in COUNT_COLUMNS:
        df[col], unreadable[col] = _count(df[col])
    for col in ("hospital", "complication", "inclusion_exclusion", "measure"):
        df[col] = df[col].astype("string").str.strip()

    bad = df["admission_date"].isna() | df["discharge_date"].isna()
    if bad.any():
        raise DataFormatError(f"{int(bad.sum())} rows are missing an admission or discharge date, "
                              "or have one that isn't a date")

    out = df[list(COLUMNS)].reset_index(drop=True)
    out.attrs["unreadable"] = {col: n for col, n in unreadable.items() if n}
    return out
