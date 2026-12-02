"""The FHIR Bulk writer (outcomes/fhir_export.py), on small made-up cases where the right answer is known."""

import json

import pytest

from helpers import ROOT, make_records, stay
from outcomes import fhir_export as fx
from outcomes import synthetic_guard as guard
from outcomes.load import load

TIME = "2026-12-01T00:00:00+00:00"


def records(tmp_path, rows):
    path = tmp_path / "case.csv"
    make_records(rows).to_csv(path, index=False)
    return load(path)


def write(tmp_path, rows):
    return fx.to_resources(records(tmp_path, rows))


def ext(resource, url):
    return next(e for e in resource.get("extension", []) if e["url"] == url)


def test_one_clean_stay(tmp_path):
    out = write(tmp_path, [stay(inclusion_exclusion="Included")])
    assert {k: len(v) for k, v in out.items()} == {
        "Organization": 1, "Patient": 1, "Encounter": 1, "Procedure": 1, "Condition": 0}
    patient, encounter, procedure = out["Patient"][0], out["Encounter"][0], out["Procedure"][0]
    assert patient["birthDate"] == "1950-01-01" and "deceasedDateTime" not in patient
    assert encounter["period"] == {"start": "2020-03-01", "end": "2020-03-03"}
    assert encounter["subject"] == {"reference": f"Patient/{patient['id']}"}
    assert ext(encounter, fx.EXT_CMS_EXCLUDED)["valueBoolean"] is False
    assert ext(encounter, fx.EXT_COHORT_STATUS)["valueString"] == "Included"
    assert procedure["code"] == {"coding": [{"system": fx.CPT, "code": fx.CPT_TKA}]}
    assert procedure["encounter"] == {"reference": f"Encounter/{encounter['id']}"}


def test_nothing_is_invented(tmp_path):
    # No name, sex, laterality or official CPT text: the source doesn't have them (design rule 3)
    out = write(tmp_path, [stay(tka=2, tha=0)])
    patient = out["Patient"][0]
    assert set(patient["name"][0]) == {"extension"} and patient["gender"] == "unknown"
    assert len(out["Procedure"]) == 2   # a bilateral TKA is two procedures, with no side on either
    for p in out["Procedure"]:
        assert "bodySite" not in p and "display" not in p["code"]["coding"][0]


def test_both_procedures_and_counts(tmp_path):
    out = write(tmp_path, [stay(tka=1, tha=1)])
    assert sorted(p["code"]["coding"][0]["code"] for p in out["Procedure"]) == [fx.CPT_THA, fx.CPT_TKA]


def test_during_and_after_discharge_complications_and_one_readmission(tmp_path):
    out = write(tmp_path, [
        stay(had_complication="Yes", complication="AMI", during_index_stay="Yes"),
        stay(had_complication="Yes", complication="Infection", additional_record="Yes", during_index_stay="No",
             complication_admit_date="03/20/2020", readmit_same_hospital="Yes"),
        stay(had_complication="Yes", complication="Mechanical complication", additional_record="Yes",
             during_index_stay="No", complication_admit_date="03/20/2020", readmit_same_hospital="Yes"),
    ])
    index, readmit = out["Encounter"]
    assert index["type"][0]["coding"][0]["code"] == fx.INDEX_STAY
    assert readmit["type"][0]["coding"][0]["code"] == fx.READMISSION
    assert readmit["period"] == {"start": "2020-03-20"} and readmit["status"] == "unknown"
    assert readmit["serviceProvider"] == index["serviceProvider"]   # same hospital
    during, *after = out["Condition"]
    assert during["encounter"]["reference"] == f"Encounter/{index['id']}"
    # Both after-discharge complications point to the one readmission, and every one to its index stay
    assert {c["encounter"]["reference"] for c in after} == {f"Encounter/{readmit['id']}"}
    assert all(ext(c, fx.EXT_INDEX_STAY)["valueReference"]["reference"] == f"Encounter/{index['id']}"
               for c in out["Condition"])
    assert [c["code"]["coding"][0]["code"] for c in out["Condition"]] == [
        "ami", "infection", "mechanical-complication"]


def test_readmission_elsewhere_uses_the_projects_provider_identifier(tmp_path):
    out = write(tmp_path, [stay(had_complication="Yes", complication="Infection", during_index_stay="No",
                                complication_admit_date="03/20/2020", readmit_same_hospital="No",
                                readmit_provider_id="101234")])
    readmit = out["Encounter"][1]
    assert readmit["serviceProvider"] == {"identifier": {"system": guard.PROVIDER_ID_SYSTEM, "value": "101234"}}


def test_after_discharge_complication_without_a_readmission_has_no_encounter(tmp_path):
    out = write(tmp_path, [stay(had_complication="Yes", complication="Infection", during_index_stay="No")])
    assert len(out["Encounter"]) == 1 and "encounter" not in out["Condition"][0]


def test_death_after_discharge_is_a_condition_and_on_the_patient(tmp_path):
    out = write(tmp_path, [stay(had_complication="Yes", complication="Death", during_index_stay="No",
                                death_date="03/10/2020", covid_excluded="Yes")])
    death, patient = out["Condition"][0], out["Patient"][0]
    assert death["code"]["coding"][0]["code"] == "death" and death["onsetDateTime"] == "2020-03-10"
    assert patient["deceasedDateTime"] == "2020-03-10"
    assert "encounter" not in death
    assert ext(death, fx.EXT_COVID_EXCLUDED)["valueBoolean"] is True


def test_death_during_the_stay_points_to_the_index_stay(tmp_path):
    out = write(tmp_path, [stay(had_complication="Yes", complication="Death", during_index_stay="Yes",
                                death_date="03/03/2020")])
    assert out["Condition"][0]["encounter"]["reference"] == f"Encounter/{out['Encounter'][0]['id']}"


