# AURUM - plan and real state

Last update: 2026-12-17.

## Milestones

| # | Milestone | State |
|---|---|---|
| 1 | Three synthetic workbooks -> SQLite -> balances -> CLI report -> traceability, with tests and README | **Done** (see "Milestone 1 evidence") |
| 2 | 30 workbooks, column variants, import history, anomaly handling and review trail, reconciliation; then measure the import of 300 workbooks on a separate data set | **Done** (see "Milestone 2 evidence") |
| 3 | FastAPI + Pydantic API, Streamlit dashboard (Overview, Projects, Import history, Exceptions, Reports), filters, drill-down to the Excel source, CSV exports for Power BI and an indicator dictionary | Planned |
| 4 | Local assistant (Ollama, Qwen3 8B by default, configurable) with read-only, validated tools; reference questions EN/FR; accuracy measured on amounts and sources | Planned |
| 5 | End-to-end tests, documentation, limits, 5-minute demo script, authentic screenshots | Planned |

## Milestone 1 evidence

- Reference case reproduced: portfolio 15,000.00 EUR budget, 13,000.00 retained,
  2,000.00 balance, 86.67 % utilization; project B overrun 500.00; project C rate n/a.
- An exact duplicate (project A) and an invalid amount (project B) are stored, explained
  and excluded from totals.
- Second import: all files `unchanged`, no row added, same totals.
- Provenance: `aurum trace AGR-SN-001 EXP-A-002` -> file, SHA-256, `Expenses` row 3,
  original cells A3:G3, batch and decision.
- Reconciliation: rows in each Excel sheet = rows stored = sum of decisions; report
  figures = accepted amount of each active file (two independent queries).
- Tests: 92 pytest tests pass on Windows 10 (Python 3.13.18) and on Ubuntu under WSL
  (Python 3.12.3); Ruff lint and format clean.
- Generated workbooks are byte-identical on Windows and Ubuntu (golden SHA-256 test).

## Milestone 2 evidence

- `aurum generate --profile portfolio`: 30 workbooks in 4 layouts (standard English,
  French with title rows, alternative English, re-ordered columns), each with a Budget
  sheet; 12 anomaly kinds injected 4 times each; one project in five left clean.
- The generator writes a manifest of expected results, computed without the import
  rules. Tests compare the import with it: budgets, retained expenses, row decisions and
  every (Excel row, rule code) pair match exactly for the 30 projects.
- New: budget lines (must add up to the approved budget), human review of pending rows
  (`aurum review`), exceptions with effect and proposed action (`aurum exceptions`),
  comparison before replacement (`aurum compare`), project sheet (`aurum project`),
  documents charged to several projects, budget overruns.
- Measurement on a separate set (`aurum generate --profile scale`, seed 20260303):
  300 workbooks, 5,261 expense rows, 8.9 MB.

  | Machine | Run 1 | Run 2 | Run 3 | Checks |
  |---|---:|---:|---:|---|
  | Windows 10, AMD Family 23 Model 113, 12 logical CPUs, Python 3.13.18, project on drive G: | 8.28 s | 7.53 s | 9.10 s | OK (300 imported, reconciliation and cross-check OK) |

  Peak Python memory during one extra run with `tracemalloc` (which slows the run to
  21.8 s): 15 MB. This covers Python allocations only, not the whole process.
  These figures describe these synthetic files (about 17 rows each) on this machine
  only; real workbooks with more rows, formatting or formulas will differ.

## Adversarial review of milestone 1

A multi-agent review (finance, import integrity, security/privacy, test quality; each
followed by an independent verifier that tried to refute the findings) reported 48
findings: 45 confirmed, 2 plausible, 1 refuted. Fixed, each with a test:

- a single bad file (huge amount, unreadable file, merged cells) crashed the whole batch;
- amounts were unbounded (decimal and 64-bit overflow);
- with `--replace`, two versions of a project in one folder were resolved by file-name order;
- letter case in project ids and expense references allowed double counting;
- a replacement overwrote the previous budget (now kept in `project_version`);
- the per-file reconciliation could never fail (now compares the Excel row count);
- text amounts were rounded by the float tolerance; non-ASCII digits were accepted;
- formulas without a calculated value, hidden rows and unlabelled columns were invisible;
- `clean()` let Unicode direction overrides reach the terminal;
- `generate` could overwrite an edited workbook silently;
- weak tests (macro test passing for the wrong reason, untested pending rows).

Deferred, documented as limits: the content of a conflicting version is not stored for
comparison (a `diff` command is planned with the review trail in milestone 2); file paths
are stored as typed.

## Decisions taken (and why)

| Decision | Reason | Revisit when |
|---|---|---|
| Integer cents in SQLite, `Decimal` for ratios | Exact sums, no float drift; SQLite has no exact decimal type | Multi-currency with FX rates (needs rate + date + source) |
| SQLAlchemy **Core**, no ORM | SQL stays visible and explainable; parameterised queries by construction | Never required; ORM only if the model grows a lot |
| `argparse`, no CLI framework | No extra dependency for six commands | If the CLI grows significantly |
| pandas not added yet | Not needed for three workbooks; openpyxl gives exact cell positions | Milestone 2-3 (column variants, exports) if it simplifies code |
| One transaction per file | A failing file never leaves half its rows behind; other files continue | - |
| Changed version = `conflict` until `--replace --reason` | A modified workbook must never be added silently | Milestone 2 may add a review screen |
| `REFERENCE_REUSED` puts **both** rows in pending | No basis to choose which one is right | When a review workflow exists |
| Missing supporting document = pending (not counted) | Unsupported expenses are typically ineligible in grant audits | If the organisation's rule differs (configurable rule set) |
| Reproducible `.xlsx` stored uncompressed, fixed zip metadata | Same SHA-256 on every OS, so file identity is stable in tests and demos | - |
| Python >= 3.12 | Works with Ubuntu 24.04 system Python and the uv-managed 3.13 on Windows | - |
| Several versions of one project in a batch = conflict for all | The file-name order must never decide which version wins | - |
| Project ids normalised to upper case, references compared case-insensitively | Letter case must never create a second project or hide a duplicate | - |
| Size limits (20 MB, 50 columns, 100,000 rows, 100 bn per amount) | Protects against malicious files and keeps sums inside 64-bit integers | Milestone 2 measurements |
| Workbooks parsed twice (values, then formulas) | A formula never calculated by Excel must not look like an empty cell | If the 300-file measurement shows it matters |
| CLI output ASCII only | Works in any Windows console code page | UI milestone |

## Known limits (milestone 1)

- Grants in EUR only; other currencies are isolated (pending), projects in another
  currency are rejected.
- Formula cells are read through their cached value; a formula never calculated by Excel
  is rejected with an explicit reason, and its text is kept in the provenance.
- All files of a batch are loaded in memory before storing (needed to detect several
  versions of a project); to be measured with 300 files.
- No schema migration tool: delete the database after a schema change.
- The content of a conflicting version is not stored, so it cannot be compared yet.
- No manual validation of pending rows yet (planned with a logged review trail).
- No period filter yet: budgets are for the whole project duration.
- Performance not measured yet: no claim is made before the 300-file measurement.

## Next step (written at the end of milestone 1)

Milestone 2: generate 30 workbooks with column-name variants and the full list of
injected anomalies (duplicates, out-of-period dates, invalid amounts, unexpected currency,
missing document, unknown reference, overrun), add the review trail for pending rows, then
build a separate 300-workbook data set and measure the import time.
