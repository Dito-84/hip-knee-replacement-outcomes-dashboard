"""The synthetic-only guard, on small made-up files where the right answer is known."""

import pytest

from helpers import ROOT
from outcomes import synthetic
from outcomes import synthetic_guard as guard
from outcomes.load import load
from outcomes.schema import COLUMNS

M = guard.MARKER_VALUE


def write(tmp_path, text, name="batch.csv", encoding="utf-8"):
    path = tmp_path / name
    path.write_bytes(text.encode(encoding))
    return path


def test_committed_synthetic_file_passes():
    assert guard.check(ROOT / "data" / "synthetic_discharges.csv") is None


def test_generator_marks_every_row_and_the_loader_drops_the_marker(tmp_path):
    df = synthetic.generate(n_stays=50, seed=7)
    assert (df[guard.MARKER_COLUMN] == M).all()
    path = tmp_path / "fresh.csv"
    df.to_csv(path, index=False)
    assert guard.check(path) is None
    assert list(load(path).columns) == list(COLUMNS)   # same columns the dashboard always had


def test_fictional_hospitals_match_the_generator():
    assert guard.FICTIONAL_HOSPITALS == set(synthetic.HOSPITALS)


def test_a_small_marked_file_passes_with_blank_lines_and_a_byte_order_mark(tmp_path):
    text = f"﻿Hospital,Measure,Synthetic Marker\nHospital A,x,{M}\n\nHospital C,y,{M}\n"
    assert guard.check(write(tmp_path, text)) is None


@pytest.mark.parametrize("text, reason", [
    # The realistic accident: the real export has no marker column at all
    ("Hospital,Measure\nHospital A,x\n", guard.NO_MARKER_COLUMN),
    # Marker present but missing, wrong or blank on one row
    (f"Hospital,Synthetic Marker\nHospital A,{M}\nHospital B,synthetic\n", guard.ROW_WITHOUT_MARKER),
    (f"Hospital,Synthetic Marker\nHospital A,{M}\nHospital B,\n", guard.ROW_WITHOUT_MARKER),
    (f"Hospital,Measure,Synthetic Marker\nHospital A,x,{M}\nHospital B,x\n", guard.ROW_WITHOUT_MARKER),
    # A hospital name that isn't one of the generator's three
    (f"Hospital,Synthetic Marker\nHospital A,{M}\nGeneral Hospital,{M}\n", guard.NON_FICTIONAL_HOSPITAL),
    (f"Synthetic Marker,Measure\n{M},x\n", guard.NO_HOSPITAL_COLUMN),
    # The marker must be in the first row: no preamble rows above the headers
    (f"Exported 2023\nHospital,Synthetic Marker\nHospital A,{M}\n", guard.NO_MARKER_COLUMN),
    ("", guard.NO_MARKER_COLUMN),
])
def test_files_without_the_marker_or_with_other_hospitals_are_refused(tmp_path, text, reason):
    assert guard.check(write(tmp_path, text)) == reason


def test_only_csv_files_are_accepted(tmp_path):
    text = f"Hospital,Synthetic Marker\nHospital A,{M}\n"
    for name in ("batch.xlsx", "batch.txt", "batch"):
        assert guard.check(write(tmp_path, text, name=name)) == guard.NOT_CSV


def test_binary_or_non_utf8_files_are_refused(tmp_path):
    path = tmp_path / "batch.csv"
    path.write_bytes(b"PK\x03\x04\xff\xfe\x00 an Excel file renamed to .csv")
    assert guard.check(path) == guard.NOT_TEXT


def test_reasons_never_contain_values_from_the_file(tmp_path):
    private_value = "Real Memorial Hospital"
    path = write(tmp_path, f"Hospital,Synthetic Marker\n{private_value},{M}\n")
    reason = guard.check(path)
    assert reason and private_value not in reason and "Real" not in reason


# --- FHIR NDJSON (docs/fhir-design.md) ---------------------------------------------------------

import json  # noqa: E402