def test_excluded_stay(tmp_path):
    out = write(tmp_path, [stay(excluded="Yes", inclusion_exclusion="Excluded: hip fracture")])
    assert ext(out["Encounter"][0], fx.EXT_CMS_EXCLUDED)["valueBoolean"] is True


@pytest.mark.parametrize("rows", [
    # Records of one stay that disagree (the quality check warns; the writer can't hold both)
    [stay(had_complication="Yes", complication="AMI", during_index_stay="Yes", excluded="No"),
     stay(had_complication="Yes", complication="Sepsis", during_index_stay="Yes", excluded="Yes",
          additional_record="Yes")],
    # A no-complication record alongside complication records
    [stay(), stay(had_complication="Yes", complication="AMI", during_index_stay="Yes", additional_record="Yes")],
    # Complication details on a record with no complication
    [stay(covid_excluded="Yes")],
    [stay(complication="AMI")],
    # An unknown or missing complication type
    [stay(had_complication="Yes", complication="Headache", during_index_stay="Yes")],
    [stay(had_complication="Yes", complication="", during_index_stay="Yes")],
    # A death date on a non-Death record, two Death records
    [stay(had_complication="Yes", complication="AMI", during_index_stay="Yes", death_date="03/03/2020")],
    [stay(had_complication="Yes", complication="Death", during_index_stay="Yes"),
     stay(had_complication="Yes", complication="Death", during_index_stay="No", additional_record="Yes")],
    # Readmission dates where there can't be one, details without one, and a contradiction
    [stay(had_complication="Yes", complication="AMI", during_index_stay="Yes", complication_admit_date="03/20/2020")],
    [stay(had_complication="Yes", complication="Death", during_index_stay="No", complication_admit_date="03/20/2020")],
    [stay(had_complication="Yes", complication="Infection", during_index_stay="No", readmit_same_hospital="Yes")],
    [stay(had_complication="Yes", complication="Infection", during_index_stay="No", readmit_provider_id="101234")],
    [stay(had_complication="Yes", complication="Infection", during_index_stay="No",
          complication_admit_date="03/20/2020", readmit_same_hospital="Yes", readmit_provider_id="101234")],
    # Values load() couldn't read: a procedure count outside 0, 1 or 2, a Yes/No that's neither, a date
    [stay(tka=3)],
    [stay(excluded="Unknown")],
    [stay(had_complication="Yes", complication="Infection", during_index_stay="No",
          complication_admit_date="sometime in March")],
], ids=lambda rows: str(len(rows)))
def test_records_it_cant_write_exactly_are_refused(tmp_path, rows):
    with pytest.raises(fx.FhirWriteError):
        write(tmp_path, rows)


def test_a_procedure_count_outside_0_to_2_is_refused_in_a_frame_not_from_load(tmp_path):
    frame = records(tmp_path, [stay()])
    frame.loc[0, "n_tka"] = 3
    frame.attrs["unreadable"] = {}
    with pytest.raises(fx.FhirWriteError, match="other than 0, 1 or 2"):
        fx.to_resources(frame)


def test_refusals_never_quote_a_value(tmp_path):
    with pytest.raises(fx.FhirWriteError) as err:
        write(tmp_path, [stay(had_complication="Yes", complication="Real Memorial Hospital", during_index_stay="Yes")])
    assert "Real" not in str(err.value)


def test_full_dataset_passes_the_guard_and_matches_the_records(tmp_path):
    recs = load(ROOT / "data" / "synthetic_discharges.csv")
    result = fx.write_bulk(recs, tmp_path, TIME)
    files = {item["type"]: tmp_path / item["url"] for item in result["output"]}
    assert set(files) == set(fx.RESOURCE_TYPES)
    for path in files.values():
        assert guard.check_ndjson(path) is None
    counts = {item["type"]: item["count"] for item in result["output"]}
    stays = recs.groupby(["hospital", "beneficiary_dob", "admission_date", "discharge_date"]).ngroups
    assert counts["Patient"] == stays
    assert counts["Procedure"] == int(recs.groupby(
        ["hospital", "beneficiary_dob", "admission_date", "discharge_date"])[["n_tka", "n_tha"]].max().sum().sum())
    assert counts["Condition"] == int(recs["had_complication"].sum())
    assert counts["Organization"] == 3
    # Every id is unique, and every reference points to a resource in the export
    resources = [json.loads(line) for path in files.values() for line in path.read_text().splitlines()]
    ids = {f"{r['resourceType']}/{r['id']}" for r in resources}
    assert len(ids) == len(resources)
    refs = set()
    for r in resources:
        stack = [r]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                if isinstance(item.get("reference"), str):
                    refs.add(item["reference"])
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
    assert refs <= ids


def test_output_is_deterministic_and_the_manifest_is_bulk_shaped(tmp_path):
    recs = load(ROOT / "data" / "synthetic_discharges.csv").head(300)
    a = fx.write_bulk(recs, tmp_path / "a", TIME)
    b = fx.write_bulk(recs, tmp_path / "b", TIME)
    assert a == b
    for item in a["output"]:
        assert (tmp_path / "a" / item["url"]).read_bytes() == (tmp_path / "b" / item["url"]).read_bytes()
    assert set(a) == {"transactionTime", "request", "requiresAccessToken", "output", "error"}
    assert json.loads((tmp_path / "a" / "manifest.json").read_text()) == a


def test_command_line_writes_the_committed_dataset(tmp_path, capsys):
    fx.main([str(tmp_path)])
    assert "Patient: 4,000" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        fx.main([])
