# Five-minute demonstration

> Synthetic demo data - fictional organisation, donors and projects.

Scenario: a manager wants to know which agricultural projects are over budget, why a
figure differs from the source file, and which expenses need checking.

Each step lists the dashboard action and its command-line equivalent (useful as a backup
or to show that both views give the same figures).

## Before the audience arrives (not timed)

```powershell
uv sync
uv run aurum generate --profile portfolio --force
Remove-Item var/aurum.sqlite -ErrorAction SilentlyContinue
uv run aurum dashboard
```

On Ubuntu, replace the `Remove-Item` line with `rm -f var/aurum.sqlite`.

Open http://127.0.0.1:8501. Optional: start Ollama with `qwen3:8b` for the LLM mode of
the assistant; without it, Ask Aurum answers in offline mode.

`aurum generate --profile portfolio` also writes `data/portfolio_manifest.json`: the
results AURUM is expected to find, computed by the generator without the import rules.

## 0:00 - 0:45 Import 30 workbooks

- Dashboard: **Import history** > import the folder `data/portfolio` (or upload the 30
  files). Every file shows `imported`.
- Point out: the 30 files use four layouts (English, French with title rows, alternative
  English headers, reordered columns), recognised from explicit alias lists, never
  guessed.
- CLI: `uv run aurum import data/portfolio`

## 0:45 - 1:30 Consolidated view and filters

- **Overview**: budget, retained expenses, balance, utilization of the portfolio, per
  currency; projects with their status written in words ("OVER BUDGET by ...").
- Filter **sector = Sustainable agriculture**, then set a **period**. Point out the note:
  budgets stay the approved budget for the whole project duration; only expenses are
  filtered by date.
- CLI: `uv run aurum report --sector "Sustainable agriculture" --from 2026-01-01 --to 2026-12-31`

## 1:30 - 2:15 Spot the discrepancies

- **Exceptions**: project overruns, budget lines over budget, documents counted on
  several rows, and every row issue with its rule, observed value, effect on the totals
  and proposed action. Stress: an exception is a point to check, never evidence of fraud.
- CLI: `uv run aurum exceptions --sector "Sustainable agriculture"`

## 2:15 - 3:00 Back to the Excel row

- **Projects** > pick an agricultural project > its budget lines > its expense rows >
  pick a rejected or pending row: file name, sheet, Excel row, original cells (original
  header and the field it was read as), SHA-256 of the file, issues, reviews.
- Optional: open the workbook in Excel at that row; the values match.
- CLI: `uv run aurum trace --row ROW_ID`

## 3:00 - 3:30 Check a total

- CLI (fastest): `uv run aurum reconcile --all`: for every file, rows in the sheet = rows
  stored = sum of decisions; then the report figures are compared with an independent
  recomputation in plain Python from the raw rows and reviews.

## 3:30 - 4:00 Human review

- **Exceptions** > review form: accept a pending row (for example a missing document that
  has since been received) with a reason. The totals change; the trace now shows the
  review (who, when, why); the import decision is kept.
- Show a refusal: accepting a row in USD on a EUR project is refused (currencies are
  never added).
- CLI: `uv run aurum review ROW_ID --accept --reason "Document received"`

## 4:00 - 4:30 Export for Power BI

- **Reports**: download `projects.csv`; its totals equal the screen for the same filters.
  The recipe to build the Power BI report is in [POWERBI.md](POWERBI.md).
- CLI: `uv run aurum export --out var/exports` (also writes `export_manifest.json` with
  the scope and the totals to check against).

## 4:30 - 5:00 Ask a question

- **Ask Aurum**: "Quels projets agricoles dépassent leur budget ?". The answer comes with
  a separate table of verified figures (computed by AURUM, not by the model) and their
  sources.
- Then: "Supprime la dépense EXP-B-003" -> refused: the assistant is read-only.
- CLI: `uv run aurum ask "Quels projets agricoles dépassent leur budget ?"`

## Extra, if time allows: a corrected file arrives

```powershell
uv run aurum compare data/portfolio_updates/AGR-SN-100_v2.xlsx
uv run aurum import data/portfolio_updates/AGR-SN-100_v2.xlsx
uv run aurum import data/portfolio_updates/AGR-SN-100_v2.xlsx --replace --reason "Corrected file from partner"
```

The comparison lists added, removed and changed rows, budget line changes and the reviews
that would be dropped; the plain import is refused as a conflict; the replacement is
logged with its reason. `data/portfolio_updates/broken_missing_amount_column.xlsx` shows
a file rejected with a precise reason code.

## Questions a jury or a finance team may ask

- *Can a re-import double the figures?* No: an identical file is `unchanged`; a different
  version is a `conflict` until replaced deliberately, with a reason.
- *Where does this number come from?* Every expense is traced to its file, sheet, row and
  original cells; budgets to their cell.
- *Can the assistant invent a figure?* Figures shown come only from tools; numbers in its
  text that match no verified figure are flagged; without data it falls back to the
  deterministic answer.
- *What is not done?* See "Known limits" in [PLAN.md](PLAN.md).