TAG = {"system": guard.TAG_SYSTEM, "code": guard.TAG_CODE}
ABSENT_NAME = {"extension": [{"url": "http://hl7.org/fhir/StructureDefinition/data-absent-reason",
                              "valueCode": "unknown"}]}


def resource(kind, **fields):
    return {"resourceType": kind, "id": "x1", "meta": {"tag": [TAG]}, **fields}


def good_batch():
    return [
        resource("Organization", name="Hospital B"),
        resource("Organization", identifier=[{"system": guard.PROVIDER_ID_SYSTEM, "value": "p1"}]),
        resource("Patient", name=[ABSENT_NAME], gender="unknown", birthDate="1950-02-03",
                 identifier=[{"system": guard.PATIENT_ID_SYSTEM, "value": "x1"}]),
        resource("Encounter", subject={"reference": "Patient/x1"}, period={"start": "2020-03-01"}),
        resource("Procedure", code={"coding": [{"system": "http://www.ama-assn.org/go/cpt", "code": "27447"}]}),
        resource("Condition", code={"coding": [{"code": "Pneumonia", "display": "Pneumonia"}]}),
    ]


def ndjson(tmp_path, resources, name="batch.ndjson", extra=""):
    path = tmp_path / name
    path.write_text("\n".join(json.dumps(r) for r in resources) + "\n" + extra, encoding="utf-8")
    return path


def test_a_small_tagged_batch_passes_with_blank_lines(tmp_path):
    assert guard.check_ndjson(ndjson(tmp_path, good_batch(), extra="\n\n")) is None
    assert guard.check_ndjson_lines(json.dumps(r) for r in good_batch()) is None


def without_tag(r):
    return {k: v for k, v in r.items() if k != "meta"}


@pytest.mark.parametrize("change, reason", [
    # The realistic accident: an export from a real system has no synthetic tag
    (lambda b: b[:3] + [without_tag(b[3])] + b[4:], guard.RESOURCE_WITHOUT_TAG),
    (lambda b: b[:5] + [{**b[5], "meta": {"tag": [{"system": guard.TAG_SYSTEM, "code": "real"}]}}],
     guard.RESOURCE_WITHOUT_TAG),
    (lambda b: b[:5] + [{**b[5], "meta": {"tag": [{"code": "synthetic"}]}}], guard.RESOURCE_WITHOUT_TAG),
    (lambda b: b[:5] + [{**b[5], "meta": "synthetic"}], guard.RESOURCE_WITHOUT_TAG),
    # Real people and places
    (lambda b: [{**b[2], "name": [{"family": "Smith", "given": ["Ann"]}]}], guard.PATIENT_WITH_NAME),
    (lambda b: [{**b[2], "name": [{"text": "Ann Smith"}]}], guard.PATIENT_WITH_NAME),
    (lambda b: [{**b[2], "name": "Ann Smith"}], guard.PATIENT_WITH_NAME),
    (lambda b: [{**b[2], "identifier": [{"system": "urn:oid:1.2.3", "value": "MRN1"}]}],
     guard.FOREIGN_PATIENT_ID),
    (lambda b: [{**b[2], "identifier": [{"value": "MRN1"}]}], guard.FOREIGN_PATIENT_ID),
    (lambda b: [{**b[0], "name": "General Hospital"}], guard.NON_FICTIONAL_ORGANIZATION),
    (lambda b: [{**b[0], "name": ["Hospital A"]}], guard.NON_FICTIONAL_ORGANIZATION),
    (lambda b: [{**b[0], "identifier": [{"system": "http://example.org/ccn", "value": "1"}]}],
     guard.NON_FICTIONAL_ORGANIZATION),
    (lambda b: [resource("Organization")], guard.NON_FICTIONAL_ORGANIZATION),
    (lambda b: [{**b[3], "identifier": [{"system": "urn:oid:1.2.3", "value": "V123"}]}],
     guard.FOREIGN_IDENTIFIER),
    (lambda b: [{**b[3], "identifier": [{"system": f"{guard.FHIR_BASE}/sid/encounter", "value": "e1"}]}], None),
    # A reference by identifier, as the writer uses for readmitting providers
    (lambda b: [{**b[3], "serviceProvider": {"identifier": {"system": "http://cms.example/ccn", "value": "1"}}}],
     guard.FOREIGN_IDENTIFIER),
    (lambda b: [{**b[3], "serviceProvider": {"identifier": {"system": guard.PROVIDER_ID_SYSTEM, "value": "1"}}}],
     None),
    # Free text, where real exports carry names
    (lambda b: [{**b[3], "text": {"status": "generated", "div": "<div>Ann Smith</div>"}}], guard.FREE_TEXT),
    (lambda b: [{**b[5], "note": [{"text": "seen by Dr. Jones"}]}], guard.FREE_TEXT),
    (lambda b: [{**b[3], "subject": {"reference": "Patient/x1", "display": "Ann Smith"}}], guard.FREE_TEXT),
    # Resource types the synthetic dataset doesn't use, or no type at all
    (lambda b: [resource("Observation")], guard.NOT_ALLOWED_TYPE),
    (lambda b: [{**b[3], "resourceType": ["Encounter"]}], guard.NOT_ALLOWED_TYPE),
    (lambda b: [{"id": "x"}], guard.NOT_ALLOWED_TYPE),
    (lambda b: [], guard.NO_RESOURCES),
])
def test_untagged_or_real_looking_resources_are_refused(tmp_path, change, reason):
    assert guard.check_ndjson(ndjson(tmp_path, change(good_batch()))) == reason


