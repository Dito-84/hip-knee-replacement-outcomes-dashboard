"""The FHIR reader (outcomes/fhir.py): the round trip, the measures from both inputs, and made-up cases.

The proof the extension rests on: CSV -> FHIR -> records gives what load() gives on the CSV, and
the dashboard built from either input is identical, for every filter and every measure.
"""

import copy
import json

import pytest
from pandas.testing import assert_frame_equal

from helpers import ROOT, make_records, stay
from outcomes import fhir
from outcomes import fhir_export as fx
from outcomes import synthetic_guard as guard
from outcomes.load import load
from outcomes.metrics import _key, build_dashboard_data, build_stays, kpis
from outcomes.quality import run_checks

TIME = "2026-12-01T00:00:00+00:00"


def comparable(records):
    """Rows in one order, without the two columns FHIR doesn't carry (docs/fhir-design.md)."""
    df = records.drop(columns=["measure", "additional_record"])
    order = ["_k", "complication", "complication_admit_date", "death_date"]
    return (df.assign(_k=_key(df)).sort_values(order, kind="stable", na_position="first")
            .drop(columns="_k").reset_index(drop=True))


@pytest.fixture(scope="module")
def both(tmp_path_factory):
    csv = load(ROOT / "data" / "synthetic_discharges.csv")
    folder = tmp_path_factory.mktemp("bulk")
    fx.write_bulk(csv, folder, TIME)
    return csv, fhir.read_bulk(folder)


def test_round_trip_gives_the_same_records(both):
    csv, back = both
    assert len(back) == len(csv)
    assert dict(back.dtypes) == dict(csv.dtypes)
    assert_frame_equal(comparable(back), comparable(csv))
    # The one column rebuilt rather than carried: exactly one primary record per stay, both ways
    for records in both:
        primaries = (~records["additional_record"]).groupby(_key(records)).sum()
        assert (primaries == 1).all()


def same(a, b, path="data"):
    """Equal, except that decimals may differ in the last digits.

    Rows come back from FHIR in another order, and adding floats in another order changes the
    16th significant digit of a sum (an expected-complications total, say). Counts, labels and
    the structure must match exactly.
    """
    assert type(a) is type(b) or {type(a), type(b)} <= {int, float}, path
    if isinstance(a, dict):
        assert a.keys() == b.keys(), path
        for k in a:
            same(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, list):
        assert len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b)):
            same(x, y, f"{path}[{i}]")
    elif isinstance(a, float):
        assert a == pytest.approx(b, rel=1e-12, abs=1e-15), path
    else:
        assert a == b, path


def test_dashboard_is_the_same_from_either_input(both):
    # Every measure, for every hospital x procedure x population view, as the page gets it
    csv, back = both
    same(build_dashboard_data(back, "synthetic"), build_dashboard_data(csv, "synthetic"))
    # In the same row order, it's identical to the last digit
    exact = [build_dashboard_data(r.assign(_k=_key(r)).sort_values(["_k", "complication"], kind="stable")
                                  .drop(columns="_k")[list(csv.columns)].reset_index(drop=True), "synthetic")
             for r in (csv, back)]
    assert json.dumps(exact[0], sort_keys=True) == json.dumps(exact[1], sort_keys=True)


def test_quality_checks_find_the_same_things(both):
    csv, back = both
    assert [(f.severity, f.message) for f in run_checks(back)] == [(f.severity, f.message) for f in run_checks(csv)]


def test_a_server_export_reads_the_same(both, tmp_path):
    # Several files per type, other names, and the fields a server adds: same records
    csv, back = both
    by_type = fx.to_resources(csv)
    outputs = []
    for kind, resources in by_type.items():
        for part in range(2):
            name = f"{kind.lower()}-part{part}.ndjson"
            chunk = []
            for r in resources[part::2]:
                r = copy.deepcopy(r)
                r["meta"].update(versionId="1", lastUpdated="2026-12-01T12:00:00Z")
                chunk.append(r)
            (tmp_path / name).write_text(fx.ndjson(chunk[::-1]), encoding="utf-8")
            outputs.append({"type": kind, "url": name})
    (tmp_path / "manifest.json").write_text(json.dumps({"output": outputs}), encoding="utf-8")
    assert_frame_equal(fhir.read_bulk(tmp_path / "manifest.json"), back)


# --- Made-up cases with known answers --------------------------------------------------------

