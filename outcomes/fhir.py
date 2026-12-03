"""Read FHIR R4 resources in the Bulk Data layout back into the record table `load()` returns.

The other half of outcomes/fhir_export.py; the design is in docs/fhir-design.md. The output has
the same columns and types as `load()`, so `build_stays`, the quality checks and every measure run
on it unchanged: there is one measure path, not two.

The reader refuses to guess, like the loader. Anything it can't map exactly is an error with a
fixed-text reason that never quotes the file: a resource without the synthetic tag (the guard runs
first, so this path only ever reads this project's synthetic data), a duplicate id, a reference to
a resource that isn't there, an index stay with no THA or TKA, a complication without its stay,
a date that isn't a full date, a death on the Patient that disagrees with the Death Condition, two
stays with the same key. Fields a server adds (`meta.versionId`, `meta.lastUpdated` and the like)
are ignored, so a real server's `$export` of these files reads the same.

    read_bulk(path)            # a Bulk export folder, or its manifest.json
    from_resources(resources)  # any iterable of parsed resources
"""

import json
from collections import defaultdict
from pathlib import Path

import pandas as pd

from .fhir_export import (
    CPT,
    CPT_THA,
    CPT_TKA,
    ENCOUNTER_TYPE_SYSTEM,
    EXT_CMS_EXCLUDED,
    EXT_COHORT_STATUS,
    EXT_COVID_EXCLUDED,
    EXT_INDEX_STAY,
    INDEX_STAY,
    OUTCOME_SYSTEM,
    READMISSION,
    RESOURCE_TYPES,
    outcome_code,
)
from .metrics import _key
from .schema import COLUMNS, COMPLICATION_TYPES
from .synthetic_guard import PROVIDER_ID_SYSTEM, check_resource

COMPLICATION_BY_CODE = {outcome_code(c): c for c in COMPLICATION_TYPES}


class FhirReadError(ValueError):
    """The resources can't be read back exactly. Messages are fixed text, never a value."""


def _date(value, what):
    """A full date (YYYY-MM-DD), as pandas reads it. Partial dates or times would be guesses."""
    if not isinstance(value, str) or len(value) != 10:
        raise FhirReadError(f"{what} that isn't a full date")
    parsed = pd.to_datetime(value, format="%Y-%m-%d", errors="coerce")
    if pd.isna(parsed):
        raise FhirReadError(f"{what} that isn't a full date")
    return parsed


def _ref(value, kind, what):
    """'Encounter/abc' -> 'abc', for a literal reference of the expected type."""
    ref = value.get("reference") if isinstance(value, dict) else None
    prefix = f"{kind}/"
    if not isinstance(ref, str) or not ref.startswith(prefix) or len(ref) == len(prefix):
        raise FhirReadError(f"{what} that isn't a reference to a {kind}")
    return ref[len(prefix):]


def _list(obj, key):
    """obj[key] as a list: missing means empty, and anything else that isn't a list is refused.

    Without this, a field like `"extension": 5` raised a bare TypeError instead of the reader's own
    refusal (found by a mutation fuzz, December 3, 2026).
    """
    value = obj.get(key, []) if isinstance(obj, dict) else []
    if not isinstance(value, list):
        raise FhirReadError(f"a {key} that isn't a list")
    return value


def _extension(resource, url, value_key, required=True):
    found = [e for e in _list(resource, "extension") if isinstance(e, dict) and e.get("url") == url]
    if len(found) > 1:
        raise FhirReadError("a repeated extension")
    if not found:
        if required:
            raise FhirReadError("a missing required extension")
        return None
    if value_key not in found[0]:
        raise FhirReadError("an extension with the wrong kind of value")
    return found[0][value_key]


def _boolean(value):
    if not isinstance(value, bool):
        raise FhirReadError("an extension with the wrong kind of value")
    return value


def _code(concept, system, what):
    codings = _list(concept, "coding")
    codes = [c.get("code") for c in codings if isinstance(c, dict) and c.get("system") == system]
    if len(codes) != 1:
        raise FhirReadError(f"{what} without exactly one code from the expected system")
    return codes[0]


