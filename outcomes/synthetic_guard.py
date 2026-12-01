"""Synthetic-only guard: decide whether a file is this project's synthetic data.

Every file the synthetic generator writes carries a marker column with one fixed
value on every row, and uses only the generator's three fictional hospital names.
The data-check Lambda refuses (and deletes) any upload that fails this check, and
CI refuses any committed CSV that fails it.

What it is and isn't: it reliably catches the realistic mistake, uploading the
real discharge export instead of the synthetic one, because the real export has
no marker column and real hospital names. It is not proof: anyone can add the
column to a real file on purpose. The rule that real data is never uploaded is
a rule for people; this is the safety net for accidents.

FHIR NDJSON (docs/fhir-design.md) has its own check, `check_ndjson`: every
resource must carry the synthetic tag in `meta.tag`, and nothing in it may look
like a real person or hospital. `check()` stays CSV-only, so the data-check
Lambda's behaviour doesn't change until it is deliberately taught NDJSON.

Standard library only (no pandas), so it runs before anything is installed and
reads the file without ever building a data frame from it. Reasons are fixed
strings and never include a value from the file.
"""

import csv
import json
from collections.abc import Iterable
from pathlib import Path

MARKER_COLUMN = "Synthetic Marker"
MARKER_VALUE = "SYNTHETIC - NOT REAL PATIENT DATA"
HOSPITAL_COLUMN = "Hospital"
# Must match outcomes.synthetic.HOSPITALS (a test checks this)
FICTIONAL_HOSPITALS = frozenset({"Hospital A", "Hospital B", "Hospital C"})

NOT_CSV = "not a CSV file"
NOT_TEXT = "not readable as UTF-8 text"
NO_MARKER_COLUMN = "no synthetic marker column"
ROW_WITHOUT_MARKER = "a row without the synthetic marker"
NO_HOSPITAL_COLUMN = "no Hospital column"
NON_FICTIONAL_HOSPITAL = "a hospital that is not one of the synthetic dataset's fictional hospitals"
UNREADABLE = "not readable as CSV"


def check(path: Path | str) -> str | None:
    """None if the file looks like this project's synthetic data, else the reason it doesn't.

    The marker must be in the first row's headers (the synthetic file has no
    preamble rows), and every non-blank row must carry the marker value and a
    fictional hospital name.
    """
    path = Path(path)
    if path.suffix.lower() != ".csv":
        return NOT_CSV
    try:
        with path.open(newline="", encoding="utf-8-sig") as f:
            reader = csv.reader(f)
            headers = [h.strip() for h in next(reader, [])]
            if MARKER_COLUMN not in headers:
                return NO_MARKER_COLUMN
            if HOSPITAL_COLUMN not in headers:
                return NO_HOSPITAL_COLUMN
            marker, hospital = headers.index(MARKER_COLUMN), headers.index(HOSPITAL_COLUMN)
            for row in reader:
                if not any(cell.strip() for cell in row):
                    continue   # blank line
                if len(row) <= marker or row[marker].strip() != MARKER_VALUE:
                    return ROW_WITHOUT_MARKER
                if len(row) <= hospital or row[hospital].strip() not in FICTIONAL_HOSPITALS:
                    return NON_FICTIONAL_HOSPITAL
    except UnicodeDecodeError:
        return NOT_TEXT
    except csv.Error:
        return UNREADABLE
    return None


# --- FHIR R4 NDJSON (docs/fhir-design.md) -------------------------------------------------------
# Each rule below is small and separate, so a browser copy of the guard can mirror it one to one.

FHIR_BASE = "https://dito-84.github.io/hip-knee-replacement-outcomes-dashboard/fhir"
TAG_SYSTEM = f"{FHIR_BASE}/CodeSystem/data-origin"
TAG_CODE = "synthetic"
PATIENT_ID_SYSTEM = f"{FHIR_BASE}/sid/patient"
PROVIDER_ID_SYSTEM = f"{FHIR_BASE}/sid/provider"
RESOURCE_TYPES = frozenset({"Patient", "Encounter", "Procedure", "Condition", "Organization"})

MAX_LINE_BYTES = 64 * 1024   # one resource per line; the generator's are well under 2 KB
MAX_DEPTH = 12               # nesting of objects and lists in one resource

NOT_NDJSON = "not an NDJSON file"
NO_RESOURCES = "no FHIR resources"
LINE_TOO_LONG = "a line longer than the limit for one resource"
UNREADABLE_JSON = "a line that is not a JSON object"
TOO_DEEP = "a resource nested deeper than the limit"
NOT_ALLOWED_TYPE = "a resource type the synthetic dataset doesn't use"
RESOURCE_WITHOUT_TAG = "a resource without the synthetic tag"
PATIENT_WITH_NAME = "a patient with a name"
FOREIGN_PATIENT_ID = "a patient identifier from outside the synthetic dataset"
FOREIGN_IDENTIFIER = "an identifier from outside the synthetic dataset"
NON_FICTIONAL_ORGANIZATION = "an organization that is not one of the synthetic dataset's fictional hospitals"
FREE_TEXT = "free text the synthetic dataset doesn't use (a narrative, a note or a reference display)"


