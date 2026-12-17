# Power BI recipe from the AURUM CSV exports

> **Synthetic demo data.** Every organisation, donor, project and supplier in the exports
> is fictional.

> **Status of this recipe.** AURUM does not produce, open or read any PBIX file. This
> recipe was written from the structure of the CSV files and of `export_manifest.json`
> as written by `src/aurum/exports.py`; it was **not tested in Power BI Desktop**. Treat
> it as a checklist, and run the verification step (section 8) before trusting a report.

AURUM computes every figure once (`src/aurum/finance.py`, read through
`src/aurum/service.py`). The CSV files carry those figures. The aim of a Power BI report
is to **show** them, filter them and check them, not to invent new rules: the measures
below only add up what AURUM already decided (which rows count, in which currency).

## 1. Produce the files

```
uv run aurum export --out var/exports
```

Optional filters (same as the report, the dashboard and the API): `--from YYYY-MM-DD
--to YYYY-MM-DD --programme --donor --country --sector --project`. The command writes six
CSV files and one manifest into the folder:

| File | One row per | Rows filtered by the export scope? |
|---|---|---|
| `projects.csv` | project in the scope | yes |
| `expenses.csv` | expense row of the active version of each project in the scope (every decision, counted or not) | yes |
| `budget_lines.csv` | approved budget line of a project in the scope (only projects whose workbook has a `Budget` sheet), plus an `(unallocated)` line when needed | yes |
| `exceptions.csv` | issue found on an expense row (a row can have several issues) | yes |
| `imports.csv` | file ever processed, with its outcome (also replaced versions and rejected files) | **no**: always the full history |
| `indicators.csv` | indicator of the dictionary ([INDICATORS.md](INDICATORS.md)) | no (reference table) |
| `export_manifest.json` | - | scope, data version, totals per currency, row count and SHA-256 of each CSV |

Re-running the same command into the same folder overwrites the files; Power BI then
only needs **Refresh**.

## 2. File format (what Power BI must be told)

| Property | Value in the AURUM files | Setting in Power BI |
|---|---|---|
| Encoding | UTF-8 with BOM (sheet names such as `Dépenses` need it) | **File Origin: 65001: Unicode (UTF-8)** |
| Delimiter | comma | **Delimiter: Comma** |
| Decimal separator | dot (`155500.00`), no thousands separator | import with locale **English (United States)**, or use the `*_cents` integer columns divided by 100 |
| Dates | ISO `YYYY-MM-DD` (`imports.started_at`: ISO date-time with `+00:00`) | Date / Date/Time/Timezone |
| Booleans | text `true` / `false` (`counted_in_totals`, `reviewed`) | True/False after typing, or compare with the text `"true"` |
| Empty value | empty cell (e.g. `utilization_pct` when the budget is 0, `amount` of a row with an unreadable amount) | null / BLANK |
| Text starting with `=` `+` `-` `@` (or a tab / carriage return) | prefixed with a single quote `'` (protection against formula injection) | see section 9 |

Why the locale matters: on a computer set to French (or any locale using a decimal
comma), Power BI may read `155500.00` as `15550000` or as text. Two safe options:

- **Option A (recommended).** Type the amount columns with **Change Type > Using
  Locale... > English (United States)**, or set *File > Options and settings > Options >
  Current File > Regional Settings > Locale for import* to **English (United States)**
  before loading.
- **Option B.** Ignore the decimal amount columns and use the integer columns
  (`budget_cents`, `retained_cents`, `amount_cents`) divided by 100 in the measures. No
  locale can misread an integer. `budget_lines.csv` has no cents columns: use option A
  for it.

Also recommended before loading: *Options > Current File > Data Load*, untick
**Autodetect new relationships after data is loaded** (Power BI could otherwise link
tables on `row_id`, `file_name` or `project_id` on its own), and do not rely on automatic
type detection: type the columns explicitly as in section 4.

## 3. Load the six tables

For each CSV: **Home > Get Data > Text/CSV**, select the file, then in the preview
window set **File Origin = 65001: Unicode (UTF-8)** and **Delimiter = Comma**, then click
**Transform Data** (not Load) to type the columns.