@pytest.mark.parametrize("line, reason", [
    ("not json", guard.UNREADABLE_JSON),
    ('{"resourceType": "Patient"', guard.UNREADABLE_JSON),
    ("[1, 2]", guard.UNREADABLE_JSON),
    ('"Patient"', guard.UNREADABLE_JSON),
    ('{"resourceType": "Condition", "x": NaN}', guard.UNREADABLE_JSON),
    ("[" * 5000 + "]" * 5000, guard.UNREADABLE_JSON),   # deep enough to exhaust the parser: caught, refused
    (json.dumps(resource("Condition", deep=[[[[[[[[[[[[["x"]]]]]]]]]]]]])), guard.TOO_DEEP),
    ("x" * (guard.MAX_LINE_BYTES + 1), guard.LINE_TOO_LONG),
])
def test_unparseable_deep_or_long_lines_are_refused(tmp_path, line, reason):
    path = tmp_path / "batch.ndjson"
    path.write_text(json.dumps(good_batch()[0]) + "\n" + line + "\n", encoding="utf-8")
    assert guard.check_ndjson(path) == reason


def test_non_utf8_ndjson_is_refused(tmp_path):
    path = tmp_path / "batch.ndjson"
    path.write_bytes(b'{"resourceType": "Patient", "x": "\xff"}\n')
    assert guard.check_ndjson(path) == guard.NOT_TEXT


def test_only_ndjson_files_are_checked_as_fhir(tmp_path):
    for name in ("batch.json", "batch.csv", "batch"):
        assert guard.check_ndjson(ndjson(tmp_path, good_batch(), name=name)) == guard.NOT_NDJSON


def test_the_csv_guard_still_refuses_ndjson(tmp_path):
    # The data-check Lambda uses check(); it must keep refusing NDJSON until it's taught to read it
    assert guard.check(ndjson(tmp_path, good_batch())) == guard.NOT_CSV


def test_ndjson_reasons_never_contain_values_from_the_file(tmp_path):
    private_value = "Real Memorial Hospital"
    reasons = [
        guard.check_ndjson(ndjson(tmp_path, [resource("Organization", name=private_value)])),
        guard.check_ndjson(ndjson(tmp_path, [resource("Patient", name=[{"family": private_value}])])),
        guard.check_ndjson_lines([f'{{"resourceType": "{private_value}"']),
    ]
    assert all(r and private_value not in r and "Real" not in r for r in reasons)