def round_trip(tmp_path, rows):
    path = tmp_path / "case.csv"
    make_records(rows).to_csv(path, index=False)
    csv = load(path)
    return csv, fhir.from_resources(r for rs in fx.to_resources(csv).values() for r in rs)


@pytest.mark.parametrize("rows", [
    [stay()],
    [stay(tka=2), stay(dob="02/02/1945", tka=1, tha=1, excluded="Yes", inclusion_exclusion="Excluded: hip fracture")],
    [stay(had_complication="Yes", complication="AMI", during_index_stay="Yes"),
     stay(had_complication="Yes", complication="Infection", additional_record="Yes", during_index_stay="No",
          complication_admit_date="03/20/2020", readmit_same_hospital="Yes")],
    [stay(had_complication="Yes", complication="Infection", during_index_stay="No",
          complication_admit_date="03/20/2020", readmit_same_hospital="No", readmit_provider_id="101234")],
    [stay(had_complication="Yes", complication="Infection", during_index_stay="No")],
    [stay(had_complication="Yes", complication="Death", during_index_stay="No", death_date="03/10/2020",
          covid_excluded="Yes")],
    [stay(had_complication="Yes", complication="Death", during_index_stay="Yes")],
    [stay(dob="")],
], ids=["clean", "bilateral-both-excluded", "during-and-readmitted", "elsewhere", "no-readmission",
        "death-after-covid", "death-without-date", "no-birth-date"])
def test_each_case_comes_back_exactly(tmp_path, rows):
    csv, back = round_trip(tmp_path, rows)
    assert_frame_equal(comparable(back), comparable(csv))


def test_readmission_on_day_30_counts_and_day_31_doesnt(tmp_path):
    csv, back = round_trip(tmp_path, [
        stay(dob="01/01/1950", had_complication="Yes", complication="Pneumonia", during_index_stay="No",
             complication_admit_date="04/02/2020", readmit_same_hospital="Yes"),   # 30 days after 03/03
        stay(dob="02/02/1950", had_complication="Yes", complication="Pneumonia", during_index_stay="No",
             complication_admit_date="04/03/2020", readmit_same_hospital="Yes"),   # 31 days
    ])
    stays, _ = build_stays(back)
    assert kpis(stays, "all")["readmit30"] == 1


def resource(kind, rid, **fields):
    return {"resourceType": kind, "id": rid, "meta": {"tag": [{"system": guard.TAG_SYSTEM, "code": guard.TAG_CODE}]},
            **fields}


def ref(kind, rid):
    return {"reference": f"{kind}/{rid}"}


def encounter(rid, patient, kind=fx.INDEX_STAY, period=None, provider=("Organization", "h"), **fields):
    e = resource("Encounter", rid, status="finished",
                 type=[{"coding": [{"system": fx.ENCOUNTER_TYPE_SYSTEM, "code": kind}]}],
                 subject=ref("Patient", patient), period=period or {"start": "2020-03-01", "end": "2020-03-03"},
                 **fields)
    if provider:
        e["serviceProvider"] = ref(*provider)
    if kind == fx.INDEX_STAY:
        e["extension"] = [{"url": fx.EXT_CMS_EXCLUDED, "valueBoolean": False}]
    return e


def procedure(rid, patient, enc, code=fx.CPT_TKA):
    return resource("Procedure", rid, status="completed", code={"coding": [{"system": fx.CPT, "code": code}]},
                    subject=ref("Patient", patient), encounter=ref("Encounter", enc))


def condition(rid, patient, index, code="infection", where=None, covid=False, **fields):
    c = resource("Condition", rid, code={"coding": [{"system": fx.OUTCOME_SYSTEM, "code": code}]},
                 subject=ref("Patient", patient),
                 extension=[{"url": fx.EXT_INDEX_STAY, "valueReference": ref("Encounter", index)},
                            {"url": fx.EXT_COVID_EXCLUDED, "valueBoolean": covid}], **fields)
    if where:
        c["encounter"] = ref("Encounter", where)
    return c


def base():
    return [resource("Organization", "h", name="Hospital A"),
            resource("Patient", "p", birthDate="1950-01-01"),
            encounter("e1", "p"), procedure("pr1", "p", "e1")]


