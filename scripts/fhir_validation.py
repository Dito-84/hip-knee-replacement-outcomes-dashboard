"""Prepare a sample for the HL7 FHIR validator, and judge what it reports. Runs in CI only.

    python scripts/fhir_validation.py sample OUT_DIR      # one JSON file per resource, from the synthetic CSV
    python scripts/fhir_validation.py report RESULTS.json # exit 1 on any error; summarize warnings

The sample is every stay with a complication (so every branch of the writer is covered: deaths,
readmissions to the same and another hospital, complications with no readmission) plus the first
100 stays without one. Errors fail the job. Warnings are counted by message and written to the job
summary, because some are expected (docs/fhir-design.md): the project's own code systems and
extensions can't be checked against a terminology server, and resources carry no narrative.
"""

import json
import os
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from outcomes import fhir_export  # noqa: E402
from outcomes.load import load  # noqa: E402
from outcomes.metrics import _key  # noqa: E402

SOURCE = Path(__file__).resolve().parent.parent / "data" / "synthetic_discharges.csv"
OTHER_STAYS = 100


def sample(out_dir: Path) -> int:
    records = load(SOURCE)
    keys = _key(records)
    with_complication = set(keys[records["had_complication"]])
    others = [k for k in dict.fromkeys(keys) if k not in with_complication][:OTHER_STAYS]
    chosen = records[keys.isin(with_complication | set(others))]
    out_dir.mkdir(parents=True, exist_ok=True)
    n = 0
    for kind, resources in fhir_export.to_resources(chosen).items():
        for r in resources:
            (out_dir / f"{kind}-{r['id']}.json").write_text(json.dumps(r, indent=1), encoding="utf-8")
            n += 1
    return n


def issues(results) -> list[dict]:
    """Every OperationOutcome issue in the validator's output (one outcome, or a Bundle of them)."""
    found, stack = [], [results]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            if item.get("resourceType") == "OperationOutcome":
                found.extend(item.get("issue", []))
            else:
                stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return found


def message(issue: dict) -> str:
    """The issue's text, without the codes it lists, so one kind of issue counts as one message."""
    text = issue.get("diagnostics") or issue.get("details", {}).get("text") or "(no message)"
    return text.split(" (codes = ")[0]


def report(results: dict) -> tuple[bool, str]:
    found = issues(results)
    by_severity = Counter(i.get("severity", "?") for i in found)
    lines = ["## FHIR validation (US Core)", "",
             "| Severity | Count |", "|---|---|"] + [f"| {s} | {n} |" for s, n in sorted(by_severity.items())]
    for severity in ("fatal", "error", "warning"):
        messages = Counter(message(i) for i in found if i.get("severity") == severity)
        if messages:
            lines += ["", f"### {severity.title()}s by message", "", "| Count | Message |", "|---|---|"]
            lines += [f"| {n} | {m[:300].replace('|', '/')} |" for m, n in messages.most_common(40)]
    ok = not (by_severity["fatal"] or by_severity["error"])
    return ok, "\n".join(lines) + "\n"


def main(argv):
    if len(argv) == 2 and argv[0] == "sample":
        print(f"Wrote {sample(Path(argv[1])):,} resources to {argv[1]}")
        return 0
    if len(argv) == 2 and argv[0] == "report":
        ok, text = report(json.loads(Path(argv[1]).read_text(encoding="utf-8")))
        print(text)
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
                f.write(text)
        return 0 if ok else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