def _depth(value) -> int:
    """Nesting depth of a parsed JSON value, without recursion."""
    deepest, stack = 0, [(value, 1)]
    while stack:
        item, depth = stack.pop()
        if isinstance(item, dict | list):
            deepest = max(deepest, depth)
            children = item.values() if isinstance(item, dict) else item
            stack.extend((child, depth + 1) for child in children)
    return deepest


def _has_free_text(resource: dict) -> bool:
    """Narrative, notes and reference displays are where real exports carry names; the generator writes none."""
    if "text" in resource or "note" in resource:
        return True
    stack = [resource]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            if "reference" in item and "display" in item:
                return True
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


def _has_foreign_identifier(resource: dict) -> bool:
    """Any identifier anywhere (a visit number, a reference by identifier) outside the project's systems."""
    stack = [resource]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            found = item.get("identifier")
            if found is not None:
                for ident in found if isinstance(found, list) else [found]:
                    system = ident.get("system") if isinstance(ident, dict) else None
                    if not (isinstance(system, str) and system.startswith(f"{FHIR_BASE}/sid/")):
                        return True
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


def _has_synthetic_tag(resource: dict) -> bool:
    meta = resource.get("meta")
    tags = meta.get("tag") if isinstance(meta, dict) else None
    return isinstance(tags, list) and any(
        isinstance(t, dict) and t.get("system") == TAG_SYSTEM and t.get("code") == TAG_CODE for t in tags)


def _identifier_systems(resource: dict) -> list:
    identifiers = resource.get("identifier", [])
    if not isinstance(identifiers, list):
        return [None]
    return [i.get("system") if isinstance(i, dict) else None for i in identifiers]


def _patient_problem(patient: dict) -> str | None:
    # A name is allowed only as a data-absent placeholder (US Core us-core-6): an extension, nothing else
    names = patient.get("name", [])
    for name in names if isinstance(names, list) else [names]:
        if not isinstance(name, dict) or set(name) - {"extension"}:
            return PATIENT_WITH_NAME
    if any(system != PATIENT_ID_SYSTEM for system in _identifier_systems(patient)):
        return FOREIGN_PATIENT_ID
    return None


def _organization_problem(org: dict) -> str | None:
    # A hospital is named and fictional; a readmitting provider has only the project's identifiers.
    # Either way, every identifier must be the project's, and it needs a name or an identifier.
    systems = _identifier_systems(org)
    if "name" in org and not (isinstance(org["name"], str) and org["name"] in FICTIONAL_HOSPITALS):
        return NON_FICTIONAL_ORGANIZATION
    if any(system != PROVIDER_ID_SYSTEM for system in systems) or ("name" not in org and not systems):
        return NON_FICTIONAL_ORGANIZATION
    return None


def _refuse_constant(name):
    raise ValueError("NaN and Infinity aren't JSON")   # json.loads accepts them by default


def check_resource(resource) -> str | None:
    """None if one parsed resource passes, else the reason it doesn't."""
    if not isinstance(resource, dict):
        return UNREADABLE_JSON
    if _depth(resource) > MAX_DEPTH:
        return TOO_DEEP
    kind = resource.get("resourceType")
    if not isinstance(kind, str) or kind not in RESOURCE_TYPES:
        return NOT_ALLOWED_TYPE
    if not _has_synthetic_tag(resource):
        return RESOURCE_WITHOUT_TAG
    if _has_free_text(resource):
        return FREE_TEXT
    problem = {"Patient": _patient_problem, "Organization": _organization_problem}.get(kind)
    if problem and (reason := problem(resource)):
        return reason
    if _has_foreign_identifier(resource):
        return FOREIGN_IDENTIFIER
    return None


def check_ndjson_lines(lines: Iterable[bytes | str]) -> str | None:
    """None if every resource in the lines passes, else the first reason one doesn't.

    Takes lines rather than a path, so the same check can run on an S3 object's body.
    Blank lines are skipped; a file with no resources is refused.
    """
    seen = 0
    for line in lines:
        raw = line if isinstance(line, bytes) else line.encode("utf-8")
        if len(raw) > MAX_LINE_BYTES:
            return LINE_TOO_LONG
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return NOT_TEXT
        if not text.strip():
            continue
        try:
            resource = json.loads(text, parse_constant=_refuse_constant)
        except (ValueError, RecursionError):   # never the message: it can quote the line
            return UNREADABLE_JSON
        reason = check_resource(resource)
        if reason:
            return reason
        seen += 1
    return None if seen else NO_RESOURCES


def check_ndjson(path: Path | str) -> str | None:
    """None if the file is this project's synthetic FHIR NDJSON, else the reason it isn't."""
    path = Path(path)
    if path.suffix.lower() != ".ndjson":
        return NOT_NDJSON

    def lines():
        # Reads in bounded chunks, so one enormous line is refused without being held in memory
        with path.open("rb") as f:
            while True:
                line = f.readline(MAX_LINE_BYTES + 1)
                if not line:
                    return
                yield line

    return check_ndjson_lines(lines())
