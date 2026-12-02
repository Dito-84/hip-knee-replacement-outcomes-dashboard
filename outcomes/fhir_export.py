"""Write discharge records as FHIR R4 resources in the FHIR Bulk Data layout.

The design is in docs/fhir-design.md. In short: one NDJSON file per resource type plus a
manifest, as a Bulk `$export` produces; every resource carries the synthetic tag; nothing the
source doesn't say is written (no laterality, sex, names or diagnosis codes); and a record that
can't be written exactly is refused rather than approximated, so reading the files back gives
the same records.

Input is the record table `load()` returns. Ids are deterministic (`uuid5` of the stay key), so
the same records always give byte-identical files.

Usage:
    python -m outcomes.fhir_export OUT_DIR     # the committed synthetic CSV, as Bulk files
"""

import json
import sys
import uuid
from pathlib import Path

import pandas as pd

from .metrics import _key
from .schema import COMPLICATION_TYPES
from .synthetic_guard import FHIR_BASE, PATIENT_ID_SYSTEM, PROVIDER_ID_SYSTEM, TAG_CODE, TAG_SYSTEM

# Project code systems and extensions (docs/fhir-design.md, "Decisions and why")
OUTCOME_SYSTEM = f"{FHIR_BASE}/CodeSystem/complication-outcome"
ENCOUNTER_TYPE_SYSTEM = f"{FHIR_BASE}/CodeSystem/encounter-type"
EXT_INDEX_STAY = f"{FHIR_BASE}/StructureDefinition/index-stay"
EXT_COVID_EXCLUDED = f"{FHIR_BASE}/StructureDefinition/covid-excluded"
EXT_CMS_EXCLUDED = f"{FHIR_BASE}/StructureDefinition/cms-excluded"
EXT_COHORT_STATUS = f"{FHIR_BASE}/StructureDefinition/cms-cohort-status"
INDEX_STAY, READMISSION = "index-stay", "complication-readmission"

CPT = "http://www.ama-assn.org/go/cpt"
CPT_THA, CPT_TKA = "27130", "27447"   # no display: CPT descriptors are AMA-licensed
DATA_ABSENT = "http://hl7.org/fhir/StructureDefinition/data-absent-reason"
US_CORE = "http://hl7.org/fhir/us/core/StructureDefinition"

RESOURCE_TYPES = ("Organization", "Patient", "Encounter", "Procedure", "Condition")
_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, FHIR_BASE)


class FhirWriteError(ValueError):
    """A record can't be written as FHIR exactly. Messages are fixed text, never a value."""


def _id(*parts) -> str:
    return str(uuid.uuid5(_NAMESPACE, "|".join(str(p) for p in parts)))


def outcome_code(complication: str) -> str:
    """'Surgical site bleeding' -> 'surgical-site-bleeding'."""
    return complication.lower().replace(" ", "-")


def _meta(profile: str) -> dict:
    return {"profile": [f"{US_CORE}/{profile}"], "tag": [{"system": TAG_SYSTEM, "code": TAG_CODE}]}


def _date(value) -> str:
    return value.strftime("%Y-%m-%d")


def _blank(value) -> bool:
    return value is None or value is pd.NA or value is pd.NaT or (isinstance(value, float) and value != value) \
        or (isinstance(value, str) and not value.strip())


def _ref(kind: str, rid: str) -> dict:
    return {"reference": f"{kind}/{rid}"}


STAY_FIELDS = ("hospital", "beneficiary_dob", "admission_date", "discharge_date", "n_tka", "n_tha",
               "excluded", "inclusion_exclusion")


def _same(series) -> bool:
    values = series.tolist()
    first = values[0]
    return all((_blank(v) and _blank(first)) or (not _blank(v) and not _blank(first) and v == first)
               for v in values)


def _check_record(r) -> None:
    """Refuse a complication record that FHIR can't hold exactly (rule 2 of the design note)."""
    if _blank(r["complication"]) or r["complication"] not in COMPLICATION_TYPES:
        raise FhirWriteError("a complication record with a missing or unknown complication type")
    death = r["complication"] == "Death"
    readmitted = not _blank(r["complication_admit_date"])
    if not death and not _blank(r["death_date"]):
        raise FhirWriteError("a death date on a record that isn't a Death record")
    if (death or r["during_index_stay"]) and readmitted:
        raise FhirWriteError("a readmission date on a Death record or a during-stay complication")
    if not readmitted and (r["readmit_same_hospital"] or not _blank(r["readmit_provider_id"])):
        raise FhirWriteError("readmission details on a record without a readmission date")
    if r["readmit_same_hospital"] and not _blank(r["readmit_provider_id"]):
        raise FhirWriteError("a same-hospital readmission that names another provider")


