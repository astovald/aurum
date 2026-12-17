# AURUM - Automated Unified Reporting & Utilization Monitoring

> **Synthetic demo data.** AURUM is an independent personal project. The organisation,
> donors, programmes, partners, suppliers and projects it uses are fictional.

AURUM is a local demonstrator for the financial monitoring of international development
projects. It turns a folder of project workbooks (one Excel file per project) into a
consolidated, verifiable view: budget, retained expenses, balance and utilization rate,
with every figure traceable back to its Excel file, sheet and row.

**Current state: milestone 2** - command line; 30-workbook portfolio with known
anomalies, human review trail, exceptions, comparison before replacement, 300-file
measurement. See [docs/PLAN.md](docs/PLAN.md) for
the roadmap and [docs/FINANCE.md](docs/FINANCE.md) for the financial rules.

## What milestone 1 demonstrates

1. Generate three reproducible synthetic workbooks (fixed seed, identical bytes on every OS).
2. Import them into a local SQLite database, keeping batch, file, SHA-256, sheet, row,
   original cell values and the decision taken for every row.
3. Compute balances and utilization with exact integer-cent arithmetic.
4. Print a portfolio report, a per-file reconciliation and the provenance of any expense.
5. Re-import the same files: nothing changes. Import a modified file: it is refused until
   replaced deliberately, with a reason that is logged; the previous version and its
   budget stay in the history.
6. Survive bad input: a corrupt, locked, oversized or malformed file is rejected with a
   reason code, and the rest of the batch is imported.

## Requirements

- [uv](https://docs.astral.sh/uv/) (it installs the right Python by itself).
- Python 3.12 or newer. Tested on Windows 10 (Python 3.13) and Ubuntu under WSL (Python 3.12).
- No GPU, no cloud service, no API key. Nothing listens on the network.

## Quick start - Windows PowerShell

```powershell
uv sync
uv run aurum generate
uv run aurum import data/reference
uv run aurum report
uv run aurum reconcile
uv run aurum trace AGR-SN-001 EXP-A-002
uv run aurum import data/reference
uv run aurum report
uv run pytest -q
```

If uv warns that it cannot hardlink files (cache and project on different drives), run
`$env:UV_LINK_MODE = "copy"` first. To start again from an empty database:
`Remove-Item var/aurum.sqlite`.

## Quick start - Ubuntu (bash)

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh   # only if uv is not installed
uv sync
uv run aurum generate
uv run aurum import data/reference
uv run aurum report
uv run aurum reconcile
uv run aurum trace AGR-SN-001 EXP-A-002
uv run pytest -q
```

To start again from an empty database: `rm var/aurum.sqlite`.

## Expected result

```
Project     Sector                   Country  Cur.     Budget  Retained   Balance  Utilization  Status
AGR-KE-002  Sustainable agriculture  Kenya    EUR    5,000.00  5,500.00   -500.00      110.00%  OVER BUDGET by 500.00 EUR
AGR-SN-001  Sustainable agriculture  Senegal  EUR   10,000.00  7,500.00  2,500.00       75.00%  Within budget
ENE-PE-003  Renewable energy         Peru     EUR        0.00      0.00      0.00          n/a  No budget (rate not computable)

Portfolio EUR (3 projects): budget 15,000.00 EUR | retained 13,000.00 EUR | balance 2,000.00 EUR | utilization 86.67%
  of which overruns: 500.00 EUR (already netted in the balance above)
Rows not in totals (active files): 1 duplicate, 1 rejected. See: aurum reconcile
```

The second `aurum import` reports every file as `unchanged` and the totals stay identical.
`aurum reconcile` ends with `Report vs files: OK for all 3 projects` and exit code 0.

## Commands

| Command | Purpose |
|---|---|
| `aurum generate [--out DIR] [--seed N] [--force]` | Write the synthetic reference workbooks. An existing file with other content is never overwritten without `--force`. |
| `aurum import PATH... [--replace --reason TEXT]` | Import files or folders. `--replace` deliberately replaces the active version of changed projects; the reason is mandatory and logged. |
| `aurum report` | Portfolio report: budget, retained, balance, utilization, status. |
| `aurum reconcile [--batch N \| --all]` | Per-file check (rows in Excel sheet = rows stored = accepted + pending + rejected + duplicate + empty) and report-vs-file cross-check. Exit code 1 on any mismatch. |
| `aurum trace PROJECT_ID REFERENCE` | Where an expense comes from: file, hash, sheet, row, original cells, decision, issues. |
| `aurum history` | Every file ever processed and its outcome. |

Global option: `--db PATH` (default from `AURUM_DB_PATH`, see `.env.example`).

## Configuration

Environment variables only; no secret is needed. See [.env.example](.env.example).

| Variable | Default | Meaning |
|---|---|---|
| `AURUM_DB_PATH` | `var/aurum.sqlite` | SQLite database file. |
| `AURUM_DATA_DIR` | `data/reference` | Output folder of `aurum generate`. |
| `AURUM_OPERATOR` | `local-user` | Name recorded in the replacement log. |

## Architecture

```
Excel workbooks --> excel_reader --> rules --> importer --> SQLite (db)
   (read-only)      (values +      (one       (batches,      |
                     positions)    decision    hashes,       v
                                   per row)    outcomes)   finance (single implementation of the indicators)
                                                              |            provenance (trace, reconciliation)
                                                              v
                                                           reporting --> cli
```

Each module has one responsibility; see [CLAUDE.md](CLAUDE.md) for the module table.
Money is stored as integer cents and never handled with float arithmetic.

## Quality checks

```
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
```

## Limits

Milestone 1 handles grants in EUR, one fixed workbook layout and three projects. There is
no API, dashboard, export or assistant yet, and no performance figure is claimed before it
is measured. Files are limited to 20 MB, 50 columns and 100,000 expense rows; amounts to
100 billion. The database has no migration tool yet: after an upgrade that changes the
schema, delete `var/aurum.sqlite` and import again. See the "Known limits" section of [docs/PLAN.md](docs/PLAN.md).