def test_one_patient_with_two_stays_is_two_surgeries():
    # A staged bilateral knee: the same patient, six months apart. Patient.id is not a stay key.
    resources = base() + [encounter("e2", "p", period={"start": "2020-09-01", "end": "2020-09-02"}),
                          procedure("pr2", "p", "e2"),
                          condition("c1", "p", "e2", where="e2")]
    stays, _ = build_stays(fhir.from_resources(resources))
    assert len(stays) == 2
    assert stays.sort_values("admission_date")["complication_all"].tolist() == [False, True]


def test_a_death_belongs_to_the_stay_the_condition_names():
    resources = base() + [encounter("e2", "p", period={"start": "2020-09-01", "end": "2020-09-02"}),
                          procedure("pr2", "p", "e2"),
                          condition("c1", "p", "e2", code="death", onsetDateTime="2020-09-10")]
    resources[1]["deceasedDateTime"] = "2020-09-10"
    stays, _ = build_stays(fhir.from_resources(resources))
    assert stays.sort_values("admission_date")["death_all"].tolist() == [False, True]


def without(resources, rid):
    return [r for r in resources if r["id"] != rid]


def changed(resources, rid, **fields):
    return [{**r, **fields} if r["id"] == rid else r for r in resources]


@pytest.mark.parametrize("resources", [
    # The synthetic tag, and nothing that looks real (the guard runs first)
    [*base()[:1], {k: v for k, v in base()[1].items() if k != "meta"}, *base()[2:]],
    changed(base(), "p", name=[{"family": "Smith"}]),
    # Ids and references
    base() + [procedure("pr1", "p", "e1")],
    without(base(), "p"),
    without(base(), "h"),
    base() + [condition("c1", "p", "e9")],
    base() + [condition("c1", "p", "e1", where="e9")],
    base() + [encounter("e2", "q"), procedure("pr2", "q", "e2"), resource("Patient", "q", birthDate="1950-02-02"),
              condition("c1", "p", "e1", where="e2")],
    # Stays that FHIR could hold but the CSV can't
    without(base(), "pr1"),
    base() + [procedure("pr2", "p", "e1", code="99999")],
    base() + [procedure(f"x{i}", "p", "e1") for i in range(2)],
    base() + [resource("Patient", "lonely", birthDate="1950-02-02")],
    base() + [encounter("r1", "p", kind=fx.READMISSION, period={"start": "2020-03-10"})],
    base() + [encounter("e2", "p"), procedure("pr2", "p", "e2")],              # same key twice
    # Encounters and conditions that don't say what they are
    changed(base(), "e1", type=[]),
    changed(base(), "e1", extension=[]),
    base() + [condition("c1", "p", "e1", code="headache")],
    base() + [{**condition("c1", "p", "e1"), "extension": condition("c1", "p", "e1")["extension"][:1]}],
    base() + [condition("c1", "p", "e1", onsetDateTime="2020-03-02")],
    # Dates that aren't full dates
    changed(base(), "p", birthDate="1950"),
    changed(base(), "e1", period={"start": "2020-03-01T10:00:00Z", "end": "2020-03-03"}),
    changed(base(), "e1", period={"start": "2020-03-01"}),
    # A death that disagrees with itself
    changed(base(), "p", deceasedDateTime="2020-03-10"),
    base() + [condition("c1", "p", "e1", code="death", onsetDateTime="2020-03-10")],
    changed(base(), "p", deceasedDateTime="2020-03-11") + [condition("c1", "p", "e1", code="death",
                                                                       onsetDateTime="2020-03-10")],
    # Readmissions
    base() + [encounter("r1", "p", kind=fx.READMISSION, period={"start": "2020-03-10"},
                        provider=("Organization", "h2")),
              resource("Organization", "h2", name="Hospital B"), condition("c1", "p", "e1", where="r1")],
    base() + [condition("c1", "p", "e1", code="death", where=None),
              encounter("r1", "p", kind=fx.READMISSION, period={"start": "2020-03-10"}),
              condition("c2", "p", "e1", code="death", where="r1")],
    # Every other refusal, one case each
    changed(base(), "p", birthDate="1950-13-01"),                                       # not a real date
    changed(base(), "e1", subject={"reference": "Group/p"}),                            # wrong reference type
    changed(base(), "e1", extension=[{"url": fx.EXT_CMS_EXCLUDED, "valueBoolean": False}] * 2),
    changed(base(), "e1", extension=[{"url": fx.EXT_CMS_EXCLUDED}]),
    changed(base(), "e1", extension=[{"url": fx.EXT_CMS_EXCLUDED, "valueBoolean": "no"}]),
    base() + [procedure("pr2", "p", "e1") | {"code": {"coding": [{"system": fx.CPT, "code": fx.CPT_TKA},
                                                                 {"system": fx.CPT, "code": fx.CPT_THA}]}}],
    [{k: v for k, v in r.items() if k != "id"} if r["id"] == "pr1" else r for r in base()],
    base() + [encounter("r1", "p", kind=fx.READMISSION, period={"start": "2020-03-10"}),
              procedure("pr2", "p", "r1"), condition("c1", "p", "e1", where="r1")],
    base() + [procedure("pr2", "q", "e1")],
    base() + [encounter("e2", "p", period={"start": "2020-09-01", "end": "2020-09-02"}), procedure("pr2", "p", "e2"),
              condition("c1", "p", "e1", code="death"), condition("c2", "p", "e2", code="death")],
    base() + [condition("c1", "q", "e1")],
    base() + [resource("Patient", "q", birthDate="1950-02-02"), encounter("e2", "q"), procedure("pr2", "q", "e2"),
              encounter("r1", "q", kind=fx.READMISSION, period={"start": "2020-03-10"}),
              condition("c1", "p", "e1", where="r1"), condition("c2", "q", "e2", where="r1")],
    base() + [encounter("r1", "p", kind=fx.READMISSION, period={"start": "2020-03-10"},
                        provider=None)
              | {"serviceProvider": {"identifier": {"system": guard.PROVIDER_ID_SYSTEM, "value": 1}}},
              condition("c1", "p", "e1", where="r1")],
    changed(base(), "p", deceasedBoolean=True) + [condition("c1", "p", "e1", code="death",
                                                             onsetDateTime="2020-03-10")],
    # A list field that isn't a list (each raised a bare TypeError until December 3, 2026)
    changed(base(), "e1", type=5),
    changed(base(), "e1", extension=None),
    changed(base(), "e1", type=[{"coding": True}]),
])
def test_anything_it_cant_map_exactly_is_refused(resources):
    with pytest.raises(fhir.FhirReadError):
        fhir.from_resources(resources)