def to_resources(records: pd.DataFrame) -> dict[str, list[dict]]:
    """Resources by type, in a fixed order. Raises FhirWriteError on anything it can't write exactly."""
    out = {kind: [] for kind in RESOURCE_TYPES}
    hospitals = {}

    # load() stands in a blank, a No or a 0 for each value it couldn't read; writing those would
    # turn a guess into data, so a file with any is refused (quality.run_checks() names them)
    if records.attrs.get("unreadable"):
        raise FhirWriteError("values the loader couldn't read (run the data-quality checks)")
    df = records.copy()
    df["_stay"] = _key(df)
    for stay, rows in df.groupby("_stay", sort=False):
        if not all(_same(rows[c]) for c in STAY_FIELDS):
            raise FhirWriteError("records of one stay that disagree on a stay-level field")
        first = rows.iloc[0]
        comps = rows[rows["had_complication"]]
        if len(comps) not in (0, len(rows)):
            raise FhirWriteError("a stay with both a no-complication record and complication records")
        if len(comps) == 0 and (rows["covid_excluded"].any() or rows["complication"].notna().any()):
            raise FhirWriteError("complication details on a record with no complication")
        deaths = comps[comps["complication"] == "Death"]
        if len(deaths) > 1:
            raise FhirWriteError("more than one Death record for a stay")

        hospital = first["hospital"]
        if hospital not in hospitals:
            hospitals[hospital] = _id("Organization", hospital)
            out["Organization"].append({
                "resourceType": "Organization", "id": hospitals[hospital], "meta": _meta("us-core-organization"),
                "active": True, "name": hospital})
        org_id = hospitals[hospital]

        patient_id, encounter_id = _id("Patient", stay), _id("Encounter", stay)
        patient = {
            "resourceType": "Patient", "id": patient_id, "meta": _meta("us-core-patient"),
            "identifier": [{"system": PATIENT_ID_SYSTEM, "value": patient_id}],
            "name": [{"extension": [{"url": DATA_ABSENT, "valueCode": "unknown"}]}],
            "gender": "unknown",   # the source doesn't record sex
        }
        if not _blank(first["beneficiary_dob"]):
            patient["birthDate"] = _date(first["beneficiary_dob"])
        if len(deaths):
            death_date = deaths.iloc[0]["death_date"]
            if _blank(death_date):
                patient["deceasedBoolean"] = True
            else:
                patient["deceasedDateTime"] = _date(death_date)
        out["Patient"].append(patient)

        period = {"start": _date(first["admission_date"]), "end": _date(first["discharge_date"])}
        extensions = [{"url": EXT_CMS_EXCLUDED, "valueBoolean": bool(first["excluded"])}]
        if not _blank(first["inclusion_exclusion"]):
            extensions.append({"url": EXT_COHORT_STATUS, "valueString": str(first["inclusion_exclusion"])})
        out["Encounter"].append(_encounter(encounter_id, patient_id, INDEX_STAY, "finished", period,
                                           _ref("Organization", org_id), extensions))

        for code, count, label in ((CPT_THA, first["n_tha"], "tha"), (CPT_TKA, first["n_tka"], "tka")):
            if count not in (0, 1, 2):
                raise FhirWriteError("a procedure count other than 0, 1 or 2")
            for n in range(int(count)):
                out["Procedure"].append({
                    "resourceType": "Procedure", "id": _id("Procedure", stay, label, n),
                    "meta": _meta("us-core-procedure"), "status": "completed",
                    "code": {"coding": [{"system": CPT, "code": code}]},
                    "subject": _ref("Patient", patient_id), "encounter": _ref("Encounter", encounter_id),
                    "performedPeriod": period})   # the surgery is the index stay's, by definition

        readmissions = {}
        for n, (_, r) in enumerate(comps.iterrows()):
            _check_record(r)
            condition = {
                "resourceType": "Condition", "id": _id("Condition", stay, n),
                "meta": _meta("us-core-condition-encounter-diagnosis"),
                "extension": [{"url": EXT_INDEX_STAY, "valueReference": _ref("Encounter", encounter_id)},
                              {"url": EXT_COVID_EXCLUDED, "valueBoolean": bool(r["covid_excluded"])}],
                "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/condition-category",
                                          "code": "encounter-diagnosis"}]}],
                "code": {"coding": [{"system": OUTCOME_SYSTEM, "code": outcome_code(r["complication"]),
                                     "display": r["complication"]}]},
                "subject": _ref("Patient", patient_id),
            }
            if r["during_index_stay"]:
                condition["encounter"] = _ref("Encounter", encounter_id)
            elif not _blank(r["complication_admit_date"]):
                readmit = _readmission(readmissions, out, stay, patient_id, org_id, r)
                condition["encounter"] = _ref("Encounter", readmit)
            if r["complication"] == "Death" and not _blank(r["death_date"]):
                condition["onsetDateTime"] = _date(r["death_date"])
            out["Condition"].append(condition)
    return out


