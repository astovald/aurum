# AURUM - Automated Unified Reporting & Utilization Monitoring

> **Synthetic demo data.** AURUM is an independent personal project. The organisation,
> donors, programmes, partners, suppliers and projects it uses are fictional.

AURUM is a local demonstrator for the financial monitoring of international development
projects. It turns a folder of project workbooks (one Excel file per project) into a
consolidated, verifiable view: budget, retained expenses, balance and utilization rate,
with every figure traceable back to its Excel file, sheet and row, and every human
decision logged.

It runs entirely on your computer: no cloud service, no paid API, nothing exposed on the
network. An optional local assistant (Ollama) answers questions in English or French;
everything else works without it, and without a GPU.

## What a manager can do in five minutes

1. Import 30 project workbooks written in different layouts (English, French, title rows,
   reordered columns).
2. See the consolidated portfolio, filtered by period, programme, donor, country, sector.
3. Spot the agricultural projects over budget and the rows that need checking.
4. Trace a figure back to the exact Excel row, with the file's SHA-256.
5. Check a total: per-file reconciliation and an independent recomputation.
6. Accept or reject a pending row, with a mandatory, logged reason.
7. Export the same figures to CSV for Power BI.
8. Ask a question in natural language, and see the verified figures apart from the text.

The step-by-step script is in [docs/DEMO.md](docs/DEMO.md).

![Portfolio overview](docs/screenshots/01-overview.png)

More screenshots of the running dashboard (Projects drill-down, Import history,
Exceptions, Reports, Ask Aurum with a real local-model answer) are in
[docs/screenshots](docs/screenshots).

## Requirements

- [uv](https://docs.astral.sh/uv/) (it installs the right Python by itself).
- Python 3.12 or newer. Tested on Windows 10 (Python 3.13) and Ubuntu under WSL
  (Python 3.12).
- Optional, for the assistant's LLM mode: [Ollama](https://ollama.com) running locally
  with the model `qwen3:8b` (`ollama pull qwen3:8b`). Without it, the assistant answers in
  offline mode.

## Quick start - Windows PowerShell

```powershell
uv sync
uv run aurum generate --profile portfolio
uv run aurum import data/portfolio
uv run aurum report
uv run aurum dashboard
```

Then open http://127.0.0.1:8501 (the dashboard and the API listen on this computer only;
`.streamlit/config.toml` pins the address too). If uv warns that it cannot hardlink files (cache and
project on different drives), run `$env:UV_LINK_MODE = "copy"` first. To start again
from an empty database: `Remove-Item var/aurum.sqlite`.