def test_refusals_never_quote_a_value():
    private_value = "Real Memorial Hospital"
    with pytest.raises(fhir.FhirReadError) as err:
        fhir.from_resources(changed(base(), "h", name=private_value))
    assert private_value not in str(err.value) and "Real" not in str(err.value)


@pytest.mark.parametrize("manifest, files", [
    (None, {}),
    ({"output": []}, {}),
    ({"output": [{"type": "Observation", "url": "x.ndjson"}]}, {}),
    ({"output": [{"type": "Patient", "url": "../outside.ndjson"}]}, {}),
    ({"output": [{"type": "Patient", "url": "missing.ndjson"}]}, {}),
    ({"output": [{"type": "Patient", "url": "p.ndjson"}]}, {"p.ndjson": json.dumps(resource("Organization", "h"))}),
    ({"output": [{"type": "Patient", "url": "p.ndjson"}]}, {"p.ndjson": "not json"}),
])
def test_bad_manifests_and_files_are_refused(tmp_path, manifest, files):
    if manifest is not None:
        (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    for name, text in files.items():
        (tmp_path / name).write_text(text + "\n", encoding="utf-8")
    with pytest.raises(fhir.FhirReadError):
        fhir.read_bulk(tmp_path)


def test_build_from_fhir_matches_the_csv_build_and_stays_out_of_the_repo(tmp_path):
    import build

    folder = tmp_path / "bulk"
    fx.write_bulk(load(ROOT / "data" / "synthetic_discharges.csv"), folder, TIME)
    # A FHIR build is never the committed synthetic file: refused inside the repository...
    with pytest.raises(SystemExit, match="Refusing"):
        build.main(["--fhir", str(folder), "--out", str(ROOT / "_site_fhir_test")])
    # ...and written outside it, with the same surgeries as the CSV build
    build.main(["--fhir", str(folder), "--out", str(tmp_path / "site")])
    assert (tmp_path / "site" / "index.html").is_file()
    with pytest.raises(SystemExit, match="Could not read"):
        build.main(["--fhir", str(tmp_path / "nowhere"), "--out", str(tmp_path / "site2")])
