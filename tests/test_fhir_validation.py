"""The CI helper that prepares the validator's sample and judges its output (scripts/fhir_validation.py)."""

import importlib.util
import json

from helpers import ROOT
from outcomes import synthetic_guard as guard

spec = importlib.util.spec_from_file_location("fhir_validation", ROOT / "scripts" / "fhir_validation.py")
fv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fv)


def outcome(*severities):
    return {"resourceType": "OperationOutcome",
            "issue": [{"severity": s, "diagnostics": f"{s} message"} for s in severities]}


def test_warnings_pass_and_errors_fail():
    assert fv.report(outcome("warning", "information"))[0] is True
    assert fv.report(outcome("warning", "error"))[0] is False
    assert fv.report(outcome("fatal"))[0] is False


def test_issues_are_found_inside_a_bundle_of_outcomes():
    bundle = {"resourceType": "Bundle", "entry": [{"resource": outcome("warning")}, {"resource": outcome("error")}]}
    ok, text = fv.report(bundle)
    assert not ok and "| error | 1 |" in text and "| warning | 1 |" in text


def test_sample_covers_every_branch_and_passes_the_guard(tmp_path):
    n = fv.sample(tmp_path)
    resources = [json.loads(p.read_text()) for p in tmp_path.glob("*.json")]
    assert len(resources) == n and all(guard.check_resource(r) is None for r in resources)
    conditions = [r for r in resources if r["resourceType"] == "Condition"]
    encounters = [r for r in resources if r["resourceType"] == "Encounter"]
    assert any(c["code"]["coding"][0]["code"] == "death" for c in conditions)
    assert any("encounter" not in c for c in conditions)                          # no readmission
    assert any("identifier" in e.get("serviceProvider", {}) for e in encounters)  # another hospital
    assert any(e["status"] == "unknown" for e in encounters)                       # readmissions


def test_messages_that_differ_only_by_code_count_together():
    oo = {"resourceType": "OperationOutcome", "issue": [
        {"severity": "warning", "details": {"text": "Not in value set X (codes = a#1)"}},
        {"severity": "warning", "details": {"text": "Not in value set X (codes = a#2)"}},
        {"severity": "warning"}]}
    ok, text = fv.report(oo)
    assert ok and "| 2 | Not in value set X |" in text and "(no message)" in text