Name the queries exactly like the files: `projects`, `expenses`, `budget_lines`,
`exceptions`, `imports`, `indicators`. The DAX below uses these names.

Equivalent Power Query (M) for one file, with a folder parameter so that the folder can
be changed in one place (*Home > Manage Parameters > New Parameter*, name
`ExportFolder`, type Text, value for example `C:\aurum\var\exports\`):

```m
let
    Source = Csv.Document(
        File.Contents(ExportFolder & "projects.csv"),
        [Delimiter = ",", Encoding = 65001, QuoteStyle = QuoteStyle.Csv]
    ),
    Promoted = Table.PromoteHeaders(Source, [PromoteAllScalars = true]),
    Typed = Table.TransformColumnTypes(
        Promoted,
        {
            {"budget", Currency.Type}, {"retained", Currency.Type},
            {"balance", Currency.Type}, {"overrun", Currency.Type},
            {"utilization_pct", Currency.Type},
            {"budget_cents", Int64.Type}, {"retained_cents", Int64.Type}
        },
        "en-US"
    )
in
    Typed
```

The last argument `"en-US"` of `Table.TransformColumnTypes` is the locale used to read
the numbers (option A). Columns not listed stay Text.

## 4. Data types per column

"Fixed decimal number" (M: `Currency.Type`) is exact to 4 decimals; prefer it to
"Decimal number" (a binary float) for money. Columns not listed below are **Text**.

### projects

| Column | Type | Note |
|---|---|---|
| `project_id` | Text | key of the model (one row per project) |
| `project_name`, `donor`, `programme`, `country`, `sector` | Text | slicers |
| `currency` | Text | **project currency**: the currency slicer goes here |
| `budget` | Fixed decimal number | approved budget, whole project duration |
| `retained` | Fixed decimal number | retained expenses in the export scope |
| `balance` | Fixed decimal number | budget - retained (negative when over budget) |
| `overrun` | Fixed decimal number | max(0, retained - budget) |
| `utilization_pct` | Fixed decimal number | already a percentage (`90.78` means 90.78 %), empty when the budget is 0; do **not** apply the % format to it, and never average it |
| `status` | Text | `within budget`, `OVER BUDGET` or `no budget` |
| `budget_cents` | Whole number | exact budget in cents |
| `retained_cents` | Whole number | exact retained expenses in cents |

### expenses

| Column | Type | Note |
|---|---|---|
| `row_id` | Whole number | AURUM row identifier (`aurum trace --row ID`) |
| `project_id` | Text | link to `projects` |
| `reference` | Text | |
| `expense_date` | Date | empty when unreadable (such a row is never counted) |
| `supplier`, `category` | Text | `category` is the budget line code when the workbook has a `Budget` sheet |
| `amount` | Fixed decimal number | empty when the amount was unreadable |
| `amount_cents` | Whole number | exact amount in cents |
| `currency` | Text | currency **of the row**; may differ from the project currency (such a row is never counted) |
| `document_ref` | Text | |
| `import_decision` | Text | decision taken at import |
| `decision` | Text | effective decision (latest human review, otherwise the import decision) |
| `counted_in_totals` | True/False | `true` only if the effective decision is `accepted` **and** the row is in the project currency |
| `file_name`, `sheet_name` | Text | source workbook and sheet |
| `row_number` | Whole number | Excel row |
| `excel_location` | Text | `FILE > SHEET!row N` |

### budget_lines

| Column | Type | Note |
|---|---|---|
| `project_id` | Text | link to `projects` |
| `line_code`, `label` | Text | `(unallocated)` = accepted expenses on no approved line |
| `budget`, `retained`, `balance` | Fixed decimal number | locale English (United States) needed (no cents column) |
| `utilization_pct` | Fixed decimal number | already a percentage, empty when the line amount is 0 |
| `source` | Text | sheet and row of the line in the workbook |

Projects without a `Budget` sheet have no row in this table: never compute a project
budget from `budget_lines`; take it from `projects`.

### exceptions

| Column | Type |
|---|---|
| `row_id` | Whole number |
| `project_id`, `excel_location`, `reference`, `rule_code`, `severity`, `message`, `observed`, `import_decision`, `decision`, `effect_on_totals`, `proposed_action` | Text |
| `reviewed` | True/False |

### imports

| Column | Type |
|---|---|
| `batch_id`, `file_id` | Whole number |
| `started_at` | Date/Time/Timezone |
| `file_name`, `project_id`, `outcome`, `outcome_code`, `message`, `sha256` | Text (`project_id` is empty for a file rejected before its project was read) |

### indicators

`name`, `definition`, `formula`, `unit`, `implemented_in`, `notes`: all Text.

## 5. Relationships

In **Model view**, create (or check) exactly these relationships:

| From (one) | To (many) | Cardinality | Cross filter direction |
|---|---|---|---|
| `projects[project_id]` | `expenses[project_id]` | One to many (1-*) | **Single** |
| `projects[project_id]` | `budget_lines[project_id]` | One to many (1-*) | **Single** |
| `projects[project_id]` | `exceptions[project_id]` | One to many (1-*) | **Single** |

- Single direction: a slicer on `projects` (donor, programme, country, sector, currency)
  filters the three detail tables; a filter on a detail table never filters `projects`,
  so a budget is never hidden or repeated because of its expenses.
- `imports` and `indicators` stay **without relationship**. `imports` is the complete
  file history (replaced versions, rejected files without project), not a table of the
  current figures.
- Delete any relationship Power BI created on its own.

## 6. DAX measures

Create the measures in a dedicated table (*Home > Enter Data*, name it `Measures`) or in
`projects`. Every money measure returns BLANK when more than one currency is in the
filter context: **amounts in different currencies are never added**. Put a slicer on
`projects[currency]` (single select) on every page, or a page filter on it.

```dax
Budget =
IF (
    HASONEVALUE ( projects[currency] ),
    DIVIDE ( SUM ( projects[budget_cents] ), 100 )
)

Retained =
IF (
    HASONEVALUE ( projects[currency] ),
    DIVIDE (
        CALCULATE (
            SUM ( expenses[amount_cents] ),
            expenses[counted_in_totals] = TRUE ()
        ),
        100
    )
)

Balance =
IF ( HASONEVALUE ( projects[currency] ), [Budget] - [Retained] )

Overrun =
IF (
    HASONEVALUE ( projects[currency] ),
    SUMX (
        VALUES ( projects[project_id] ),
        MAX ( 0, [Retained] - [Budget] )
    )
)

Utilization % =
DIVIDE ( [Retained], [Budget] )
```

Notes on the measures:

- If `counted_in_totals` was left as **Text**, write the filter as
  `expenses[counted_in_totals] = "true"` (the CSV contains the text `true` / `false`).
- **Retained** sums the expense rows that AURUM counted. Never rebuild the rule from
  `decision` or `currency` yourself: `counted_in_totals` already applies it (accepted
  **and** in the project currency, after human reviews).
- **Overrun** is the sum of the project overruns, like AURUM's portfolio overrun; it is
  not `MAX(0, -[Balance])` of the portfolio, where overruns are netted.
- **Utilization %**: `DIVIDE` returns BLANK when the budget is 0 (AURUM shows `n/a`).
  Format the measure as **Percentage, 2 decimals** (it returns a ratio, `0.6556`).
  AURUM rounds half-up to 2 decimals for display; compare the cents totals, not the
  rounded percentages, when checking.
- **Portfolio utilization** is the same measure evaluated on the totals:
  sum of retained / sum of budgets. **Never** use `AVERAGE ( projects[utilization_pct] )`
  or an "Average" summarization of that column: an average of percentages is a different,
  wrong figure (see the reference case in [FINANCE.md](FINANCE.md), section 8). In the
  Fields pane, set `utilization_pct` (in `projects` and `budget_lines`) to
  *Summarization: Don't summarize*.
- Optional, from the exported figures (useful for the check of section 8):

```dax
Budget cents = SUM ( projects[budget_cents] )
Retained cents (projects) = SUM ( projects[retained_cents] )
Retained cents (expenses) =
CALCULATE ( SUM ( expenses[amount_cents] ), expenses[counted_in_totals] = TRUE () )
Projects = DISTINCTCOUNT ( projects[project_id] )
```

These three cent measures do not guard the currency: use them only with the currency
slicer set.

Suggested visuals: cards for Budget, Retained, Balance, Overrun and Utilization %; a
table by project (`project_id`, `project_name`, `status` + the measures); a bar chart of
Utilization % by project; a table of `exceptions` (rule_code, severity,
effect_on_totals, proposed_action, excel_location).

## 7. Period rule

- AURUM budgets are the approved budget for the **whole project duration**. They are
  never pro-rated to a period.
- An export made with `--from` / `--to` contains only the expenses **dated in the
  period** (`expenses.csv`, `projects.csv` retained, `budget_lines.csv` retained), while
  `budget` stays the full-duration budget. The scope of the export is written in
  `export_manifest.json` (`scope.filters`, `scope.description`, `scope.budget_note`).
  Copy `scope.description` and `scope.budget_note` into a text box on the report so
  every reader knows what the figures cover.
- A date slicer on `expenses[expense_date]` in Power BI follows the same rule: it
  changes Retained, not Budget (the relationship is single direction). Label the page
  accordingly. Rows without a readable date disappear under a date slicer; they are never
  counted anyway.
- `projects[retained]` and `projects[retained_cents]` are fixed by the export scope;
  they do not react to a Power BI date slicer. Use the **Retained** measure in visuals.

## 8. Verification step (do it after every refresh)

`export_manifest.json` holds the totals computed by AURUM for the export scope, one
entry per currency, for example (portfolio profile, all projects, all dates):

```json
"totals": [
 {
  "currency": "EUR",
  "project_count": 30,
  "budget": "3852000.00",
  "retained": "2525464.19",
  "balance": "1326535.81",
  "overrun": "31595.00",
  "utilization_pct": "65.56",
  "budget_cents": 385200000,
  "retained_cents": 252546419
 }
]
```

For **each currency** of `totals`, with the currency slicer set to it and **no other
filter** in the report:

1. `Projects` = `project_count`.
2. `Budget cents` = `budget_cents` and `Retained cents (expenses)` = `retained_cents`,
   **exactly** (integers, no tolerance). `Retained cents (projects)` must give the same
   value.
3. Budget, Retained, Balance and Overrun cards = `budget`, `retained`, `balance`,
   `overrun`.
4. Utilization % = `utilization_pct` once rounded to 2 decimals.
5. Row counts of each table (*Table view*, bottom bar) = `files.<name>.csv.rows`.

Any difference means the report is wrong (locale, type, filter, relationship), not
AURUM: fix the report before using it. The manifest can also be loaded in Power BI
(*Get Data > JSON*, then expand `totals`) to show the expected values next to the
measures in one table.

`data_version` in the manifest changes when the data changes: write it on the report
(text box) so a printed page can be matched with its export.

## 9. Text cells starting with = + - @

A text cell that starts with `=`, `+`, `-` or `@` (or a tab or carriage return) is
written with a leading single quote: a supplier typed `=HYPERLINK(...)` in a workbook
appears as `'=HYPERLINK(...)` in the CSV. This stops Excel or another spreadsheet from
running it as a formula when the CSV is opened. Numbers (negative amounts included) are
never prefixed.

In Power BI the quote is simply part of the text. Keep it: it shows that the source cell
looked like a formula. If you remove it for display (Power Query *Replace Values*), never
re-export that table to CSV or Excel.

## 10. Refresh and traceability

- New data: re-import with AURUM, run the same `aurum export` command into the same
  folder, press **Refresh** in Power BI, then redo section 8.
- Any expense in the report can be traced back to its Excel cell:
  `uv run aurum trace --row <row_id>` or `uv run aurum trace <project_id> <reference>`.
- The meaning of each figure is in [INDICATORS.md](INDICATORS.md) and the rules are in
  [FINANCE.md](FINANCE.md).
