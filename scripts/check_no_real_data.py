"""Fail if anything that could contain real patient data is tracked by git.

Runs in CI on every push and pull request. Allowed data: the synthetic CSV
in data/ (which must match what the generator produces; see tests). Every
tracked CSV, wherever it is, must also pass the synthetic-only guard
(outcomes/synthetic_guard.py): marker column on every row, fictional hospitals only.
Every tracked FHIR NDJSON file must pass its NDJSON check: the synthetic tag on every
resource, no patient names, fictional hospitals only. Tab-separated files aren't allowed at all,
and a tracked data file that can't be read here fails rather than being skipped.
"""

import subprocess
import sys
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from outcomes import synthetic_guard  # noqa: E402  (standard library only, so this runs before pip install)

ALLOWED_DATA = {"data/synthetic_discharges.csv"}
BLOCKED_SUFFIXES = {".xlsx", ".xls", ".xlsm", ".qvf", ".qvd", ".sav", ".sas7bdat", ".parquet", ".feather"}
DATA_SUFFIXES = {".csv", ".tsv", ".json", ".ndjson"}


def tracked_files():
    """Every tracked path, exactly as git stores it.

    -z separates paths with NUL bytes and turns off git's quoting, so a name with a space
    or a non-ASCII character comes back whole instead of as pieces that don't exist on disk.
    """
    out = subprocess.run(["git", "ls-files", "-z"], capture_output=True, check=True).stdout
    return [f for f in out.decode("utf-8", errors="surrogateescape").split("\0") if f]


def problems_in(files):
    problems = []
    for f in files:
        path = PurePosixPath(f)
        if path.parts and path.parts[0] == "private":
            problems.append(f"{f}: files in private/ must never be committed")
        elif path.suffix.lower() in BLOCKED_SUFFIXES:
            problems.append(f"{f}: spreadsheet/data exports are not allowed in this repo")
        elif path.suffix.lower() in DATA_SUFFIXES and path.parts[0] == "data" and f not in ALLOWED_DATA:
            problems.append(f"{f}: only the synthetic dataset may live in data/")
        if path.suffix.lower() in (".csv", ".tsv", ".ndjson") and not Path(f).is_file():
            problems.append(f"{f}: tracked but not readable here, so it can't be checked")
        elif path.suffix.lower() == ".tsv":
            problems.append(f"{f}: tab-separated data files are not allowed (the synthetic data is a CSV)")
        elif path.suffix.lower() == ".csv":
            reason = synthetic_guard.check(f)
            if reason:
                problems.append(f"{f}: fails the synthetic-only guard ({reason})")
        elif path.suffix.lower() == ".ndjson":
            reason = synthetic_guard.check_ndjson(f)
            if reason:
                problems.append(f"{f}: fails the synthetic-only NDJSON check ({reason})")
    return problems


def main():
    files = tracked_files()
    problems = problems_in(files)
    if problems:
        print("Possible real data found in the repository:\n  " + "\n  ".join(problems))
        sys.exit(1)
    print(f"OK: {len(files)} tracked files, no real-data files")


if __name__ == "__main__":
    main()