def _encounter(eid, patient_id, kind, status, period, provider, extensions=None) -> dict:
    encounter = {
        "resourceType": "Encounter", "id": eid, "meta": _meta("us-core-encounter"), "status": status,
        "class": {"system": "http://terminology.hl7.org/CodeSystem/v3-ActCode", "code": "IMP"},
        "type": [{"coding": [{"system": ENCOUNTER_TYPE_SYSTEM, "code": kind}]}],
        "subject": _ref("Patient", patient_id), "period": period,
    }
    if provider:
        encounter["serviceProvider"] = provider
    if extensions:
        encounter["extension"] = extensions
    return encounter


def _readmission(readmissions, out, stay, patient_id, org_id, r) -> str:
    """One readmission Encounter per stay, date and provider; returns its id."""
    if r["readmit_same_hospital"]:
        provider, label = _ref("Organization", org_id), "same"
    elif not _blank(r["readmit_provider_id"]):
        # A logical reference: the provider's id in the project's own system, never CMS's
        provider = {"identifier": {"system": PROVIDER_ID_SYSTEM, "value": str(r["readmit_provider_id"])}}
        label = f"other:{r['readmit_provider_id']}"
    else:
        provider, label = None, "other:unknown"
    key = (_date(r["complication_admit_date"]), label)
    if key not in readmissions:
        readmissions[key] = _id("Encounter", stay, "readmission", *key)
        # Status unknown: the data records the readmission date only, not how it ended
        out["Encounter"].append(_encounter(readmissions[key], patient_id, READMISSION, "unknown",
                                           {"start": key[0]}, provider))
    return readmissions[key]


def ndjson(resources: list[dict]) -> str:
    return "".join(json.dumps(r, separators=(",", ":"), sort_keys=True) + "\n" for r in resources)


def manifest(by_type: dict[str, list[dict]], transaction_time: str) -> dict:
    """In the shape of a Bulk `$export` completion response. File urls are relative to the manifest."""
    return {
        "transactionTime": transaction_time,
        "request": f"{FHIR_BASE}/$export (synthetic: written by outcomes/fhir_export.py)",
        "requiresAccessToken": False,
        "output": [{"type": kind, "url": f"{kind}.ndjson", "count": len(by_type[kind])}
                   for kind in RESOURCE_TYPES if by_type[kind]],
        "error": [],
    }


def write_bulk(records: pd.DataFrame, out_dir: Path | str, transaction_time: str) -> dict:
    """Write one NDJSON file per resource type and manifest.json; returns the manifest."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    by_type = to_resources(records)
    for kind, resources in by_type.items():
        if resources:
            (out_dir / f"{kind}.ndjson").write_text(ndjson(resources), encoding="utf-8")
    result = manifest(by_type, transaction_time)
    (out_dir / "manifest.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def main(argv=None):
    from datetime import UTC, datetime

    from .load import load

    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        sys.exit("usage: python -m outcomes.fhir_export OUT_DIR")
    source = Path(__file__).resolve().parent.parent / "data" / "synthetic_discharges.csv"
    result = write_bulk(load(source), argv[0], datetime.now(UTC).isoformat(timespec="seconds"))
    for item in result["output"]:
        print(f"{item['type']}: {item['count']:,}")


if __name__ == "__main__":
    main()
