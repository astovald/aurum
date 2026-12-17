# AURUM - plan and real state

Last update: 2026-12-17. Everything below was run on the development machine unless
stated otherwise; nothing is claimed without a test or a command output behind it.

## Milestones

| # | Milestone | State |
|---|---|---|
| 1 | Three synthetic workbooks -> SQLite -> balances -> CLI report -> traceability, with tests and README | **Done** |
| 2 | 30 workbooks, column variants, import history, anomaly handling and review trail, reconciliation; measurement of 300 workbooks on a separate data set | **Done** |
| 3 | Read-only FastAPI API, Streamlit dashboard (Overview, Projects, Import history, Exceptions, Reports), filters, drill-down to the Excel source, CSV exports for Power BI, indicator dictionary | **Done** (Power BI recipe not tested in Power BI Desktop) |
| 4 | Local assistant (Ollama, `qwen3:8b` by default, configurable), read-only validated tools, reference questions EN/FR, accuracy measured | **Done** (see docs/ASSISTANT.md) |
| 5 | End-to-end tests, documentation, limits, five-minute demo script, authentic screenshots | **Done** |

## Evidence

### Tests

- The full pytest suite passes on Windows 10 (Python 3.13.18) and on Ubuntu under WSL
  (Python 3.12.3): 306 tests on both, at commit 905712e.
- Ruff lint and format are clean.
- Generated workbooks are byte-identical on Windows and Ubuntu (golden SHA-256 tests
  for the 3 reference files and for the 30-file portfolio).

### Milestone 1 - reference case

Portfolio 15,000.00 EUR budget, 13,000.00 retained, 2,000.00 balance, 86.67 %
utilization; project B overrun 500.00; project C rate n/a. The exact duplicate and the
invalid amount are stored, explained and excluded. A second import changes nothing.
`aurum trace AGR-SN-001 EXP-A-002` gives file, SHA-256, `Expenses` row 3, original cells.

### Milestone 2 - portfolio, reviews, measurement

- 30 workbooks in four layouts, each with a Budget sheet; 12 anomaly kinds injected 4
  times each; one project in five left clean.
- The generator's manifest, computed without the import rules, is the test oracle:
  budgets, retained expenses, row decisions, every (Excel row, rule code) pair, budget
  line usage and documents counted twice all match for the 30 projects.
- Measurement on a separate set (`aurum generate --profile scale`, seed 20260303):
  300 workbooks, 5,291 expense rows, 8,652,201 bytes, final code (commit 3735477):

  | Machine | Run 1 | Run 2 | Run 3 | Checks |
  |---|---:|---:|---:|---|
  | Windows 10, AMD Family 23 Model 113, 12 logical CPUs, Python 3.13.18, project on drive G: | 7.60 s | 9.17 s | 7.67 s | OK (300 imported, reconciliation and independent recomputation OK) |

  Peak Python memory in one extra run with `tracemalloc` (which slows it to 22.4 s):
  14 MB, Python allocations only. These synthetic files hold about 18 rows each; real
  workbooks with more rows, formatting or formulas will differ. No other claim is made.

### Milestone 3 - API, dashboard, exports

- `service.py` is the single read layer used by the CLI, the API, the dashboard, the
  exports and the assistant. Tests check that the API, the exports and the dashboard
  show the same figures as `service.portfolio` for the same Scope (period and filters).
- Exports neutralise formula injection (`=`, `+`, `-`, `@` prefixed with a quote) and
  write `export_manifest.json` (scope, data version, totals, row counts, SHA-256).
- The dashboard was run for real and captured with headless Chrome
  (`scripts/capture_screenshots.py`): `docs/screenshots/01` to `06`.
  `07-ask-aurum-llm-answer.jpg` captures a real `qwen3:8b` answer in the dashboard.

### Milestone 4 - assistant

Offline mode 10/10 on the reference questions. Real `qwen3:8b` runs (Ollama 0.40.19,
NVIDIA GeForce RTX 5070 12 GB): 7/10, 7/10, 9/10, then 8/10 in the four later runs
(including the final code, twice). Every verified figure was exact from run 3 on; the
remaining failures are a missing expense reference in one correct explanation and one
ambiguous question answered instead of clarified (details in docs/ASSISTANT.md). The
fixes were guided by these same ten questions, so the scores are optimistic.

## Adversarial reviews

Each milestone was reviewed by parallel reviewers (finance, import, security/privacy,
tests), each followed by an independent verifier asked to refute the findings.

- **Milestone 1**: 48 findings, 45 confirmed. Fixed with tests: a bad file crashed the
  batch; unbounded amounts; `--replace` resolved by file-name order; letter case allowed
  double counting; replacement overwrote the previous budget; a reconciliation that could
  not fail; text amounts rounded; formulas, hidden rows and unlabelled columns invisible;
  Unicode direction overrides on the terminal; silent overwrite by `generate`.
