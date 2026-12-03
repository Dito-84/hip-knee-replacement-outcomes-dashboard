# FHIR R4 input: design note (part 1)

**Status: built** (December 2026): the guard (PR #50), the Bulk writer and US Core validation (PR #51), and the reader with the round-trip tests (PR #54). This note was written before the code, and each PR recorded here what it measured and found. Designed but not built, on purpose: accepting FHIR uploads on AWS, a test against AWS HealthLake, and FHIR on the upload page (see "Not built" below).

## What it adds, and what it doesn't change

The dashboard reads one discharge-level CSV. This adds a second input: the same synthetic surgeries as FHIR R4 resources in NDJSON, the format FHIR Bulk Data exports use. Everything else stays as it is: the CSV is the default input, its loader, stay key and tests are unchanged, and every measure is computed by the same code.

## Design rules

Each rule removes a way the two inputs could quietly disagree.

1. **One shared measure path.** `outcomes/fhir.py` produces the same per-record table `load()` produces, with the same columns and types. `build_stays`, the quality checks and every measure run on it unchanged. There's no second implementation of any measure to drift from the first.
2. **Lossless both ways, or refuse.** Every CSV column has exactly one place in FHIR, and the writer refuses a record it can't represent exactly (for example, a "same hospital" readmission that names another provider), and any file holding a value the loader couldn't read. The main test runs CSV → FHIR → records and compares the result with `load()` on the CSV.
3. **Nothing invented.** If the source doesn't say it, the FHIR doesn't either. No laterality, no sex, no diagnosis codes the data doesn't have, no names. Where a profile requires an element the data lacks, it gets FHIR's standard "unknown" or data-absent value, not a made-up one.
4. **Links are stated, not inferred.** Which stay a complication belongs to is written into each resource. The reader never pairs a complication with a stay by matching patients or dates.
5. **Measure logic stays out of the data.** The complication windows (7, 30 and 90 days) come from the source file's complication records, as they do today. The FHIR doesn't encode them, and the reader doesn't re-derive them from dates.
6. **The reader refuses to guess.** It applies the loader's rules from PR #44: anything it can't read exactly is an error with a fixed-text reason, never a default.
7. **Synthetic on every resource.** Every resource carries the synthetic tag, and the guard refuses a file in which any resource lacks it.
8. **Bulk Data layout is the format.** The writer produces what a FHIR Bulk Data `$export` produces: one NDJSON file per resource type (`Patient.ndjson`, `Encounter.ndjson`, and so on) and a manifest in the shape of the export's completion response, listing each file and its type. The reader takes that file set, so the same code reads the writer's output and a real server's export (the HealthLake test in part 2). A single file with mixed resource types exists only if the upload size measurements call for it, as an upload format converted from the Bulk layout, never as the canonical one.

## The stay key

**Decision:** keep the existing stay key (hospital, birth date, admission date, discharge date) for the measures, and make the reader refuse a file where two index Encounters would share a key.

`Encounter.id` is each stay's identity in FHIR, and it's generated from that same key (a `uuid5`), so the two inputs give every stay the same identity. Keying the measures on `Encounter.id` instead would mean changing `build_stays`, which every measure depends on, to fix a collision the synthetic data can't produce. Refusing the collision keeps the measure code untouched and makes the limit explicit. If FHIR ever becomes the main input, switching the key is a separate change with its own test.

`Patient.id` isn't a stay key. One patient can have several stays, and nothing in the measures depends on patient identity, because complications are linked to their stay directly (rule 4). In the synthetic data every stay has its own patient. The reader tests still include a made-up patient with two stays.

## Resources

| Resource | One per | Required content |
|---|---|---|
| `Organization` | Fictional hospital | `name`. A readmitting provider at another hospital isn't a resource: the readmission refers to it by identifier, in the project's own system |
| `Patient` | Stay (synthetic data) | `birthDate`; `deceasedDateTime` if the patient died; required US Core elements as "unknown" (see the US Core section) |
| `Encounter` (index stay) | Surgery | `period` (admission, discharge), `serviceProvider`, `subject`, the exclusion extensions |
| `Procedure` | THA or TKA performed (a bilateral TKA is two) | `code`, `subject`, `encounter`, `performedPeriod` (the index stay's dates: the surgery happened during it, by definition) |
| `Encounter` (complication readmission) | Stay, date and provider | `period.start` (the readmission date), `serviceProvider` if known, `subject`; status `unknown`, since the data doesn't say how it ended |
| `Condition` | Complication record | Outcome code, `subject`, the index-stay extension, `encounter` where it was found, the COVID extension |

Encounters use the inpatient class and a `type` from the project's own code system (`index-stay` or `complication-readmission`), so the reader never infers which kind an Encounter is.

## Column mapping

| CSV column | FHIR | Kind | Notes |
|---|---|---|---|
| Hospital | `Encounter.serviceProvider` → `Organization.name` | Standard | Fictional names only; the guard checks them |
| Measure | Not carried | — | A constant label, not data about the stay. The reader leaves it blank and the comparison test skips it, saying so |
| Beneficiary DOB | `Patient.birthDate` | Standard | |
| Admission / discharge date of index stay | Index `Encounter.period.start` / `.end` | Standard | Dates only, no times, so nothing is invented |
| Additional complication record | Not carried | Derived | Each complication is its own Condition. The reader marks the first Condition of each stay (by `Condition.id`) as the primary record. The test compares how many records each stay has, not which one is first |
| Complication excluded due to COVID-19 | Extension on `Condition` (`covid-excluded`, boolean) | Extension | A fact the source states, with no FHIR element for it |
| Inclusion/exclusion indicator | Extension on index `Encounter` (`cms-cohort-status`, string) | Extension | The source's text, kept as is |
| Number of TKAs / THAs | Count of `Procedure`s by code | Standard | 0, 1 or 2 of each |
| Patient had a complication | Not carried | Derived | Yes if the stay has at least one Condition |
| Excluded | Extension on index `Encounter` (`cms-excluded`, boolean) | Extension | Kept separate from the indicator, because a real export can disagree with itself, and the quality checks should still see that |
| Complication | `Condition.code`, project code system | Standard element, project codes | The 8 outcome types of the CMS measure, Death included (see below) |
| Complication occurred during index stay | `Condition.encounter` | Convention | Index Encounter = during the stay; a readmission Encounter or none = after discharge |
| Admit date for complication | Readmission `Encounter.period.start`, via `Condition.encounter` | Standard | |
| Death date | `Condition.onsetDateTime` on the Death Condition, and `Patient.deceasedDateTime` | Standard | The reader errors if the two disagree |
| Readmission to same hospital | Derived: readmission `serviceProvider` is the index stay's | Derived | Lossless only if the source is consistent; the writer refuses when it isn't |
| Provider ID of readmitting hospital | Readmission `Encounter.serviceProvider.identifier` (a reference by identifier), project identifier system | Standard element, project system | Never the CMS certification number system: the synthetic IDs are 6 digits starting with 10, a pattern real certification numbers also use |
| Synthetic marker | `meta.tag` on every resource | Standard | See "Telling it apart from real data" |

## Decisions and why

**Procedure codes: CPT 27447 (TKA) and 27130 (THA).** They're the standard codes for these procedures and they don't encode laterality, which the data doesn't have. ICD-10-PCS, which the CMS measure uses on inpatient claims to select its cohort, does encode left vs right, so using it would mean making up a side for every surgery (rule 3). The measure crosswalk's FHIR column says this too. CPT descriptors are licensed by the AMA, so `display` is left out and the codes appear without their official text.

**Complication codes: the project's own code system.** The data names the measure's outcome types (AMI, pneumonia, and so on), not diagnoses. Mapping them to ICD-10-CM or SNOMED CT would mean choosing a specific diagnosis the data doesn't record. US Core binds `Condition.code` extensibly, so the validator should report a warning here rather than an error. The warning is expected and is recorded, not suppressed.

**Death is a Condition and is on Patient too.** In this measure, death is one of the complication outcomes: it belongs to a stay, it can be COVID-excluded, and it counts as during or after the stay. `Patient.deceasedDateTime` alone can't hold the stay link or the COVID flag, and deciding from dates which stay a death belongs to would break rule 5. So the Death outcome is a Condition like the others, and `Patient.deceasedDateTime` records the date as well, so that any FHIR consumer sees it. The reader checks that the two agree.

**Linking a complication to its stay: one extension.** FHIR R4 has no element for "the index stay this complication counts against". `Condition.encounter` is where the complication was found, which for an after-discharge complication is the readmission, or nothing at all for a death after discharge. A `index-stay` reference extension on every Condition states the link (rule 4). The reader errors if it's missing or points to anything other than an index Encounter.

**Extensions: four, in one place.** `index-stay`, `covid-excluded`, `cms-excluded` and `cms-cohort-status`, all under `https://dito-84.github.io/hip-knee-replacement-outcomes-dashboard/fhir/StructureDefinition/`. Each one exists only because R4 has no element for a fact the source states. Part 2 publishes their definitions at those addresses.

## US Core

Resources are checked against US Core with the official HL7 validator, in CI only (pinned by version and SHA-256, US Core version pinned). Required elements the data doesn't have:

- **Patient name:** the US Core constraint us-core-6 allows a data-absent-reason extension in place of a name, so there's no name, fake or otherwise. The validator run confirms this against the pinned version.
- **Patient gender:** required; the source doesn't record sex, so it's `unknown`.
- **Patient identifier:** required; a project identifier system with the Patient's id as the value.
- **Condition category:** `encounter-diagnosis`, the profile `us-core-condition-encounter-diagnosis`.
- **Encounter type:** the project's `index-stay` or `complication-readmission`; class `IMP` (inpatient).

**First run (PR #51):** HL7 validator 7.0.8 against US Core 9.0.0, on every stay with a complication plus 100 without (914 resources): **no errors**. The 1,830 warnings are all of four expected kinds, each a consequence of a decision above, not a defect:

| Warning | Count | Why it's expected |
|---|---|---|
| No narrative (dom-6, best practice) | 914 | The guard refuses narratives, because that's where real exports carry names |
| Project code system not found (encounter type, complication outcome) | 458 | They're the project's own codes. Part 2 publishes their definitions |
| A VSAC value set for Encounter type not found | 321 | The validator runs without a terminology server, by choice (one less outside dependency) |
| Condition code not in US Core Condition Codes | 137 | The binding is extensible: the outcome categories aren't diagnoses, so no SNOMED or ICD-10 code fits |

The validator job isn't a required check, because it downloads the validator and the packages, and an outage shouldn't block merges. Errors fail the job; warnings are counted in its summary.

## Telling it apart from real data

The guard (`synthetic_guard.check_ndjson`, PR #50) is the net for the realistic accident: a real export uploaded or committed in place of the synthetic one. CI runs it on every committed `.ndjson` file. A file passes only if every resource meets all of these:

- It carries `meta.tag` with the project's code system (`…/fhir/CodeSystem/data-origin`) and the code `synthetic`.
- It's one of the five resource types the dataset uses.
- Every identifier in it, including a reference by identifier, uses the project's own systems (`…/fhir/sid/…`), never a hospital's or CMS's.
- It has no narrative (`text`), no `note` and no `display` on a reference, which is where real exports put names.
- A Patient has no name beyond the data-absent placeholder. An Organization is one of the fictional hospitals, or a readmitting provider with only a project identifier.

The guard uses Python's standard library only, reads line by line with a 64 KB line limit and a nesting limit, and refuses anything that doesn't parse, using fixed-text reasons that never quote the file. Like the CSV marker, it catches accidents, not intent: anyone could add the tag to a real file on purpose.

`Encounter.id` and `Patient.id` are generated from birth date and stay dates. That's fine for synthetic data, and it's one more reason the FHIR path must never carry real data: on a real file, those ids could be worked back to the dates by trying every combination.

## What the tests prove (PR #54)

- **The round trip is lossless.** The full synthetic dataset (4,014 records, 4,000 surgeries) written as FHIR and read back gives the same records as `load()` on the CSV, column for column and type for type. The two columns FHIR doesn't carry are the constant `Measure` label and which record of a stay is "additional"; the reader marks the first Condition of each stay (by id) as the primary record, and the test checks that every stay has exactly one, from either input.
- **The dashboard is the same from either input,** for every hospital × procedure × population view: every count and label exactly, and every decimal to within one part in a trillion. The last digits can differ because the rows come back in another order, and adding floating-point numbers in another order rounds differently. In the same row order the two are identical to the last digit, and the test checks that too.
- **The quality checks find the same things** from either input.
- **A server-style export reads the same:** each resource type split across several files with other names, in another order, with `meta.versionId` and `lastUpdated` added.
- **Every refusal has a made-up case** (68 of them across the writer and the reader), and one patient with two stays counts as two surgeries.

## Where FHIR data would live

| | NDJSON files in S3 (this project) | AWS HealthLake | A self-hosted HAPI FHIR server (ECS) |
|---|---|---|---|
| Cost | Pennies on a stack that costs about $1 a month | $0.27 an hour per data store, about $194 a month always on ([pricing](https://aws.amazon.com/healthlake/pricing/)) | Tens of dollars a month for a container, a load balancer, a database and a public IP; not priced in detail |
| What you get | Bulk-format files, read by the same code as the CSV | A managed FHIR API with search, `$export` and SMART on FHIR; HIPAA-eligible | A FHIR server you control and can customize |
| What you run | Nothing new | Nothing: it's managed | Patching, backups, a database, and a public endpoint with no authentication by default |
| Choose it when | The work is batch analytics on exports, as here | Several systems need a live FHIR API | You need server behavior HealthLake doesn't offer |

Files in S3 fit this project: it reads exports and computes measures, nothing queries a FHIR API, and an always-on data store would cost far more than everything else combined.

## Not built, and what each would need

Each was designed for, so adding it means wiring, not redesign. Each was left out to keep the build small and the AWS attack surface unchanged.

| Not built | What it would need |
|---|---|
| FHIR uploads to the data-check Lambda | Route `.ndjson` under `incoming/` through `check_ndjson_lines` and the reader (both take text, so they can read an S3 object directly). Decide the upload unit: the presigned upload takes one file of up to 5 MB, and a Bulk export is several files. Measured (PR #51): the full 4,000-stay dataset is 9.4 MB as FHIR, too big; the 1,003-record clean demo sample is 2.3 MB (17 times its CSV), which fits as one mixed-type file (rule 8). Other options: a higher cap, which grows the abuse budget (20 uploads × the cap per user per day), or a zipped bundle, which means unpacking untrusted archives |
| FHIR on the upload page | The guard's rules in the browser, with the existing Python-vs-browser parity test extended; the rules are small and separate so the port is mechanical |
| Drift check on FHIR uploads | The reference is the raw CSV layout; a FHIR upload would be compared after reading it back to records |
| A test against AWS HealthLake | Import these files into a HealthLake data store, `$export` them, and read the export with `read_bulk` (one afternoon at $0.27 an hour, torn down the same day). The server-style export test above checks the same shape without a server |