def _index_by_type(resources):
    by_type, seen = defaultdict(dict), set()
    for resource in resources:
        reason = check_resource(resource)
        if reason:
            raise FhirReadError(f"a resource that fails the synthetic-only check ({reason})")
        kind, rid = resource["resourceType"], resource.get("id")
        if not isinstance(rid, str) or not rid:
            raise FhirReadError("a resource without an id")
        if (kind, rid) in seen:
            raise FhirReadError("two resources with the same id")
        seen.add((kind, rid))
        by_type[kind][rid] = resource
    return by_type


def _encounter_kind(encounter):
    kinds = [_code(t, ENCOUNTER_TYPE_SYSTEM, "an Encounter type") for t in _list(encounter, "type")]
    if len(kinds) != 1 or kinds[0] not in (INDEX_STAY, READMISSION):
        raise FhirReadError("an Encounter that isn't exactly one of index stay or complication readmission")
    return kinds[0]


def from_resources(resources) -> pd.DataFrame:
    """The record table `load()` would return for the same surgeries."""
    by_type = _index_by_type(resources)
    patients, encounters = by_type["Patient"], by_type["Encounter"]
    orgs = by_type["Organization"]

    index, readmissions = {}, {}
    for eid, e in encounters.items():
        (index if _encounter_kind(e) == INDEX_STAY else readmissions)[eid] = e

    # Procedures counted per index stay
    counts = defaultdict(lambda: {"tha": 0, "tka": 0})
    for p in by_type["Procedure"].values():
        eid = _ref(p.get("encounter"), "Encounter", "a Procedure encounter")
        if eid not in index:
            raise FhirReadError("a Procedure that isn't on an index stay")
        if _ref(p.get("subject"), "Patient", "a Procedure subject") != _ref(
                index[eid].get("subject"), "Patient", "an Encounter subject"):
            raise FhirReadError("a Procedure for another patient than its stay's")
        code = _code(p.get("code"), CPT, "a Procedure")
        if code not in (CPT_THA, CPT_TKA):
            raise FhirReadError("a Procedure that isn't a THA or TKA")
        counts[eid]["tha" if code == CPT_THA else "tka"] += 1

    # Complications grouped under their index stay
    conditions = defaultdict(list)
    for cid in sorted(by_type["Condition"]):   # by id: a fixed order, whatever order the files came in
        c = by_type["Condition"][cid]
        eid = _ref(_extension(c, EXT_INDEX_STAY, "valueReference"), "Encounter", "a Condition index stay")
        if eid not in index:
            raise FhirReadError("a Condition whose index stay isn't an index stay in the export")
        conditions[eid].append(c)

    rows, keys, used_readmissions, stay_patients = [], set(), set(), []
    deaths_by_patient = defaultdict(list)
    for eid, e in index.items():
        pid = _ref(e.get("subject"), "Patient", "an Encounter subject")
        if pid not in patients:
            raise FhirReadError("a reference to a resource that isn't in the export")
        patient = patients[pid]
        org_id = _ref(e.get("serviceProvider"), "Organization", "an index stay's hospital")
        if org_id not in orgs or not isinstance(orgs[org_id].get("name"), str):
            raise FhirReadError("a reference to a resource that isn't in the export")
        period = e.get("period") if isinstance(e.get("period"), dict) else {}
        n = counts[eid]
        if n["tha"] + n["tka"] == 0:
            raise FhirReadError("an index stay with no THA or TKA procedure")
        if n["tha"] > 2 or n["tka"] > 2:
            raise FhirReadError("more than two of one procedure on a stay")
        status = _extension(e, EXT_COHORT_STATUS, "valueString", required=False)
        base = {
            "hospital": orgs[org_id]["name"],
            "measure": pd.NA,   # a constant label, not carried (docs/fhir-design.md)
            "beneficiary_dob": _date(patient["birthDate"], "a birth date") if "birthDate" in patient else pd.NaT,
            "admission_date": _date(period.get("start"), "an admission date"),
            "discharge_date": _date(period.get("end"), "a discharge date"),
            "inclusion_exclusion": status if status is not None else pd.NA,
            "n_tka": n["tka"], "n_tha": n["tha"],
            "excluded": _boolean(_extension(e, EXT_CMS_EXCLUDED, "valueBoolean")),
        }
        # A discharge before admission is a data problem, not a mapping one: kept, so the quality
        # checks report it as they would for a CSV.
        stay_rows = [_complication_row(base, c, i, eid, pid, e, readmissions, index, used_readmissions)
                     for i, c in enumerate(conditions[eid])]
        stay_patients.append(pid)
        deaths_by_patient[pid].extend(r for r in stay_rows if r["complication"] == "Death")
        if not stay_rows:
            stay_rows = [{**base, "had_complication": False, "additional_record": False, "covid_excluded": False,
                          "complication": pd.NA, "during_index_stay": False, "complication_admit_date": pd.NaT,
                          "death_date": pd.NaT, "readmit_same_hospital": False, "readmit_provider_id": pd.NA}]
        rows.extend(stay_rows)

        key = (base["hospital"], base["beneficiary_dob"], base["admission_date"], base["discharge_date"])
        if key in keys:
            raise FhirReadError("two index stays with the same hospital, birth date and dates")
        keys.add(key)

    # Nothing may be left over: a CSV can't hold a readmission or a patient without a stay
    if set(readmissions) - used_readmissions:
        raise FhirReadError("a readmission that no complication points to")
    if set(patients) - set(stay_patients):
        raise FhirReadError("a Patient without an index stay")
    for pid in set(stay_patients):   # one patient can have several stays, and dies at most once
        if len(deaths_by_patient[pid]) > 1:
            raise FhirReadError("more than one Death Condition for a patient")
        _check_death(patients[pid], deaths_by_patient[pid])
    return _frame(rows)