## Quick start - Ubuntu (bash)

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh   # only if uv is not installed
uv sync
uv run aurum generate --profile portfolio
uv run aurum import data/portfolio
uv run aurum report
uv run aurum dashboard
```

To start again from an empty database: `rm var/aurum.sqlite`.

## Commands

| Command | Purpose |
|---|---|
| `aurum generate [--profile reference\|portfolio\|scale] [--out DIR] [--count N] [--seed N] [--force]` | Synthetic workbooks: the 3-project reference case, the 30-project portfolio (with update files and a manifest of expected results), or the 300-file measurement set. |
| `aurum import PATH... [--replace --reason TEXT]` | Import files or folders. Exit code 1 if a file was rejected or in conflict. |
| `aurum report [--project ID] [filters]` | Portfolio report: budget, retained, balance, utilization, status. |
| `aurum project ID` | One project with its budget lines and their utilization. |
| `aurum exceptions [--project ID] [--severity S] [filters]` | Rows to check, overruns, budget lines over budget, documents counted twice, with effect on totals and proposed action. |
| `aurum review ROW --accept\|--reject --reason TEXT` | Human decision on a pending row (logged, append-only). |
| `aurum compare FILE` | Diff a workbook with the active version before replacing it. Imports nothing. |
| `aurum reconcile [--batch N\|--all]` | Per-file row reconciliation and independent recomputation of the totals. |
| `aurum trace PROJECT REFERENCE` / `aurum trace --row ID` | Where an expense comes from: file, SHA-256, sheet, row, original cells, issues, reviews. |
| `aurum history` | Every file ever processed and its outcome. |
| `aurum export [--out DIR] [filters]` | CSV files for Power BI plus `export_manifest.json`. |
| `aurum dashboard [--port 8501]` | Streamlit dashboard, on 127.0.0.1 only. |
| `aurum api [--port 8000]` | Read-only HTTP API, on 127.0.0.1 only. |
| `aurum ask "QUESTION" [--offline]` | Ask the assistant. |
| `aurum assistant-eval [--mode offline\|llm]` | Score the assistant on 10 reference questions. |
| `aurum benchmark FOLDER [--repeat N] [--memory]` | Timed import into a temporary database. |

Filters (same as the dashboard and the API): `--from YYYY-MM-DD --to YYYY-MM-DD
--programme --donor --country --sector`. A period filters **expenses** by date; budgets
always remain the approved budget for the **whole project duration**.

Global option: `--db PATH` (default from `AURUM_DB_PATH`). Read commands refuse a
database path that does not exist, instead of creating an empty one.

## Configuration

Environment variables only; no secret is needed. See [.env.example](.env.example).

| Variable | Default | Meaning |
|---|---|---|
| `AURUM_DB_PATH` | `var/aurum.sqlite` | SQLite database file. |
| `AURUM_DATA_DIR` | `data/reference` | Output folder of `aurum generate` (reference profile). |
| `AURUM_OPERATOR` | `local-user` | Name recorded for replacements and reviews. |
| `AURUM_OLLAMA_URL` | `http://127.0.0.1:11434` | Local Ollama server (must be localhost). |
| `AURUM_OLLAMA_MODEL` | `qwen3:8b` | Assistant model. |

## Architecture

```
Excel workbooks --> excel_reader --> rules --> importer --> SQLite (db)
   (read-only)      (values,        (one        (batches,      |
                     positions,      decision    hashes,       v
                     aliases)        per row)    versions)   finance  <- single implementation
                                                               |         of every indicator
                                                               v
                                       service (Pydantic models, one per view)
                                        /        |         |          \\
                                     CLI      API     dashboard    assistant tools
                                                       exports      (read-only)
```

- **One implementation of the rules** (`money.py`, `rules.py`, `finance.py`); every view
  reads through `service.py`, so a screen, its export and its API response always match.
- **Money** is stored as integer cents, never handled with float arithmetic, never mixed
  across currencies.
- **History is append-only**: files, versions, rows, issues, reviews and replacements are
  only ever inserted; the active version pointer is the only mutable value, and each of
  its changes is logged.

Module-by-module description: [CLAUDE.md](CLAUDE.md).

## Documentation

| Document | Content |
|---|---|
| [docs/FINANCE.md](docs/FINANCE.md) | Financial rules: money, indicators, row decisions, reviews, versions, reconciliation. |
| [docs/INDICATORS.md](docs/INDICATORS.md) | Indicator dictionary. |
| [docs/POWERBI.md](docs/POWERBI.md) | Reproducible Power BI recipe from the CSV exports. |
| [docs/ASSISTANT.md](docs/ASSISTANT.md) | The local assistant: guarantees, tools, evaluation results. |
| [docs/DEMO.md](docs/DEMO.md) | Five-minute demonstration script. |
| [docs/PLAN.md](docs/PLAN.md) | Milestones, decisions, measurements, known limits. |

## Quality checks

```
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
```

## Limits

AURUM is a demonstrator, not a production system: grants in EUR only, a single local
user, SQLite, no authentication, no schema migrations, and figures measured on synthetic
files only. The full list is in the "Known limits" section of [docs/PLAN.md](docs/PLAN.md).