- **Milestone 2**: 45 findings, 43 confirmed. Fixed with tests: a review could accept a
  foreign-currency row into EUR totals (now refused, and totals only count rows in the
  project currency); the cross-check reused the report query (now an independent Python
  recomputation); budget lines did not add up when a row was accepted off-line (now an
  "(unallocated)" line); the same invoice twice in one project was not detected;
  placeholders such as `N/A` counted as supporting documents; totals rows were imported as
  expenses; a misnamed Budget sheet was ignored silently; `compare` hid changes on
  duplicated references, rows without reference, budget lines and dropped reviews; exit
  codes hid rejected files and errors; a mistyped `--db` created an empty database.
- **Milestones 3-5** (final review): 46 findings, 43 confirmed or plausible, 3 refuted.
  Fixed with tests: `aurum --help` crashed; Ask Aurum kept showing figures computed on
  old data or other filters (now withdrawn); the assistant ignored the sidebar filters it
  displayed (now applied to every tool call); the "no answer without data" guard ignored
  failed tool calls; the number check missed currency-first amounts, "million", wrong
  signs and wrong units; the write guard refused ordinary read questions; the offline
  router let a previously selected project take over portfolio questions and missed
  countries, rejected/duplicate rows and rankings (new `list_projects` tool); session
  context sat in a system message; the API answered any Host header (DNS rebinding) and
  accepted unbounded identifiers; `api` and `dashboard` created an empty database on a
  mistyped path; Streamlit's own "Download as CSV" on tables was not protected against
  formulas; uploads kept unsafe names; a typed folder was read file by file before any
  check; undated rows were treated differently by lists and counts under a period;
  documents counted twice disappeared under a filter; the indicator doc drifted from the
  code; the documented 9/10 was not reproducible (now reported as measured).

## Decisions taken (and why)

| Decision | Reason | Revisit when |
|---|---|---|
| Integer cents in SQLite, `Decimal` for ratios | Exact sums, no float drift | FX conversion (rate, date and source needed) |
| SQLAlchemy **Core**, no ORM | SQL stays visible and explainable; parameterised by construction | If the model grows a lot |
| One read layer (`service.py`) with Pydantic models | A screen, its export, the API and the assistant cannot disagree | - |
| Dashboard calls the core in-process (not through the API) | One process to start for the demo; same functions as the API, so same figures | Multi-user deployment |
| API read-only, 127.0.0.1 by default | Writes keep their audit trail through CLI/dashboard; nothing exposed | Authentication and roles exist |
| Append-only history, one mutable pointer per project | Every past figure can be rebuilt | - |
| Changed version = conflict until `--replace --reason`; several versions in one batch = conflict for all | A modified workbook is never added silently; file-name order never decides | Review screen for conflicts |
| Only pending rows can be reviewed; rows in another currency never accepted | Wrong data is fixed at the source; currencies are never added | Per-donor rules |
| Totals count accepted rows **in the project currency** only | Second guard against currency mixing | FX support |
| Independent Python recomputation for the cross-check | A shared query would hide a shared mistake | - |
| Explicit alias lists for layouts, never guessing from content | Predictable, explainable recognition | More real layouts |
| Size limits (20 MB, 50 columns, 100,000 rows, 500 budget lines, 100 bn per amount) | Malicious files; sums inside 64-bit integers | Real-world measurements |
| Workbooks parsed twice (values, then formulas) | A formula never calculated must not look empty | If measurement shows it matters |
| Assistant: tools only, figures from tools, text checked, offline fallback | A model never becomes a source of figures | Larger models, held-out evaluation |
| Python >= 3.12 | Ubuntu 24.04 system Python and uv-managed 3.13 on Windows | - |

## Known limits

- Grants in EUR only; no FX; no commitments, guarantees or loans.
- One local user; no authentication or roles; the API is read-only and local; the
  dashboard writes (imports, reviews) without login. Not for a shared server as is.
- The API refuses foreign Host headers; Streamlit has no such check, so the dashboard
  relies on listening on 127.0.0.1 only (DNS rebinding remains a theoretical risk for a
  local browser session).
- SQLite and no schema migration tool: delete the database after a schema change.
- Reviews do not carry over to a replacement version (the comparison counts them).
- Amount formats: text amounts with a comma (`1.234,50`) are rejected, never guessed.
- All files of a batch are loaded in memory before storing (measured fine at 300 small
  files only).
- Cross-file duplicates are detected only with the same supplier, document and amount.
- The Power BI recipe was written from the CSV structure and not tested in Power BI
  Desktop; no PBIX file exists.
- Assistant: 10 reference questions only, and the fixes were guided by them; one
  remaining real-model failure (ambiguous question answered instead of clarified);
  answers in LLM mode take several seconds and depend on the GPU; the model's text is
  shown as plain text, so its Markdown marks (`**`) appear as such.
- Dashboard: on narrow screens (about 800 px) large amounts wrap inside the metric
  cards; the file-upload path of the import page has no automated test (Streamlit's
  test harness cannot drive uploads).
- All measurements and screenshots come from synthetic data on one machine.

## Next steps (possible)

- A held-out set of assistant questions to measure generalisation honestly.
- Test the Power BI recipe in Power BI Desktop and add screenshots.
- PostgreSQL, authentication and roles, scheduled imports, for a shared deployment.
- FX support with dated, sourced exchange rates.