def _complication_row(base, c, i, eid, pid, index_encounter, readmissions, index_ids, used_readmissions):
    if _ref(c.get("subject"), "Patient", "a Condition subject") != pid:
        raise FhirReadError("a Condition for another patient than its stay's")
    code = _code(c.get("code"), OUTCOME_SYSTEM, "a Condition")
    if code not in COMPLICATION_BY_CODE:
        raise FhirReadError("a Condition with an unknown complication type")
    complication = COMPLICATION_BY_CODE[code]
    row = {**base, "had_complication": True, "additional_record": i > 0, "complication": complication,
           "covid_excluded": _boolean(_extension(c, EXT_COVID_EXCLUDED, "valueBoolean")),
           "during_index_stay": False, "complication_admit_date": pd.NaT, "death_date": pd.NaT,
           "readmit_same_hospital": False, "readmit_provider_id": pd.NA}

    if "encounter" in c:
        where = _ref(c["encounter"], "Encounter", "a Condition encounter")
        if where == eid:
            row["during_index_stay"] = True
        elif where in readmissions:
            readmit = readmissions[where]
            if _ref(readmit.get("subject"), "Patient", "an Encounter subject") != pid:
                raise FhirReadError("a readmission for another patient than its stay's")
            if complication == "Death":
                raise FhirReadError("a Death Condition on a readmission")
            start = readmit.get("period", {}).get("start") if isinstance(readmit.get("period"), dict) else None
            row["complication_admit_date"] = _date(start, "a readmission date")
            provider = readmit.get("serviceProvider")
            if provider is not None and "reference" in provider:
                if provider != index_encounter.get("serviceProvider"):
                    raise FhirReadError("a readmission to a hospital in the export other than the stay's")
                row["readmit_same_hospital"] = True
            elif provider is not None:
                ident = provider.get("identifier") if isinstance(provider, dict) else None
                if not isinstance(ident, dict) or ident.get("system") != PROVIDER_ID_SYSTEM \
                        or not isinstance(ident.get("value"), str):
                    raise FhirReadError("a readmitting provider that isn't a project identifier")
                row["readmit_provider_id"] = ident["value"]
        elif where in index_ids:
            raise FhirReadError("a Condition found on another index stay than its own")
        else:
            raise FhirReadError("a reference to a resource that isn't in the export")
        used_readmissions.add(where)

    if complication == "Death" and "onsetDateTime" in c:
        row["death_date"] = _date(c["onsetDateTime"], "a death date")
    elif "onsetDateTime" in c:
        raise FhirReadError("an onset date on a Condition that isn't Death")
    return row


def _check_death(patient, deaths):
    deceased_date = patient.get("deceasedDateTime")
    deceased = deceased_date is not None or patient.get("deceasedBoolean") is True
    if bool(deaths) != deceased:
        raise FhirReadError("a Patient's death that disagrees with its Death Condition")
    if deaths:
        recorded = deaths[0]["death_date"]
        if deceased_date is None and not pd.isna(recorded):
            raise FhirReadError("a Patient's death that disagrees with its Death Condition")
        if deceased_date is not None and (pd.isna(recorded) or _date(deceased_date, "a death date") != recorded):
            raise FhirReadError("a Patient's death that disagrees with its Death Condition")


def _frame(rows) -> pd.DataFrame:
    """Rows as `load()` types them: dates datetime64, Yes/No bool, counts int, text as string."""
    df = pd.DataFrame(rows).reindex(columns=list(COLUMNS))
    for col in ("beneficiary_dob", "admission_date", "discharge_date", "complication_admit_date", "death_date"):
        df[col] = pd.to_datetime(df[col]).astype("datetime64[ns]")
    for col in ("additional_record", "covid_excluded", "had_complication", "excluded", "during_index_stay",
                "readmit_same_hospital"):
        df[col] = df[col].astype(bool)
    for col in ("n_tka", "n_tha"):
        df[col] = df[col].astype(int)
    for col in ("hospital", "complication", "inclusion_exclusion", "measure"):
        df[col] = df[col].astype("string")
    # load() leaves the provider id as text in an object column, missing as pd.NA
    df["readmit_provider_id"] = df["readmit_provider_id"].astype(object).where(df["readmit_provider_id"].notna(), pd.NA)
    if len(df):
        df = df.iloc[_key(df).argsort(kind="stable")]   # stays in a fixed order
    out = df.reset_index(drop=True)
    out.attrs["unreadable"] = {}
    return out


def _lines(path: Path):
    try:
        f = path.open(encoding="utf-8")
    except OSError:
        raise FhirReadError("a manifest entry whose file can't be read") from None
    with f:
        for line in f:
            if line.strip():
                try:
                    yield json.loads(line)
                except ValueError:
                    raise FhirReadError("a line that is not a JSON object") from None


def read_bulk(path: Path | str) -> pd.DataFrame:
    """Read a Bulk export: a folder holding manifest.json, or the manifest itself.

    Files are found through the manifest, any number per resource type, at paths relative to it
    (a server's absolute download URLs would be fetched first and listed by local path).
    """
    path = Path(path)
    manifest_path = path / "manifest.json" if path.is_dir() else path
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise FhirReadError("no readable Bulk export manifest") from None
    outputs = manifest.get("output") if isinstance(manifest, dict) else None
    if not isinstance(outputs, list) or not outputs:
        raise FhirReadError("a manifest that lists no files")
    resources = []
    for item in outputs:
        kind, url = (item.get("type"), item.get("url")) if isinstance(item, dict) else (None, None)
        if kind not in RESOURCE_TYPES or not isinstance(url, str):
            raise FhirReadError("a manifest entry that isn't one of the dataset's resource types")
        file = (manifest_path.parent / url).resolve()
        if manifest_path.parent.resolve() not in file.parents:
            raise FhirReadError("a manifest entry outside the export folder")
        for resource in _lines(file):
            if not isinstance(resource, dict) or resource.get("resourceType") != kind:
                raise FhirReadError("a file holding a resource type other than its manifest entry's")
            resources.append(resource)
    return from_resources(resources)
